"""Home and life API (Part 3 & Part 4 test button): read, add, done, snooze, calendar, wrong."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from secretary import corrections, undo
from secretary.dashboard.parts import DashboardParts
from secretary.pipeline import bills, calendar_book, life as life_mod
from secretary.prefs import load_proactive_prefs, update_proactive_prefs
from secretary.store import finance_db, repo, vault_lock
from secretary.store.db import connect
from secretary.win_notify import BLOCKED_HINT, WindowsReminderNotifier


class AddLifePayload(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    kind: Literal["bill", "renewal", "appointment", "pickup"]
    due_date: date
    due_time: time | None = None


class SnoozePayload(BaseModel):
    hours: int = Field(default=24, ge=1, le=24 * 30)


class NotifyPrefsPayload(BaseModel):
    win_notify_enabled: bool | None = None
    win_notify_show_titles: bool | None = None
    life_enabled: bool | None = None
    mail_enabled: bool | None = None
    urgent_enabled: bool | None = None


def _bill_amounts(settings: Any) -> dict[tuple[str, str], str]:
    """Amounts from the encrypted vault. A locked or missing vault only means that no amount is shown."""
    path = Path(settings.finance_db_path)
    if not path.exists() or vault_lock.is_locked(path.parent):
        return {}
    try:
        fconn = finance_db.connect(path)
        try:
            return bills.shown_amounts(fconn)
        finally:
            fconn.close()
    except Exception:  # noqa: BLE001 - the list of bills must show without the vault
        return {}


def _item_dict(it: life_mod.LifeItem, *, today: date, amounts: dict[tuple[str, str], str]) -> dict[str, Any]:
    return {
        "id": it.item_id,
        "title": life_mod.strip_sensitive(it.title, 120),
        "life_kind": it.life_kind,
        "due_date": it.due_date,
        "due_time": it.due_at.strftime("%H:%M") if (it.time_known and it.due_at) else None,
        "due_words": life_mod.plain_due_words(it.due_date, today=today),
        "due_words_zh": life_mod.plain_due_words(it.due_date, today=today, zh=True),
        "source_label": it.source_label or "Mail",
        "is_bill": it.life_kind == "bill",
        "amount": bills.amount_for(amounts, it.title, it.due_date) if it.life_kind == "bill" else None,
    }


def register(app: FastAPI, parts: DashboardParts) -> None:
    _now, db_path, settings, guard, private = (
        parts._now,
        parts.db_path,
        parts.settings,
        parts.guard_mutation,
        parts._no_my_data_in_sandbox,
    )

    @app.get("/api/life")
    def api_life() -> dict[str, Any]:
        private()
        now = _now().astimezone(settings.tz)
        today = now.date()
        conn = connect(db_path)
        try:
            items = life_mod.load_life_items(conn, tz=settings.tz)
            # Hide currently snoozed items from the active list
            active = [it for it in items if (it.snoozed_until is None or it.snoozed_until <= now)
                      and life_mod.still_shown(it, now=now, tz=settings.tz)]
            p_prefs = load_proactive_prefs(conn)
            amounts = _bill_amounts(settings) if any(it.life_kind == "bill" for it in active) else {}
            serialized = [_item_dict(it, today=today, amounts=amounts) for it in active]
            groups = {
                "bills": [d for d in serialized if d["life_kind"] == "bill"],
                "renewals": [d for d in serialized if d["life_kind"] == "renewal"],
                "appointments": [d for d in serialized if d["life_kind"] == "appointment"],
                "pickups": [d for d in serialized if d["life_kind"] == "pickup"],
            }
            return {
                "groups": groups,
                "nearest": sorted(serialized, key=lambda d: (d["due_date"] < today.isoformat(), d["due_date"] or "9999"))[:3],
                "total": len(serialized),
                "settings": {
                    "life_enabled": p_prefs.life_enabled,
                    "mail_enabled": p_prefs.mail_enabled,
                    "urgent_enabled": p_prefs.urgent_enabled,
                    "win_notify_enabled": p_prefs.win_notify_enabled,
                    "win_notify_show_titles": p_prefs.win_notify_show_titles,
                },
            }
        finally:
            conn.close()

    @app.post("/api/life", dependencies=[Depends(guard)])
    def api_life_add(payload: AddLifePayload) -> dict[str, Any]:
        private()
        now = _now().astimezone(settings.tz)
        clean_title = life_mod.strip_sensitive(payload.title, 120)
        if not clean_title:
            raise HTTPException(status_code=400, detail="Enter a title.")
        conn = connect(db_path)
        try:
            src_id = repo.upsert_source(conn, kind="manual", name="Added by you")
            raw_id, _ = repo.insert_raw_item(
                conn,
                source_id=src_id,
                external_id=f"manual:{now.isoformat()}:{clean_title[:40]}",
                title=clean_title,
                body_text="",
                url=None,
                fetched_at=now,
                label="simulated" if settings.data_label == "simulated" else "real",
                received_at=now,
            )
            t = payload.due_time or time(9, 0)
            due_dt = datetime.combine(payload.due_date, t, tzinfo=settings.tz)
            item_id = repo.insert_item(
                conn,
                raw_id,
                repo.ItemRow(
                    type="event" if payload.kind == "appointment" else "deadline",
                    title=clean_title,
                    evidence_quote="Added by you",
                    due_at=due_dt,
                    time_known=payload.due_time is not None,
                    due_date=payload.due_date.isoformat(),
                    due_time=payload.due_time.strftime("%H:%M") if payload.due_time else None,
                    confidence=1.0,
                    suspicious=False,
                    item_type="optional_event" if payload.kind == "appointment" else "admin_action",
                    is_mandatory=True,
                    life_kind=payload.kind,
                ),
                now=now,
            )
            repo.mark_extracted(conn, raw_id, now=now)
            repo.audit(conn, "owner", "life_added", {"item_id": item_id, "kind": payload.kind}, now=now)
            return {"ok": True, "id": item_id, "title": clean_title}
        finally:
            conn.close()

    @app.post("/api/life/{item_id}/done", dependencies=[Depends(guard)])
    def api_life_done(item_id: int) -> dict[str, Any]:
        private()
        now = _now()
        conn = connect(db_path)
        try:
            row = conn.execute("SELECT id, status, title FROM item WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="Item not found.")
            prev = str(row["status"])
            tr = undo.begin(conn, "item_done", {"item_id": item_id})
            repo.mark_done(conn, item_id, now=now)
            repo.audit(conn, "life", "item_done", {"item_id": item_id, "from": prev}, now=now)
            uid = undo.finish(tr, conn, now=now)
            return {"ok": True, "id": item_id, "undo_id": uid}
        finally:
            conn.close()

    @app.post("/api/life/{item_id}/snooze", dependencies=[Depends(guard)])
    def api_life_snooze(item_id: int, payload: SnoozePayload | None = None) -> dict[str, Any]:
        private()
        now = _now()
        hours = payload.hours if payload else 24
        until = now + timedelta(hours=hours)
        conn = connect(db_path)
        try:
            row = conn.execute("SELECT id FROM item WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="Item not found.")
            repo.snooze_item(conn, item_id, until=until)
            return {"ok": True, "id": item_id, "snoozed_until": until.isoformat()}
        finally:
            conn.close()

    @app.post("/api/life/{item_id}/calendar", dependencies=[Depends(guard)])
    def api_life_calendar(item_id: int) -> dict[str, Any]:
        private()
        now = _now().astimezone(settings.tz)
        conn = connect(db_path)
        try:
            row = conn.execute(
                "SELECT id, title, due_at, time_known, life_kind FROM item WHERE id = ?",
                (item_id,),
            ).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="Item not found.")
            due_str = None
            if row["due_at"]:
                due_str = datetime.fromisoformat(row["due_at"]).astimezone(settings.tz).date().isoformat()
            if not due_str:
                raise HTTPException(status_code=400, detail="This item has no date yet.")
            d = date.fromisoformat(due_str)
            all_day = not bool(row["time_known"])
            if all_day:
                start = datetime.combine(d, time(0, 0), tzinfo=settings.tz)
                end = None
            else:
                start = datetime.fromisoformat(row["due_at"]).astimezone(settings.tz)
                end = start + timedelta(hours=1)
            fields = calendar_book.check_fields(
                title=life_mod.strip_sensitive(str(row["title"]), 120),
                start=start,
                end=end,
                all_day=all_day,
                notes="Pay in the company's own app or website." if row["life_kind"] == "bill" else "",
            )
            eid = calendar_book.apply_change(conn, "add", fields=fields, now=now, tz=settings.tz)
            return {"ok": True, "event_id": eid}
        finally:
            conn.close()

    @app.post("/api/life/{item_id}/wrong", dependencies=[Depends(guard)])
    def api_life_wrong(item_id: int) -> dict[str, Any]:
        private()
        now = _now()
        conn = connect(db_path)
        try:
            row = conn.execute("SELECT id, title FROM item WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="Item not found.")
            from types import SimpleNamespace
            intent = SimpleNamespace(
                kind="should_skip",
                item_id=str(item_id),
                title_hint=None,
                value=None,
                reply_language="en",
            )
            last_undo = conn.execute("SELECT COALESCE(MAX(id), 0) FROM undo_entry").fetchone()[0]
            res = corrections.apply(
                conn,
                intent,
                now=now,
                own=corrections.own_addresses(settings, conn),
            )
            made = conn.execute("SELECT MAX(id) FROM undo_entry WHERE id > ?", (last_undo,)).fetchone()[0]
            return {
                "ok": bool(res.ok),
                "id": item_id,
                "undo_id": made,
                "message": res.message,
                "correction_id": res.correction_id,
            }
        finally:
            conn.close()

    @app.post("/api/life/settings", dependencies=[Depends(guard)])
    def api_life_settings(payload: NotifyPrefsPayload) -> dict[str, Any]:
        private()
        conn = connect(db_path)
        try:
            p = update_proactive_prefs(
                conn,
                life_enabled=payload.life_enabled,
                mail_enabled=payload.mail_enabled,
                urgent_enabled=payload.urgent_enabled,
                win_notify_enabled=payload.win_notify_enabled,
                win_notify_show_titles=payload.win_notify_show_titles,
            )
            return {
                "ok": True,
                "life_enabled": p.life_enabled,
                "mail_enabled": p.mail_enabled,
                "urgent_enabled": p.urgent_enabled,
                "win_notify_enabled": p.win_notify_enabled,
                "win_notify_show_titles": p.win_notify_show_titles,
            }
        finally:
            conn.close()

    @app.post("/api/life/notify-test", dependencies=[Depends(guard)])
    def api_life_notify_test() -> dict[str, Any]:
        private()
        notifier = WindowsReminderNotifier()
        ok, hint = notifier.send_test()
        if ok:
            return {"ok": True, "message": "Test notification sent."}
        return {"ok": False, "message": hint or BLOCKED_HINT}
