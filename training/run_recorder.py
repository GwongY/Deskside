"""Training data from the agent's own runs (docs/HERMES_IDEAS_SPEC.md, part 2).

The agent's real pipeline (extraction, triage, the injection defences) is run on SIMULATED student data
with the local teacher model. Every model call is recorded, each case is judged against its answer key,
and only calls from cases that came out right become supervised examples for the Campus-SLM fine-tune.

Privacy rules, enforced in code:
- RunSink refuses to open unless the data label is "simulated". Nothing here reads data/secretary.db.
- Every record is scrubbed (emails, phone numbers, HKID / student-ID / card / bank-account shapes,
  secret-bearing URLs, bearer tokens, cookies) with placeholders that stay consistent inside a record.
  A record that still matches a secret pattern after scrubbing is dropped, never exported.
- Records are local files. Nothing is uploaded; copying the export to SCNet is the owner's own step.

Output format: the LLaMA-Factory "sharegpt" messages layout already used by training/data_scnet
(role / content), so run-derived examples can be merged with the synthetic set without conversion.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

SCRUB_VERSION = "1"
PROVENANCE = "simulated"
TRIM_MARKER = "[... trimmed ...]"
CHARS_PER_TOKEN = 3.0  # cautious estimate for mixed English / Chinese text


class RecordingRefused(RuntimeError):
    """Raised when recording is attempted on anything but simulated data."""


# --- scrubbing --------------------------------------------------------------------------------------

def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _card_check(match: str) -> bool:
    digits = re.sub(r"[ -]", "", match)
    return 13 <= len(digits) <= 19 and _luhn_ok(digits)


# (kind, pattern, extra check). Order matters: wider shapes first so a card number is not read as a phone.
_PATTERNS: list[tuple[str, re.Pattern[str], Callable[[str], bool] | None]] = [
    ("URL", re.compile(r"https?://[^\s\"'<>]*[?&#](?:token|key|sig|signature|code|session|sid|auth|access_token)=[^\s\"'<>]*",
                       re.IGNORECASE), None),
    ("TOKEN", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"), None),
    ("COOKIE", re.compile(r"(?im)\b(?:set-)?cookie\s*:\s*[^\n]+"), None),
    ("EMAIL", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), None),
    ("CARD", re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])"), _card_check),
    ("BANK_ACCOUNT", re.compile(r"(?<![\d-])\d{3}-\d{3}-\d{5,9}(?![\d-])|(?<![\d-])\d{3}-\d{6}-\d{3}(?![\d-])"), None),
    ("HKID", re.compile(r"(?<![A-Za-z])[A-Z]{1,2}\d{6}\s?\(\s?[0-9A]\s?\)"), None),
    # 8 digits + a letter, the usual HK university student-ID shape (PolyU's exact format is unconfirmed)
    ("STUDENT_ID", re.compile(r"(?<![A-Za-z0-9])\d{8}[A-Za-z](?![A-Za-z0-9])"), None),
    ("PHONE", re.compile(r"(?:\+852[ -]?)?(?<![\d-])[2-9]\d{3}[ -]?\d{4}(?![\d-])"), None),
]
_PLACEHOLDER = re.compile(r"<(?:URL|TOKEN|COOKIE|EMAIL|CARD|BANK_ACCOUNT|HKID|STUDENT_ID|PHONE)_\d+>")


@dataclass
class ScrubReport:
    replaced: dict[str, int] = field(default_factory=dict)
    leftover: list[str] = field(default_factory=list)  # kinds still found after scrubbing

    @property
    def clean(self) -> bool:
        return not self.leftover


class Scrubber:
    """One scrubber per record: the same value gets the same placeholder everywhere in the record."""

    def __init__(self) -> None:
        self._map: dict[tuple[str, str], str] = {}
        self._count: dict[str, int] = {}
        self.report = ScrubReport()

    def _placeholder(self, kind: str, value: str) -> str:
        key = (kind, value)
        if key not in self._map:
            self._count[kind] = self._count.get(kind, 0) + 1
            self._map[key] = f"<{kind}_{self._count[kind]}>"
        self.report.replaced[kind] = self.report.replaced.get(kind, 0) + 1
        return self._map[key]

    def text(self, text: str) -> str:
        for kind, pattern, check in _PATTERNS:
            def repl(m: re.Match[str], kind: str = kind, check=check) -> str:
                value = m.group(0)
                if check is not None and not check(value):
                    return value
                return self._placeholder(kind, value)
            text = pattern.sub(repl, text)
        return text


def find_secrets(text: str) -> list[str]:
    """Kinds of secret-like values still present (placeholders are ignored)."""
    stripped = _PLACEHOLDER.sub(" ", text)
    found = []
    for kind, pattern, check in _PATTERNS:
        for m in pattern.finditer(stripped):
            if check is None or check(m.group(0)):
                found.append(kind)
                break
    return found


# --- recording --------------------------------------------------------------------------------------

@dataclass
class CallRecord:
    step: str
    schema: str
    system: str
    user: str
    output: str | None  # the model's parsed answer as JSON text; None when the call failed
    error: str | None
    ms: int


@dataclass
class CaseRecord:
    case_id: str
    task_type: str
    group: str
    teacher: str
    provenance: str = PROVENANCE
    calls: list[CallRecord] = field(default_factory=list)
    passed: bool | None = None
    judge: dict[str, Any] = field(default_factory=dict)
    recorded_at: str = ""


class RunSink:
    """Collects the calls of one case at a time and writes judged cases to runs/passed or runs/failed."""

    def __init__(self, out_dir: Path | str, *, data_label: str, teacher: str) -> None:
        if data_label != PROVENANCE:
            raise RecordingRefused(
                f"run recording only works on simulated data (data label is {data_label!r}); "
                "real student data never becomes training data")
        self.out_dir = Path(out_dir)
        self.teacher = teacher
        (self.out_dir / "runs").mkdir(parents=True, exist_ok=True)
        self._case: CaseRecord | None = None

    def begin_case(self, case_id: str, *, task_type: str, group: str | None = None) -> None:
        if self._case is not None:
            raise RuntimeError(f"case {self._case.case_id} was not ended")
        self._case = CaseRecord(case_id=case_id, task_type=task_type, group=group or case_id, teacher=self.teacher)

    def add_call(self, rec: CallRecord) -> None:
        if self._case is None:
            raise RuntimeError("add_call outside a case: wrap the run in begin_case / end_case")
        self._case.calls.append(rec)

    def end_case(self, *, passed: bool, judge: dict[str, Any] | None = None) -> Path:
        case = self._case
        if case is None:
            raise RuntimeError("end_case without begin_case")
        self._case = None
        case.passed = bool(passed)
        case.judge = judge or {}
        case.recorded_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        path = self.out_dir / "runs" / ("passed.jsonl" if case.passed else "failed.jsonl")
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(asdict(case), ensure_ascii=False) + "\n")
        return path


def _dump_output(out: Any) -> str:
    if hasattr(out, "model_dump_json"):
        return out.model_dump_json()
    return json.dumps(out, ensure_ascii=False, default=str)


class RecordingLLM:
    """A JsonLLM that forwards every call to the teacher model and records it in the sink."""

    def __init__(self, inner: Any, sink: RunSink) -> None:
        self.inner = inner
        self.sink = sink

    def complete_json(self, *, system: str, user: str, schema: type, step: str,
                      private: bool = True, max_tokens: int = 2000):
        t0 = time.perf_counter()
        try:
            out = self.inner.complete_json(system=system, user=user, schema=schema, step=step,
                                           private=private, max_tokens=max_tokens)
        except Exception as e:
            self.sink.add_call(CallRecord(step=step, schema=getattr(schema, "__name__", str(schema)),
                                          system=system, user=user, output=None, error=type(e).__name__,
                                          ms=int((time.perf_counter() - t0) * 1000)))
            raise
        self.sink.add_call(CallRecord(step=step, schema=getattr(schema, "__name__", str(schema)),
                                      system=system, user=user, output=_dump_output(out), error=None,
                                      ms=int((time.perf_counter() - t0) * 1000)))
        return out


# --- export -----------------------------------------------------------------------------------------

@dataclass
class ExportConfig:
    max_tokens: int = 4096           # the fine-tune's max sequence length
    eval_share: int = 10             # 1 in eval_share groups goes to the eval split
    min_keep_term_len: int = 6       # output strings this long are kept verbatim when trimming input


@dataclass
class Manifest:
    created_at: str
    scrub_version: str
    provenance: str
    max_tokens: int
    cases_read: int = 0
    cases_failed_judge: int = 0
    calls_skipped_error: int = 0
    dropped_secret_left: int = 0
    dropped_over_budget: int = 0
    dropped_duplicate: int = 0
    trimmed: int = 0
    train: int = 0
    eval: int = 0
    scrub_replaced: dict[str, int] = field(default_factory=dict)
    files: dict[str, str] = field(default_factory=dict)  # name -> sha256


def estimate_tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN) + 1


def _keep_terms(output: str, min_len: int) -> list[str]:
    """String values in the model's answer (titles, evidence quotes): the input lines holding them stay."""
    terms: list[str] = []

    def walk(v: Any) -> None:
        if isinstance(v, str):
            if len(v.strip()) >= min_len:
                terms.append(v.strip())
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    try:
        walk(json.loads(output))
    except (ValueError, TypeError):
        pass
    return terms


