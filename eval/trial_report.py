"""Generate `docs/submission/USER_TRIAL.md` strictly from `data/trial/results.csv`.

Never invents data or reads any other file. Labels the report `[Real] people, made-up inbox`.
If fewer than 5 people are in the CSV, explicitly states "too few to compare".
Never quotes percentages for "users in general".
"""
from __future__ import annotations

import argparse
import csv
from collections import Counter
from pathlib import Path
from statistics import median
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = REPO_ROOT / "data" / "trial" / "results.csv"
DEFAULT_OUTPUT = REPO_ROOT / "docs" / "submission" / "USER_TRIAL.md"
MIN_COMPARE = 5


def _float(val: Any) -> float | None:
    try:
        s = str(val).strip()
        return float(s) if s != "" else None
    except ValueError:
        return None


def _int(val: Any) -> int | None:
    try:
        s = str(val).strip()
        return int(float(s)) if s != "" else None
    except ValueError:
        return None


def load_results(csv_path: Path) -> list[dict[str, str]]:
    if not csv_path.exists():
        return []
    with csv_path.open("r", encoding="utf-8", newline="") as f:
        return [dict(r) for r in csv.DictReader(f)]


def build_report(rows: list[dict[str, str]], *, source_label: str = "data/trial/results.csv") -> str:
    n = len(rows)
    lines: list[str] = [
        "# User Trial Report",
        "",
        "**Label:** `[Real] people, made-up inbox`",
        f"**Source file:** `{source_label}`",
        f"**Participants recorded:** {n}",
        "",
    ]
    if n < MIN_COMPARE:
        lines.extend([
            "## Status: too few to compare",
            "",
            f"Only {n} participant(s) recorded so far (minimum {MIN_COMPARE} needed before comparing medians). "
            "Run more sessions with `scripts/trial.py` and re-run `eval/trial_report.py`.",
            "",
        ])
    if n == 0:
        lines.extend([
            "## Limits",
            "- No sessions have been recorded yet.",
            "- Results come only from the CSV file above and never extrapolate to users in general.",
            "",
        ])
        return "\n".join(lines)

    hand_times = [v for r in rows if (v := _float(r.get("hand_total_sec"))) is not None]
    app_times = [v for r in rows if (v := _float(r.get("app_total_sec"))) is not None]
    hand_scores = [v for r in rows if (v := _int(r.get("hand_correct"))) is not None]
    app_scores = [v for r in rows if (v := _int(r.get("app_correct"))) is not None]
    ease_hand = [v for r in rows if (v := _int(r.get("ease_hand"))) is not None]
    ease_app = [v for r in rows if (v := _int(r.get("ease_app"))) is not None]

    if n >= MIN_COMPARE:
        lines.extend([
            "## Summary (Medians)",
            "",
            "| Method | Median time (s) | Median correct (out of 5) | Median ease (1–7) |",
            "|---|---:|---:|---:|",
            f"| By hand | {median(hand_times):.1f} | {median(hand_scores):.1f} | "
            f"{(f'{median(ease_hand):.1f}' if ease_hand else '—')} |",
            f"| With the app | {median(app_times):.1f} | {median(app_scores):.1f} | "
            f"{(f'{median(ease_app):.1f}' if ease_app else '—')} |",
            "",
        ])

    lines.extend([
        "## Per-Person Results (Own Difference)",
        "",
        "| ID | Group | Order | Hand (s) | App (s) | Time diff (App - Hand) | Hand (/5) | App (/5) | Score diff (App - Hand) | Ease (Hand / App) |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---|",
    ])
    for r in rows:
        pid = r.get("participant_id", "")
        kind = r.get("user_kind", "")
        order = r.get("order_code", "")
        ht = _float(r.get("hand_total_sec"))
        at = _float(r.get("app_total_sec"))
        hs = _int(r.get("hand_correct"))
        as_ = _int(r.get("app_correct"))
        eh = r.get("ease_hand", "") or "—"
        ea = r.get("ease_app", "") or "—"
        tdiff = f"{(at - ht):+.1f}s" if ht is not None and at is not None else "—"
        sdiff = f"{(as_ - hs):+d}" if hs is not None and as_ is not None else "—"
        lines.append(
            f"| {pid} | {kind} | {order} | "
            f"{(f'{ht:.1f}' if ht is not None else '—')} | {(f'{at:.1f}' if at is not None else '—')} | {tdiff} | "
            f"{(str(hs) if hs is not None else '—')} | {(str(as_) if as_ is not None else '—')} | {sdiff} | {eh} / {ea} |"
        )
    lines.append("")

    use_counts = Counter(r.get("would_use", "") for r in rows if r.get("would_use"))
    pay_counts = Counter(r.get("pay_monthly", "") for r in rows if r.get("pay_monthly"))
    kind_counts = Counter(r.get("user_kind", "") for r in rows if r.get("user_kind"))

    lines.extend([
        "## Ratings & Responses",
        "",
        f"- **Participant groups:** {', '.join(f'{k}: {v}' for k, v in sorted(kind_counts.items())) or 'none'}",
        f"- **Would use in daily life:** {', '.join(f'{k}: {v}' for k, v in sorted(use_counts.items())) or 'none'}",
        f"- **Monthly willingness to pay:** {', '.join(f'{k}: {v}' for k, v in sorted(pay_counts.items())) or 'none'}",
        "",
    ])

    comments = [(r.get("participant_id", ""), (r.get("comment") or "").strip()) for r in rows if (r.get("comment") or "").strip()]
    if comments:
        lines.append("### Participant comments")
        lines.append("")
        for pid, c in comments:
            lines.append(f"- **{pid}:** {c}")
        lines.append("")

    lines.extend([
        "## Limits",
        "",
        f"- Small in-person sample ({n} people, all aged 18+). Results describe only the people tested and do not represent users in general.",
        "- Both inboxes (A and B, 20 messages each) are made-up Hong Kong everyday scenarios, not the participants' own mailboxes.",
        "- Order (hand first vs app first) and inbox (A vs B) were counterbalanced across participants to reduce practice effects.",
        "- No names, contacts, voice recordings, or real personal emails were collected.",
        "",
    ])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write docs/submission/USER_TRIAL.md from trial results CSV.")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)

    rows = load_results(args.input)
    report = build_report(rows, source_label=str(args.input.as_posix()))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report, encoding="utf-8")
    print(f"Wrote {args.output} ({len(rows)} participant(s)).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
