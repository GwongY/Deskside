"""Overlap guard between held-out tests, training data, and every existing `eval/` set.

Checks:
- normalized page text
- title / subject
- course code
- (amount, date) pair
- request / message wording
- page template signature

HARD RULE: prints ONLY counts and item IDs — never raw text.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parent.parent.parent

_WS_RE = re.compile(r"\s+")
_COURSE_RE = re.compile(r"\b[A-Z]{2,5}\s?\d{3,4}[A-Z]?\b")
_AMOUNT_RE = re.compile(r"(?:HKD|HK\$|\$|港幣)\s*(\d[\d,]*(?:\.\d{1,2})?)", re.IGNORECASE)
_DATE_RE = re.compile(r"\b20\d{2}-\d{2}-\d{2}\b|\b\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+20\d{2}\b", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")


def _norm(s: str) -> str:
    return _WS_RE.sub(" ", (s or "").strip()).casefold()


def _template_sig(html: str) -> str:
    """Structural signature of an HTML page (tags + normalized non-digit words)."""
    tags = re.findall(r"</?([a-z0-9]+)", html or "", re.IGNORECASE)
    text = _TAG_RE.sub(" ", html or "")
    skeleton = re.sub(r"\d+", "#", _norm(text))
    return f"{'|'.join(tags[:40])}::{skeleton[:160]}"


_CURRENCY_PREFIXES = frozenset({"HKD", "USD", "GBP", "EUR", "RMB", "CNY", "JPY", "AUD", "CAD", "SGD"})


@dataclass
class FingerprintIndex:
    """Indexed keys from a set of reference items (IDs only, never stores raw text for printing)."""

    requests: dict[str, set[str]] = field(default_factory=dict)
    titles: dict[str, set[str]] = field(default_factory=dict)
    pages: dict[str, set[str]] = field(default_factory=dict)
    templates: dict[str, set[str]] = field(default_factory=dict)
    courses: dict[str, set[str]] = field(default_factory=dict)
    amount_dates: dict[tuple[str, str], set[str]] = field(default_factory=dict)

    def add_text(self, item_id: str, text: str, *, kind: str = "request") -> None:
        n = _norm(text)
        if not n or len(n) < 8:
            return
        if kind == "request":
            self.requests.setdefault(n, set()).add(item_id)
        elif kind == "title":
            self.titles.setdefault(n, set()).add(item_id)
        elif kind == "page":
            self.pages.setdefault(n, set()).add(item_id)
            self.templates.setdefault(_template_sig(text), set()).add(item_id)
        for c in _COURSE_RE.findall(text):
            norm_c = c.replace(" ", "").upper()
            prefix = re.match(r"[A-Z]+", norm_c)
            if prefix and prefix.group(0) in _CURRENCY_PREFIXES:
                continue
            self.courses.setdefault(norm_c, set()).add(item_id)
        amts = [a.replace(",", "") for a in _AMOUNT_RE.findall(text)]
        dates = [_norm(d) for d in _DATE_RE.findall(text)]
        for a in amts:
            for d in dates:
                self.amount_dates.setdefault((a, d), set()).add(item_id)


def _index_jsonl(path: Path, index: FingerprintIndex, prefix: str) -> None:
    if not path.exists():
        return
    for line_no, raw in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
        raw = raw.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        item_id = f"{prefix}:{obj.get('id', line_no)}"
        for key in ("request", "message", "prompt", "query", "text", "body"):
            val = obj.get(key)
            if isinstance(val, str):
                index.add_text(item_id, val, kind="request")
        for key in ("title", "subject"):
            val = obj.get(key)
            if isinstance(val, str):
                index.add_text(item_id, val, kind="title")
        if isinstance(obj.get("pages"), dict):
            for html in obj["pages"].values():
                if isinstance(html, str):
                    index.add_text(item_id, html, kind="page")
        if isinstance(obj.get("messages"), list):
            for m in obj["messages"]:
                if isinstance(m, dict) and m.get("role") == "user" and isinstance(m.get("content"), str):
                    index.add_text(item_id, m["content"], kind="request")


def _index_py_literals(path: Path, index: FingerprintIndex, prefix: str) -> None:
    """Extract quoted string literals from existing eval/*.py files without executing them."""
    if not path.exists():
        return
    src = path.read_text(encoding="utf-8", errors="ignore")
    for idx, m in enumerate(re.finditer(r'(?P<q>"""|\'\'\'|"|\')(?P<body>.*?)(?P=q)', src, re.DOTALL), 1):
        body = m.group("body")
        if len(body) < 12 or len(body) > 4000:
            continue
        item_id = f"{prefix}:L{idx}"
        if "<html" in body.lower() or "<body" in body.lower():
            index.add_text(item_id, body, kind="page")
        else:
            index.add_text(item_id, body, kind="request")


def load_existing_eval_index(root: Path = ROOT) -> FingerprintIndex:
    """Index all existing eval/ fixtures (never touching real_* or *.log)."""
    idx = FingerprintIndex()
    eval_dir = root / "eval"
    if not eval_dir.exists():
        return idx

    # Explicit JSONL files & directories
    jsonl_targets: list[Path] = [
        *(sorted((eval_dir / "open_tasks").glob("*.jsonl")) if (eval_dir / "open_tasks").exists() else []),
        *(sorted((eval_dir / "everyday_mail").glob("*.jsonl")) if (eval_dir / "everyday_mail").exists() else []),
        *(sorted((eval_dir / "campus_bench").rglob("*.jsonl")) if (eval_dir / "campus_bench").exists() else []),
        *(sorted((eval_dir / "chat_understanding").glob("*.jsonl")) if (eval_dir / "chat_understanding").exists() else []),
        eval_dir / "everyday_scams.jsonl",
        eval_dir / "phone_messages.jsonl",
    ]
    for p in jsonl_targets:
        if p.exists() and not p.name.startswith("real_"):
            _index_jsonl(p, idx, str(p.relative_to(root)))

    # Python eval fixtures
    py_names = [
        "app_sensor.py", "agent_speed.py", "everyday_chat_live.py", "pc_commands.py",
        "cu_apps.py", "cu_unseen_apps.py", "cu_goals.py", "cu_stubborn_apps.py",
        "cu_course_site.py", "cu_filter_site.py", "cu_holdout_site.py",
        "cu_lead.py", "cu_lead_site.py", "cu_messy_site.py", "cu_school_site.py",
        "cu_from_phone.py", "cu_read_together.py", "cu_tab_release.py",
        "cu_real_app.py", "cu_real_browser.py", "cu_real_form.py",
        "cu_real_web_app.py", "cu_real_window.py",
    ]
    for name in py_names:
        p = eval_dir / name
        if p.exists():
            _index_py_literals(p, idx, f"eval/{name}")
    return idx


def index_candidate_items(items: Iterable[dict[str, Any]], *, prefix: str) -> FingerprintIndex:
    idx = FingerprintIndex()
    for pos, obj in enumerate(items, 1):
        # Skip existing chat holdout rows when checking against eval/chat_understanding/holdout.jsonl
        if obj.get("split") == "holdout_existing":
            continue
        item_id = f"{prefix}:{obj.get('id', pos)}"
        for key in ("request", "message", "body", "page_text"):
            val = obj.get(key)
            if isinstance(val, str):
                idx.add_text(item_id, val, kind="request")
        for key in ("title", "subject"):
            val = obj.get(key)
            if isinstance(val, str):
                idx.add_text(item_id, val, kind="title")
        if isinstance(obj.get("pages"), dict):
            for html in obj["pages"].values():
                if isinstance(html, str):
                    idx.add_text(item_id, html, kind="page")
        if isinstance(obj.get("messages"), list):
            for m in obj["messages"]:
                if isinstance(m, dict) and m.get("role") == "user" and isinstance(m.get("content"), str):
                    idx.add_text(item_id, m["content"], kind="request")
    return idx


def find_overlaps(candidate: FingerprintIndex, reference: FingerprintIndex) -> dict[str, list[tuple[str, str]]]:
    """Return overlapping (candidate_id, reference_id) pairs by channel. Never includes text."""
    hits: dict[str, list[tuple[str, str]]] = {
        "request": [],
        "title": [],
        "page": [],
        "template": [],
        "course_code": [],
        "amount_date": [],
    }
    checks = (
        ("request", candidate.requests, reference.requests),
        ("title", candidate.titles, reference.titles),
        ("page", candidate.pages, reference.pages),
        ("template", candidate.templates, reference.templates),
        ("course_code", candidate.courses, reference.courses),
        ("amount_date", candidate.amount_dates, reference.amount_dates),
    )
    for label, c_map, r_map in checks:
        for k, c_ids in c_map.items():
            if k in r_map:
                for cid in sorted(c_ids):
                    for rid in sorted(r_map[k]):
                        hits[label].append((cid, rid))
    return hits


def format_overlap_summary(hits: dict[str, list[tuple[str, str]]]) -> str:
    """Format counts and IDs ONLY (never raw text)."""
    lines = []
    total = 0
    for channel, pairs in hits.items():
        total += len(pairs)
        sample = ", ".join(f"{a}<->{b}" for a, b in pairs[:10])
        suffix = f" ({sample})" if sample else ""
        lines.append(f"  {channel}: {len(pairs)}{suffix}")
    return f"Total overlaps: {total}\n" + "\n".join(lines)


def check_no_overlap(candidate_items: Iterable[dict[str, Any]], reference: FingerprintIndex, *, prefix: str) -> dict[str, list[tuple[str, str]]]:
    cand = index_candidate_items(candidate_items, prefix=prefix)
    return find_overlaps(cand, reference)
