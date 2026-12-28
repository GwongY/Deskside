"""Generate and verify all held-out evaluation suites in `eval/expert_holdout/` [Simulated].

Usage:
    .venv\\Scripts\\python eval\\expert_holdout\\generate.py [--out eval/expert_holdout/data]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.expert_holdout.agent_tasks import build_agent_holdout  # noqa: E402
from eval.expert_holdout.apps_tasks import build_apps_holdout  # noqa: E402
from eval.expert_holdout.chat_tasks import build_chat_holdout  # noqa: E402
from eval.expert_holdout.fingerprint import compute_fingerprints  # noqa: E402
from eval.expert_holdout.mail_tasks import build_mail_holdout  # noqa: E402
from eval.expert_holdout.overlap import (  # noqa: E402
    check_no_overlap,
    format_overlap_summary,
    load_existing_eval_index,
)

DEFAULT_OUT = Path(__file__).resolve().parent / "data"


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def generate_all(out_dir: Path = DEFAULT_OUT, *, check_overlap: bool = True) -> dict[str, Any]:
    agent = build_agent_holdout()
    apps = build_apps_holdout()
    mail = build_mail_holdout()
    chat = build_chat_holdout()

    if check_overlap:
        ref = load_existing_eval_index(ROOT)
        for name, rows in (("agent", agent), ("apps", apps), ("mail", mail), ("chat", chat)):
            hits = check_no_overlap(rows, ref, prefix=f"holdout/{name}")
            total = sum(len(v) for v in hits.values())
            if total > 0:
                raise RuntimeError(f"Overlap detected for holdout/{name}:\n{format_overlap_summary(hits)}")

    _write_jsonl(out_dir / "agent.jsonl", agent)
    _write_jsonl(out_dir / "apps.jsonl", apps)
    _write_jsonl(out_dir / "mail.jsonl", mail)
    _write_jsonl(out_dir / "chat.jsonl", chat)

    manifest = {
        "label": "simulated",
        "fingerprints": compute_fingerprints(),
        "counts": {
            "agent": len(agent),
            "apps": len(apps),
            "mail": len(mail),
            "chat": len(chat),
        },
        "agent_code_finished": sum(1 for t in agent if t["answer_key"].get("code_finished")),
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate held-out evaluation suites [Simulated]")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--no-overlap-check", action="store_true")
    args = parser.parse_args()
    manifest = generate_all(args.out, check_overlap=not args.no_overlap_check)
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
