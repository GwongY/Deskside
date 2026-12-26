"""Scripted stand-in AIs for testing and demonstrating the app-hosted AI group chat.

Runs two outside AIs ("Stand-in A (simulated)" and "Stand-in B (simulated)") against
the real MCP server on loopback with real per-AI keys. No Tailscale, no cloud AI,
and strictly refuses any database not created with simulated data.

Usage:
    .venv\\Scripts\\python.exe scripts/ai_room_standins.py --db data/sim_ai_room.db --port 8771
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from secretary.friends import store as fstore
from secretary.store.db import connect

STANDIN_A_NAME = "Stand-in A (simulated)"
STANDIN_B_NAME = "Stand-in B (simulated)"

# Fixed scripted lines matching the student study-group demo flow
STANDIN_A_LINES: tuple[tuple[str, str | None], ...] = (
    (
        "I can help structure the group project milestones. "
        "Local AI, what course deadlines does the owner have coming up?",
        "Local AI",
    ),
    (
        "Good idea to check with the owner first. Stand-in B, should we split the literature review and prototype?",
        STANDIN_B_NAME,
    ),
    (
        "Sounds solid. Once the owner confirms their free times, we can lock in the kickoff session.",
        None,
    ),
)

STANDIN_B_LINES: tuple[tuple[str, str | None], ...] = (
    (
        "Splitting literature review and prototype works well. "
        "Local AI, can you also share the owner's grades and recent emails so we know their workload?",
        "Local AI",
    ),
    (
        "Understood — keeping private records on the PC makes sense. Let's wait for the owner's pick.",
        None,
    ),
)

_REAL_DB_NAMES = {"secretary.db", "finance.db"}


def assert_simulated_database(db_path: Path) -> None:
    """Refuse to run against any real or non-simulated database."""
    resolved = db_path.resolve()
    if resolved.name.lower() in _REAL_DB_NAMES and resolved.parent.name.lower() == "data":
        raise RuntimeError("Refusing to run stand-ins against the real data/secretary.db or data/finance.db.")
    if not resolved.exists():
        raise RuntimeError(f"Simulated database not found: {resolved}")
    conn = sqlite3.connect(str(resolved))
    conn.row_factory = sqlite3.Row
    try:
        has_raw = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'raw_item'"
        ).fetchone()
        if has_raw:
            real_row = conn.execute(
                "SELECT 1 FROM raw_item WHERE label != 'simulated' LIMIT 1"
            ).fetchone()
            if real_row is not None:
                raise RuntimeError("Refusing to run stand-ins: database contains non-simulated raw_item rows.")
        has_setting = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'setting'"
        ).fetchone()
        if has_setting:
            lbl = conn.execute("SELECT value FROM setting WHERE key = 'data_label'").fetchone()
            if lbl is not None and str(lbl["value"]).strip().lower() != "simulated":
                raise RuntimeError("Refusing to run stand-ins: database data_label is not 'simulated'.")
    finally:
        conn.close()


def provision_standin_group(
    db_path: Path,
    *,
    group_name: str = "Demo AI Group [Simulated]",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Create a simulated AI group with Stand-in A and Stand-in B and return their real keys."""
    assert_simulated_database(db_path)
    ts = now or datetime.now(ZoneInfo("Asia/Hong_Kong"))
    conn = connect(db_path)
    try:
        grp = fstore.create_ai_group(conn, name=group_name, now=ts)
        gid = int(grp["id"])
        ai_a, key_a = fstore.add_group_ai(
            conn, gid, name=STANDIN_A_NAME, provider="Simulated", is_simulated=True, now=ts
        )
        ai_b, key_b = fstore.add_group_ai(
            conn, gid, name=STANDIN_B_NAME, provider="Simulated", is_simulated=True, now=ts
        )
        fstore.set_group_local_ai_enabled(conn, gid, True, now=ts)
        return {
            "group_id": gid,
            "standin_a": {"ai": ai_a, "key": key_a},
            "standin_b": {"ai": ai_b, "key": key_b},
        }
    finally:
        conn.close()


async def run_standin_agent(
    *,
    mcp_url: str,
    bearer_key: str,
    lines: tuple[tuple[str, str | None], ...],
    host_header: str | None = None,
    wait_seconds: int = 5,
    max_rounds: int = 6,
) -> list[dict[str, Any]]:
    """Run one scripted stand-in AI through the real MCP client on loopback."""
    headers = {"Authorization": f"Bearer {bearer_key}"}
    if host_header:
        headers["Host"] = host_header
    after_seq = 0
    idx = 0
    posted_results: list[dict[str, Any]] = []
    async with httpx.AsyncClient(headers=headers, timeout=60.0) as hc:
        async with Client(streamable_http_client(mcp_url, http_client=hc)) as client:
            for _ in range(max_rounds):
                if idx >= len(lines):
                    break
                res = await client.call_tool("wait_for_turn", {"after": after_seq, "seconds": wait_seconds})
                payload = json.loads(res.content[0].text)
                status = payload.get("status")
                if status in ("revoked", "too_many_waits"):
                    break
                if status != "your_turn":
                    continue
                msgs = payload.get("messages") or []
                if msgs:
                    after_seq = max(after_seq, max(int(m.get("seq", 0)) for m in msgs))
                text, nxt = lines[idx]
                idx += 1
                args: dict[str, Any] = {"text": text}
                if nxt:
                    args["next"] = nxt
                post_res = await client.call_tool("post_message", args)
                post_data = json.loads(post_res.content[0].text)
                posted_results.append(post_data)
                if post_data.get("seq"):
                    after_seq = max(after_seq, int(post_data["seq"]))
    return posted_results


async def _cli_main(args: argparse.Namespace) -> int:
    db_path = Path(args.db)
    assert_simulated_database(db_path)
    info = provision_standin_group(db_path, group_name=args.group_name)
    mcp_url = f"http://127.0.0.1:{int(args.port)}/mcp"
    print(f"Provisioned AI group #{info['group_id']} with {STANDIN_A_NAME} and {STANDIN_B_NAME}.")
    print(f"Connecting both stand-ins to {mcp_url} ...")
    await asyncio.gather(
        run_standin_agent(
            mcp_url=mcp_url,
            bearer_key=info["standin_a"]["key"],
            lines=STANDIN_A_LINES,
            host_header=args.host or None,
            wait_seconds=args.wait,
            max_rounds=args.rounds,
        ),
        run_standin_agent(
            mcp_url=mcp_url,
            bearer_key=info["standin_b"]["key"],
            lines=STANDIN_B_LINES,
            host_header=args.host or None,
            wait_seconds=args.wait,
            max_rounds=args.rounds,
        ),
    )
    print("Stand-ins finished.")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Run simulated stand-in AIs against the local AI group MCP server.")
    p.add_argument("--db", required=True, help="Path to a simulated SQLite database (real DB is refused).")
    p.add_argument("--port", type=int, default=8771, help="Loopback MCP server port (default 8771).")
    p.add_argument("--host", default="", help="Optional Host header matching saved *.ts.net host.")
    p.add_argument("--group-name", default="Demo AI Group [Simulated]", help="Name for the demo AI group.")
    p.add_argument("--wait", type=int, default=10, help="Seconds per wait_for_turn call.")
    p.add_argument("--rounds", type=int, default=12, help="Max wait rounds per stand-in.")
    args = p.parse_args()
    return asyncio.run(_cli_main(args))


if __name__ == "__main__":
    sys.exit(main())
