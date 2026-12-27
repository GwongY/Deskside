"""Split the synthetic Campus-SLM records into per-expert LoRA datasets, re-rendered with the PRODUCT prompts.

Spec: Loyal upgrades + Nanbeige experts, section 7 (docs/LOYAL_UPGRADES_SPEC.md).

Why re-render: `synth_factory.py` built every record with its own benchmark prompts (SYS_EXTRACT, SYS_TRIAGE).
An adapter must learn exactly what the product sends, so each kept record is rebuilt through
`secretary.pipeline.extract.build_extract_parts` and `secretary.pipeline.triage.build_triage_messages`, and its
answer is mapped onto the product schema (`ExtractResult`, `TriageDecision`) and checked again by product code.

Inputs (all on Bosco's PC, git-ignored, 100% simulated):
  training/data_scnet/sft_train.jsonl      {"messages": [system, user, assistant], "bucket": ...}
  training/data_scnet/eval_holdout.jsonl   same shape, generated as a separate holdout
  training/data_scnet/grpo_prompts.jsonl   {"id", "bucket", "prompt", "meta": {"raw_text", "sent_at", ...}}
The raw mail text lives only in the GRPO meta; records are joined on the factory's own id,
sha256(f"{bucket}|{user_msg}")[:24].

Outputs: training/data_experts/<expert>/{train,val,test}.jsonl (sharegpt "messages") + manifest.json.
Experts built here: `deadline` (extraction + adversarial buckets), `triage` (triage + triage_hard_neg) and
`eligibility` (the `eligibility_v2` bucket, which `synth_factory.py --bucket-counts eligibility_v2:1800` makes with
the product prompt already; older `opportunity_audit` records are a different task and are only counted).

Real data never enters: paths are checked with `assert_synthetic_provenance`, and with --real-gold the output is
scanned for any string of 20+ characters from the real gold file (read locally, never written anywhere).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "training"))

TZ = ZoneInfo("Asia/Hong_Kong")
DEADLINE_BUCKETS = ("extraction", "adversarial")
TRIAGE_BUCKETS = ("triage", "triage_hard_neg")
ELIGIBILITY_SEED_BUCKETS = ("opportunity_audit",)
ELIGIBILITY_BUCKETS = ("eligibility_v2",)  # generated with the product prompt already (synth_factory)
EXPERTS = ("deadline", "triage", "eligibility")
SPLIT_FRACTIONS = {"val": 0.05, "test": 0.10}
MIN_GOLD_STRING = 20

# Benchmark triage decisions -> product buckets. "keep" and "academic_critical" both map to the product's
# safe default (its prompt: "if unsure ... choose course_or_deadline"); injected mail is never promo.
TRIAGE_MAP = {
    "academic_critical": "course_or_deadline",
    "keep": "course_or_deadline",
    "opportunity": "opportunity",
    "noise": "promo_or_fyi",
}

# Fields the deadline expert is taught to emit, in the product schema's order.
EXTRACT_FIELDS = ("type", "item_type", "is_mandatory", "title", "course_code", "due_at", "due_date",
                  "due_time", "time_known", "weight", "evidence_quote", "suspicious",
                  "life_kind", "invited_only", "date_range", "payee", "amount", "currency")

_PROFILE_RE = re.compile(r"^Student profile:\s*(?P<profile>.+)$", re.MULTILINE)
_SUBJECT_RE = re.compile(r"^Subject:\s*(?P<s>.*)$", re.MULTILINE)
_SENDER_RE = re.compile(r"^From:\s*(?P<s>.*)$", re.MULTILINE)


def factory_id(bucket: str, user_msg: str) -> str:
    """The id `synth_factory._package_result` gave the record (and its GRPO twin)."""
    return hashlib.sha256(f"{bucket}|{user_msg}".encode("utf-8")).hexdigest()[:24]


def read_jsonl(path: Path) -> Iterable[dict[str, Any]]:
    if not path.exists():
        return
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue


class _SeededSecrets:
    """Stand-in for the `secrets` module inside product prompt code, so a rebuild gives the same bytes.
    Only used while building training data; the product itself keeps real random tags and canaries."""

    def __init__(self, seed: int) -> None:
        self._rng = random.Random(seed)

    def token_hex(self, nbytes: int = 16) -> str:
        return "".join(f"{self._rng.randrange(256):02x}" for _ in range(nbytes))

    def token_urlsafe(self, nbytes: int = 16) -> str:
        return self.token_hex(nbytes)

    def choice(self, seq):  # noqa: ANN001
        return self._rng.choice(seq)


def _seed_product_randomness(seed: int) -> None:
    from secretary.safety import untrusted

    untrusted.secrets = _SeededSecrets(seed)  # type: ignore[attr-defined]


def group_key(raw_text: str) -> str:
    """Records with the same normalised subject line stay in one split (near-duplicates can't leak)."""
    m = _SUBJECT_RE.search(raw_text or "")
    subject = (m.group("s") if m else (raw_text or "")[:80]).casefold()
    subject = re.sub(r"[\W_]+", " ", subject).strip()
    return hashlib.sha256(subject.encode("utf-8")).hexdigest()[:16]


def _parse_answer(record: dict[str, Any]) -> dict[str, Any] | None:
    try:
        return json.loads(record["messages"][-1]["content"])
    except (KeyError, IndexError, TypeError, json.JSONDecodeError):
        return None


# --- deadline expert ----------------------------------------------------------------------------------------

def map_extraction_answer(answer: dict[str, Any], raw_text: str) -> tuple[dict[str, Any] | None, str]:
    """Benchmark extraction JSON -> product ExtractResult JSON, checked by product code. (result, drop reason)."""
    from secretary.pipeline.extract import ExtractedItem, evidence_is_verbatim

    items_in = answer.get("items")
    if not isinstance(items_in, list):
        return None, "no_items"
    out: list[dict[str, Any]] = []
    for raw in items_in:
        if not isinstance(raw, dict):
            return None, "bad_item"
        fields = {k: raw.get(k) for k in ("type", "item_type", "is_mandatory", "title", "course", "due_at",
                                          "time_known", "weight", "evidence_quote", "suspicious",
                                          "life_kind", "invited_only", "date_range", "payee", "amount", "currency") if k in raw}
        if fields.get("type") == "suspicious":  # the benchmark had an extra type; the product flags instead
            fields["type"] = "noise"
            fields["suspicious"] = True
        try:
            item = ExtractedItem(**{k: v for k, v in fields.items() if v is not None or k in ("course", "due_at", "weight")})
        except Exception:  # noqa: BLE001 - any schema miss drops the record
            return None, "schema"
        if not evidence_is_verbatim(item.evidence_quote, raw_text):
            return None, "quote_not_verbatim"
        dumped = item.model_dump()
        out.append({k: dumped.get(k) for k in EXTRACT_FIELDS})
    if not out:
        return None, "empty"
    return {"items": out}, ""


def build_deadline_example(meta: dict[str, Any], answer: dict[str, Any], *, rng: random.Random) -> tuple[dict | None, str]:
    from secretary.pipeline.extract import build_extract_parts

    raw_text = str(meta.get("raw_text") or "")
    sent_at = str(meta.get("sent_at") or "")
    if not raw_text or not sent_at:
        return None, "no_raw_text"
    try:
        received = datetime.fromisoformat(sent_at)
    except ValueError:
        return None, "bad_sent_at"
    if received.tzinfo is None:
        received = received.replace(tzinfo=TZ)
    now = received + timedelta(hours=rng.choice((0, 1, 6, 20, 30)))
    mapped, reason = map_extraction_answer(answer, raw_text)
    if mapped is None:
        return None, reason
    source = f"outlook:{_first(_SENDER_RE, raw_text) or 'sender'}"
    owner_kind = str(meta.get("owner_kind") or "student")
    parts = build_extract_parts(text=raw_text, source=source, received=received, now=now, tz=TZ,
                                owner_kind=owner_kind)
    if not parts:
        return None, "auto_quarantined"  # the product never sends this mail to the model
    if len(parts) > 1:
        return None, "multi_chunk"
    msg = parts[0]
    return {"messages": [
        {"role": "system", "content": msg.system},
        {"role": "user", "content": msg.user},
        {"role": "assistant", "content": json.dumps(mapped, ensure_ascii=False)},
    ]}, ""


# --- triage expert ------------------------------------------------------------------------------------------

def _first(rx: re.Pattern[str], text: str) -> str:
    m = rx.search(text or "")
    return m.group("s").strip() if m else ""


def profile_from_user_msg(user_msg: str, rng: random.Random) -> tuple[dict[str, str], list[str]]:
    """'Year 1 Radiography student; interests: a, b' -> ({"programme": "Radiography"}, ["a", "b"])."""
    m = _PROFILE_RE.search(user_msg or "")
    if not m:
        return {}, []
    text = m.group("profile")
    head, _, tail = text.partition("interests:")
    prog = re.sub(r"^Year\s*\d\s*", "", head.split(";")[0]).replace(" student", "").strip(" ;.")
    interests = [t.strip(" .") for t in tail.split(",") if t.strip(" .")]
    rng.shuffle(interests)
    return ({"programme": prog} if prog else {}), interests[: rng.randint(0, 3)]


def build_triage_example(meta: dict[str, Any], answer: dict[str, Any], user_msg: str, *,
                         rng: random.Random) -> tuple[dict | None, str]:
    from secretary.pipeline.triage import TriageDecision, build_triage_messages, should_triage
    from secretary.prefs import Interests

    raw_text = str(meta.get("raw_text") or "")
    if not raw_text:
        return None, "no_raw_text"
    sender = _first(_SENDER_RE, raw_text)
    title = _first(_SUBJECT_RE, raw_text)
    body = raw_text.split("\n\n", 1)[1] if "\n\n" in raw_text else raw_text
    if not should_triage(title, body):
        return None, "names_course_code"  # the product sends such mail straight to extraction
    bucket = TRIAGE_MAP.get(str(answer.get("decision", "")))
    if bucket is None:
        return None, "bad_decision"
    if answer.get("suspicious") and bucket == "promo_or_fyi":
        bucket = "course_or_deadline"
    reason = " ".join(str(answer.get("reason", "")).split()[:12]) or "see message"
    try:
        decision = TriageDecision(bucket=bucket, reason=reason)
    except Exception:  # noqa: BLE001
        return None, "schema"
    profile, keep = profile_from_user_msg(user_msg, rng)
    interests = Interests(keep=tuple(keep)) if rng.random() < 0.5 else Interests()
    owner_kind = str(meta.get("owner_kind") or "student")
    ((system, user),) = build_triage_messages(sender=sender, title=title, body=body,
                                              interests=interests, profile=profile, owner_kind=owner_kind)
    return {"messages": [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
        {"role": "assistant", "content": decision.model_dump_json()},
    ]}, ""


# --- eligibility expert -------------------------------------------------------------------------------------

def build_eligibility_example(rec: dict[str, Any], meta: dict[str, Any]) -> tuple[dict | None, str]:
    """`eligibility_v2` records already use the product prompt; the answer is re-checked by product code."""
    from secretary.pipeline.eligibility import EligibilityResult, canonical_json, verify

    page = str(meta.get("page_text") or "")
    if not page:
        return None, "no_page_text"
    try:
        result = EligibilityResult.model_validate_json(rec["messages"][-1]["content"])
    except Exception:  # noqa: BLE001
        return None, "schema"
    checked = verify(result, page)
    if checked.dropped_quotes:
        return None, "quote_not_verbatim"
    msgs = rec["messages"]
    return {"messages": [msgs[0], msgs[1], {"role": "assistant", "content": canonical_json(checked.result)}]}, ""


# --- split, guard, write ------------------------------------------------------------------------------------

_ISO_TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?$")


def gold_strings(path: Path | None) -> set[str]:
    """Every string of 20+ characters in the local real gold file (never written anywhere).
    Plain ISO timestamps are skipped because common deadlines collide with synthetic ones."""
    found: set[str] = set()
    if path is None or not path.exists():
        return found

    def walk(v: Any) -> None:
        if isinstance(v, str):
            s = " ".join(v.split())
            if len(s) >= MIN_GOLD_STRING and not _ISO_TIMESTAMP_RE.match(s):
                found.add(s)
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    for row in read_jsonl(path):
        walk(row)
    return found


def assign_splits(groups: dict[str, list[dict]], holdout_groups: set[str], *, seed: int) -> dict[str, list[dict]]:
    """Holdout groups go to test; then whole groups are moved until test >= 10% and val >= 5% of the total."""
    total = sum(len(v) for v in groups.values())
    order = sorted(groups)
    random.Random(seed).shuffle(order)
    split: dict[str, list[dict]] = {"train": [], "val": [], "test": []}
    for g in order:
        if g in holdout_groups:
            split["test"].extend(groups[g])
    for g in order:
        if g in holdout_groups:
            continue
        if len(split["test"]) < SPLIT_FRACTIONS["test"] * total:
            split["test"].extend(groups[g])
        elif len(split["val"]) < SPLIT_FRACTIONS["val"] * total:
            split["val"].extend(groups[g])
        else:
            split["train"].extend(groups[g])
    return split


def convert(data_dir: Path, out_dir: Path, *, seed: int = 7, real_gold: Path | None = None) -> dict[str, Any]:
    from provenance import assert_synthetic_provenance

    assert_synthetic_provenance(data_dir)
    assert_synthetic_provenance(out_dir)
    _seed_product_randomness(seed)
    rng = random.Random(seed)

    meta_by_id: dict[str, dict[str, Any]] = {}
    for row in read_jsonl(data_dir / "grpo_prompts.jsonl"):
        if isinstance(row.get("meta"), dict) and row.get("id"):
            if row["meta"].get("label") == "real":
                raise ValueError("Refusing a record labelled real")
            meta_by_id[row["id"]] = row["meta"]

    drops: dict[str, Counter] = defaultdict(Counter)
    by_expert: dict[str, dict[str, list[dict]]] = {e: defaultdict(list) for e in EXPERTS}
    holdout: dict[str, set[str]] = {e: set() for e in EXPERTS}
    seen: set[str] = set()
    eligibility_seed = 0

    for fname, is_holdout in (("sft_train.jsonl", False), ("eval_holdout.jsonl", True)):
        for rec in read_jsonl(data_dir / fname):
            bucket = str(rec.get("bucket", ""))
            msgs = rec.get("messages") or []
            if len(msgs) < 3:
                continue
            user_msg = msgs[1].get("content", "")
            rid = factory_id(bucket, user_msg)
            if rid in seen:
                continue
            seen.add(rid)
            if bucket in ELIGIBILITY_SEED_BUCKETS:
                eligibility_seed += 1
                continue
            expert = ("deadline" if bucket in DEADLINE_BUCKETS else "triage" if bucket in TRIAGE_BUCKETS
                      else "eligibility" if bucket in ELIGIBILITY_BUCKETS else None)
            if expert is None:
                continue
            meta = meta_by_id.get(rid)
            if meta is None:
                drops[expert]["no_meta"] += 1
                continue
            answer = _parse_answer(rec)
            if answer is None:
                drops[expert]["bad_answer_json"] += 1
                continue
            if expert == "deadline":
                ex, why = build_deadline_example(meta, answer, rng=rng)
            elif expert == "eligibility":
                ex, why = build_eligibility_example(rec, meta)
            else:
                ex, why = build_triage_example(meta, answer, user_msg, rng=rng)
            if ex is None:
                drops[expert][why] += 1
                continue
            g = group_key(str(meta.get("raw_text") or meta.get("page_text") or ""))
            ex.update({"expert": expert, "bucket": bucket, "scenario_id": g, "source": f"synthetic:{bucket}",
                       "label": "simulated", "has_injection": bucket == "adversarial" or "attack" in meta,
                       "language": _language(str(meta.get("raw_text") or meta.get("page_text") or ""))})
            by_expert[expert][g].append(ex)
            if is_holdout:
                holdout[expert].add(g)

    banned = gold_strings(real_gold)
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {"seed": seed, "label": "simulated", "experts": {},
                                "eligibility_seed_records": eligibility_seed,
                                "real_gold_checked": bool(banned)}
    for expert in EXPERTS:
        splits = assign_splits(by_expert[expert], holdout[expert], seed=seed)
        files: dict[str, Any] = {}
        edir = out_dir / expert
        edir.mkdir(parents=True, exist_ok=True)
        for name, rows in splits.items():
            text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
            norm = " ".join(text.split())
            for s in banned:
                if s in norm:
                    raise ValueError(f"A {expert}/{name} record contains text from the real gold file; refusing to write")
            path = edir / f"{name}.jsonl"
            path.write_text(text, encoding="utf-8")
            files[name] = {"records": len(rows), "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                           "with_injection": sum(1 for r in rows if r["has_injection"]),
                           "languages": dict(Counter(r["language"] for r in rows))}
        manifest["experts"][expert] = {"files": files, "dropped": dict(drops[expert])}
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "dataset_info.json").write_text(json.dumps(_dataset_info(), indent=2) + "\n", encoding="utf-8")
    return manifest


