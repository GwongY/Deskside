"""Skip, edit, add a note or bring back one item. The owner's own button presses, each with an undo."""
from __future__ import annotations

from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from secretary import requestlog, undo
from secretary.bot import commands
from secretary.dashboard.parts import DashboardParts
from secretary.dashboard.payloads import ConfirmPayload, _one_line
from secretary.pipeline import item_care, reminders
from secretary.store import repo
from secretary.store.db import connect


class ItemEditPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=repo.ITEM_TEXT_MAX)
    note: str | None = Field(default=None, max_length=item_care.NOTE_MAX)
    date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    time: str = Field(default="", pattern=r"^(\d{2}:\d{2})?$")
    remind: int | None = Field(default=None, ge=-1, le=reminders.LONGEST)  # minutes before, -1 never


def register(app: FastAPI, parts: DashboardParts) -> None:
    guard_mutation, settings, now = parts.guard_mutation, parts.settings, parts._now

    def _open(item_id: int, what: str):
        parts._no_my_data_in_sandbox()
        conn = connect(parts.db_path)
        if conn.execute("SELECT 1 FROM item WHERE id = ? AND status = 'active'", (item_id,)).fetchone() is None:
            conn.close()
            raise HTTPException(status_code=404, detail="That is not on your list any more.")
        requestlog.log(conn, "dashboard", "", what, now=now())
        return conn

    @app.post("/api/items/{item_id}/skip", dependencies=[Depends(guard_mutation)])
    def api_item_skip(item_id: int, body: ConfirmPayload) -> dict[str, Any]:
        conn = _open(item_id, "item_skip")
        try:
            return {"ok": True, "undo_id": item_care.skip(conn, item_id, now=now(), tz=settings.tz),
                    "message": "Hidden. If the same notice comes again, it stays hidden."}
        finally:
            conn.close()

    @app.post("/api/items/{item_id}/for-me", dependencies=[Depends(guard_mutation)])
    def api_item_for_me(item_id: int, body: ConfirmPayload) -> dict[str, Any]:
        conn = _open(item_id, "item_for_me")
        try:
            return {"ok": True, "undo_id": item_care.is_for_me(conn, item_id, now=now()), "message": "Back on your list."}
        finally:
            conn.close()

    @app.post("/api/items/{item_id}/edit", dependencies=[Depends(guard_mutation)])
    def api_item_edit(item_id: int, body: ItemEditPayload) -> dict[str, Any]:
        """Title, date, time and note together. The date goes first: a wrong one changes nothing."""
        try:
            title = _one_line(body.title)
        except ValueError:
            raise HTTPException(status_code=400, detail="Use plain text on one line.") from None
        if body.title is not None and not title:
            raise HTTPException(status_code=400, detail="The title cannot be empty.")
        conn = _open(item_id, "item_edit")
        try:
            undos: list[int] = []
            if body.date:
                before = undo.read_state(conn, "fix_date", {"item_id": item_id})
                said = commands.cmd_fix_date(conn, item_id, date_str=body.date, time_str=body.time, now=now(), tz=settings.tz)
                if not said.startswith("\u270f"):
                    raise HTTPException(status_code=400, detail="That is not a date I can use.")
                after = undo.read_state(conn, "fix_date", {"item_id": item_id})
                if before != after:
                    row = conn.execute("SELECT MAX(id) FROM undo_entry WHERE kind = 'fix_date'").fetchone()
                    undos += [int(row[0])] if row and row[0] else []
            note = None if body.note is None else body.note.strip()
            changed = item_care.edit(conn, item_id, title=title, note=note, now=now())
            undos += [changed] if changed else []
            ring = reminders.set_item(conn, item_id, body.remind, now=now()) if body.remind is not None else None
            undos += [ring] if ring else []
            return {"ok": True, "undo_ids": undos, "message": "Saved." if undos else "Nothing changed."}
        finally:
            conn.close()
