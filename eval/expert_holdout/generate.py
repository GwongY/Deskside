"""Generate and verify all held-out evaluation suites in `eval/expert_holdout/` [Simulated].

Usage:
    .venv\\Scripts\\python eval\\expert_holdout\\generate.py [--set 1|2] [--out eval/expert_holdout/data]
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
    index_candidate_items,
    load_existing_eval_index,
)

DEFAULT_OUT = Path(__file__).resolve().parent / "data"
DEFAULT_OUT_SET2 = Path(__file__).resolve().parent / "data_set2"


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def generate_all(
    out_dir: Path | None = None,
    *,
    set_id: int = 1,
    check_overlap: bool = True,
) -> dict[str, Any]:
    if set_id not in (1, 2):
        raise ValueError(f"Unsupported set_id: {set_id}")
    target = out_dir or (DEFAULT_OUT if set_id == 1 else DEFAULT_OUT_SET2)

    agent = build_agent_holdout(set_id=set_id)
    apps = build_apps_holdout(set_id=set_id)
    mail = build_mail_holdout(set_id=set_id)
    chat = build_chat_holdout(set_id=set_id)

    if check_overlap:
        ref = load_existing_eval_index(ROOT)
        for name, rows in (("agent", agent), ("apps", apps), ("mail", mail), ("chat", chat)):
            hits = check_no_overlap(rows, ref, prefix=f"holdout_s{set_id}/{name}")
            total = sum(len(v) for v in hits.values())
            if total > 0:
                raise RuntimeError(f"Overlap detected for holdout_s{set_id}/{name}:\n{format_overlap_summary(hits)}")
        if set_id == 2 and (DEFAULT_OUT / "manifest.json").exists():
            # Also verify Set 2 has zero overlap with Set 1
            for name, rows in (("agent", agent), ("apps", apps), ("mail", mail), ("chat", chat)):
                s1_file = DEFAULT_OUT / f"{name}.jsonl"
                if s1_file.exists():
                    s1_rows = [json.loads(ln) for ln in s1_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
                    s1_idx = index_candidate_items(s1_rows, prefix=f"holdout_s1/{name}")
                    hits = check_no_overlap(rows, s1_idx, prefix=f"holdout_s2/{name}")
                    if sum(len(v) for v in hits.values()) > 0:
                        raise RuntimeError(f"Overlap between set 2 and set 1 ({name}):\n{format_overlap_summary(hits)}")

    _write_jsonl(target / "agent.jsonl", agent)
    _write_jsonl(target / "apps.jsonl", apps)
    _write_jsonl(target / "mail.jsonl", mail)
    _write_jsonl(target / "chat.jsonl", chat)

    manifest = {
        "label": "simulated",
        "set_id": set_id,
        "fingerprints": compute_fingerprints(),
        "counts": {
            "agent": len(agent),
            "apps": len(apps),
            "mail": len(mail),
            "chat": len(chat),
        },
        "agent_code_finished": sum(1 for t in agent if t["answer_key"].get("code_finished")),
    }
    (target / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate held-out evaluation suites [Simulated]")
    parser.add_argument("--set", dest="set_id", type=int, choices=(1, 2), default=1, help="Holdout set 1 (default) or 2 (kept apart for second comparison)")
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--no-overlap-check", action="store_true")
    args = parser.parse_args(argv)
    manifest = generate_all(args.out, set_id=args.set_id, check_overlap=not args.no_overlap_check)
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