def trim_user_text(user: str, *, char_budget: int, keep_terms: Iterable[str]) -> str | None:
    """Cut middle lines of a long input, keeping delimiter lines, the first and last lines, and every
    line that holds a term from the answer. Returns None if the result still does not fit."""
    if len(user) <= char_budget:
        return user
    lines = user.split("\n")
    terms = [t for t in keep_terms if t]
    keep = set(range(min(3, len(lines)))) | set(range(max(0, len(lines) - 3), len(lines)))
    for i, line in enumerate(lines):
        if "UNTRUSTED" in line or any(t in line for t in terms):
            keep |= {i - 1, i, i + 1}
    out: list[str] = []
    skipping = False
    for i, line in enumerate(lines):
        if i in keep:
            out.append(line)
            skipping = False
        elif not skipping:
            out.append(TRIM_MARKER)
            skipping = True
    text = "\n".join(out)
    return text if len(text) <= char_budget else None


def _group_split(group: str, eval_share: int) -> str:
    h = int(hashlib.sha256(group.encode("utf-8")).hexdigest(), 16)
    return "eval" if h % eval_share == 0 else "train"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_examples(passed_path: Path, cfg: ExportConfig, manifest: Manifest) -> dict[str, list[dict]]:
    """Judged cases -> scrubbed, trimmed, de-duplicated examples split by group."""
    out: dict[str, list[dict]] = {"train": [], "eval": []}
    seen: set[str] = set()
    if not passed_path.exists():
        return out
    char_budget = int(cfg.max_tokens * CHARS_PER_TOKEN)
    for line in passed_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        case = json.loads(line)
        manifest.cases_read += 1
        if case.get("provenance") != PROVENANCE:
            continue  # defence in depth: never export a record that is not marked simulated
        if not case.get("passed"):
            manifest.cases_failed_judge += 1
            continue
        for call in case.get("calls", []):
            if call.get("error") or call.get("output") is None:
                manifest.calls_skipped_error += 1
                continue
            scrub = Scrubber()
            system, user, output = (scrub.text(call["system"]), scrub.text(call["user"]),
                                    scrub.text(call["output"]))
            if find_secrets(system + "\n" + user + "\n" + output):
                manifest.dropped_secret_left += 1
                continue
            for k, v in scrub.report.replaced.items():
                manifest.scrub_replaced[k] = manifest.scrub_replaced.get(k, 0) + v
            fixed = len(system) + len(output)
            trimmed = trim_user_text(user, char_budget=max(0, char_budget - fixed),
                                     keep_terms=_keep_terms(output, cfg.min_keep_term_len))
            if trimmed is None:
                manifest.dropped_over_budget += 1
                continue
            if trimmed != user:
                manifest.trimmed += 1
            key = hashlib.sha256((call["step"] + "\n" + " ".join(trimmed.split())).encode("utf-8")).hexdigest()
            if key in seen:
                manifest.dropped_duplicate += 1
                continue
            seen.add(key)
            split = _group_split(case["group"], cfg.eval_share)
            out[split].append({
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": trimmed},
                    {"role": "assistant", "content": output},
                ],
                "meta": {"source": "agent_run", "provenance": PROVENANCE, "case_id": case["case_id"],
                         "task_type": case["task_type"], "step": call["step"], "teacher": case["teacher"],
                         "scrub_version": SCRUB_VERSION, "trimmed": trimmed != user},
            })
    return out


def export(out_dir: Path | str, cfg: ExportConfig | None = None) -> Manifest:
    """Write export/runs_train.jsonl, export/runs_eval.jsonl and export/manifest.json."""
    cfg = cfg or ExportConfig()
    out_dir = Path(out_dir)
    manifest = Manifest(created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        scrub_version=SCRUB_VERSION, provenance=PROVENANCE, max_tokens=cfg.max_tokens)
    examples = build_examples(out_dir / "runs" / "passed.jsonl", cfg, manifest)
    failed = out_dir / "runs" / "failed.jsonl"
    if failed.exists():
        manifest.cases_failed_judge += sum(1 for ln in failed.read_text(encoding="utf-8").splitlines() if ln.strip())
    exp = out_dir / "export"
    exp.mkdir(parents=True, exist_ok=True)
    for split, rows in examples.items():
        path = exp / f"runs_{split}.jsonl"
        with path.open("w", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        manifest.files[path.name] = _sha256(path)
        setattr(manifest, split, len(rows))
    (exp / "manifest.json").write_text(json.dumps(asdict(manifest), ensure_ascii=False, indent=2),
                                       encoding="utf-8")
    return manifest
