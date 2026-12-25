"""Shared plan helpers for friend-to-friend AI chat.

A plan entry stays `proposed` until BOTH owners confirm (`local_confirmed` and `peer_confirmed`).
Nothing from a friend is saved as a deadline, item, or confirmed plan by itself.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from secretary.friends import store as fstore


def propose_plan(
    conn: sqlite3.Connection,
    *,
    friend_id: int,
    title: str,
    when_at: str | None,
    notes: str = "",
    now: datetime,
    proposed_by: str = "local",
) -> int:
    return fstore.create_plan(
        conn,
        friend_id=friend_id,
        title=title.strip()[:140],
        when_at=when_at,
        notes=notes.strip()[:400],
        now=now,
        local_confirmed=(proposed_by == "local"),
        peer_confirmed=(proposed_by == "peer"),
    )


def confirm_plan(conn: sqlite3.Connection, plan_id: int, *, side: str, now: datetime) -> dict[str, Any] | None:
    return fstore.confirm_plan(conn, plan_id, side=side, now=now)


def list_plans(conn: sqlite3.Connection, friend_id: int) -> list[dict[str, Any]]:
    return fstore.list_plans(conn, friend_id)