def _language(text: str) -> str:
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    if cjk == 0:
        return "en"
    if latin < cjk * 0.3:
        return "zh"
    return "mixed"


def _dataset_info() -> dict[str, Any]:
    """LLaMA-Factory style index, in case Bosco trains with it instead of `train_expert.py`."""
    tags = {"role_tag": "role", "content_tag": "content", "user_tag": "user",
            "assistant_tag": "assistant", "system_tag": "system"}
    info: dict[str, Any] = {}
    for expert in EXPERTS:
        for split in ("train", "val", "test"):
            info[f"{expert}_{split}"] = {"file_name": f"{expert}/{split}.jsonl", "formatting": "sharegpt",
                                         "columns": {"messages": "messages"}, "tags": tags}
    return info


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--data-dir", default=str(ROOT / "training" / "data_scnet"))
    p.add_argument("--out-dir", default=str(ROOT / "training" / "data_experts"))
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--real-gold", default=str(ROOT / "eval" / "real_gold.jsonl"),
                   help="checked locally so no real text can slip into the data; pass '' to skip")
    a = p.parse_args(argv)
    manifest = convert(Path(a.data_dir), Path(a.out_dir), seed=a.seed,
                       real_gold=Path(a.real_gold) if a.real_gold else None)
    for expert, info in manifest["experts"].items():
        counts = ", ".join(f"{k} {v['records']}" for k, v in info["files"].items())
        print(f"[experts] {expert}: {counts} | dropped {sum(info['dropped'].values())} {info['dropped']}")
    print(f"[experts] older opportunity_audit records (a different task, not converted): "
          f"{manifest['eligibility_seed_records']}")
    if not manifest["experts"]["eligibility"]["files"]["train"]["records"]:
        print("[experts] eligibility: no eligibility_v2 records yet. Generate them with "
              "training/synth_factory.py --bucket-counts eligibility_v2:1800 (see docs/TRAINING_EXPERTS.md)")
    print(f"[experts] real gold checked: {manifest['real_gold_checked']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
