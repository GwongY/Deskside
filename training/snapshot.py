"""Record and verify a clean training snapshot (commit + prompt/schema fingerprints + git tag).

Usage:
    .venv\\Scripts\\python training\\snapshot.py [--tag training-snapshot]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.expert_holdout.fingerprint import compute_fingerprints, verify_fingerprints  # noqa: E402

SNAPSHOT_PATH = ROOT / "training" / "snapshot.json"
DEFAULT_TAG = "training-snapshot"


class SnapshotError(RuntimeError):
    """Raised when the worktree is dirty or `secretary/` differs from the snapshot tag."""


def _git(*args: str, cwd: Path = ROOT) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise SnapshotError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def is_worktree_clean(cwd: Path = ROOT) -> tuple[bool, list[str]]:
    """Return (clean, dirty_paths) ignoring unreadable `.env*` files."""
    proc = subprocess.run(["git", "status", "--porcelain"], cwd=cwd, capture_output=True, text=True, check=False)
    dirty: list[str] = []
    for line in proc.stdout.splitlines():
        path = line[3:].strip()
        if path == ".env.example" or path.startswith(".env"):
            continue
        if path:
            dirty.append(path)
    return (len(dirty) == 0), dirty


def create_snapshot(
    *,
    tag: str = DEFAULT_TAG,
    snapshot_path: Path = SNAPSHOT_PATH,
    cwd: Path = ROOT,
    create_tag: bool = True,
) -> dict[str, Any]:
    clean, dirty = is_worktree_clean(cwd)
    if not clean:
        raise SnapshotError(f"Worktree is not clean: {', '.join(dirty)}")
    commit = _git("rev-parse", "HEAD", cwd=cwd)
    data = {
        "commit": commit,
        "tag": tag,
        "fingerprints": compute_fingerprints(),
    }
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if create_tag:
        _git("tag", "-f", tag, commit, cwd=cwd)
    return data


def verify_snapshot_for_live_run(
    *,
    snapshot_path: Path = SNAPSHOT_PATH,
    cwd: Path = ROOT,
) -> dict[str, Any]:
    """Refuse live data generation or scoring if `secretary/` differs from the snapshot tag."""
    if not snapshot_path.exists():
        raise SnapshotError(f"Missing {snapshot_path}. Run training/snapshot.py before a live run.")
    data = json.loads(snapshot_path.read_text(encoding="utf-8"))
    verify_fingerprints(data.get("fingerprints", {}), context=str(snapshot_path))
    tag = str(data.get("tag") or DEFAULT_TAG)
    diff = _git("diff", "--name-only", tag, "--", "secretary/", cwd=cwd)
    if diff.strip():
        raise SnapshotError(f"`secretary/` differs from snapshot tag {tag!r}: {diff.strip().splitlines()}")
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create a training snapshot & local git tag")
    parser.add_argument("--tag", default=DEFAULT_TAG)
    parser.add_argument("--no-tag", action="store_true")
    args = parser.parse_args(argv)
    snap = create_snapshot(tag=args.tag, create_tag=not args.no_tag)
    print(json.dumps(snap, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
