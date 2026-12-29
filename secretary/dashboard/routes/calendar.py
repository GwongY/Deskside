"""The calendar page: see it, add, change and remove events, import a file, connect a private calendar link."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, Field

from secretary.dashboard.home import source_brief
from secretary.dashboard.parts import DashboardParts
from secretary.pipeline import calendar_book, calendar_sync, form_fill, item_care, reminders, study_flow
from secretary.pipeline.calendar_book import CalendarError
from secretary.store import repo
from secretary.store.db import connect


class EventPayload(BaseModel):
    title: str = Field(max_length=200)
    day: date
    start: time | None = None  # none = all day
    end: time | None = None
    last_day: date | None = None
    place: str = Field(default="", max_length=200)
    notes: str = Field(default="", max_length=1000)
    repeat: str = Field(default="", max_length=10)
    only_on: date | None = None  # change just this day of a repeating event
    remind: int | None = Field(default=None, ge=-1, le=reminders.LONGEST)  # minutes before, -1 never, none = as it was


class LinkPayload(BaseModel):
    link: str = Field(max_length=2000)
    name: str = Field(default="", max_length=80)


def _clash(e: calendar_book.Entry) -> dict[str, Any]:
    return {"title": e.title, "start": e.start.isoformat(), "end": e.end.isoformat(), "event_id": e.event_id, "item_id": e.item_id}


def register(app: FastAPI, parts: DashboardParts) -> None:
    _now, db_path, settings, guard, private = parts._now, parts.db_path, parts.settings, parts.guard_mutation, parts._no_my_data_in_sandbox

    def fields_of(p: EventPayload) -> dict[str, Any]:
        start = datetime.combine(p.day, p.start or time(0), settings.tz)
        end = None
        if p.start is None:
            end = datetime.combine(p.last_day, time(0), settings.tz) if p.last_day else None
        elif p.end is not None:
            end = datetime.combine(p.last_day or p.day, p.end, settings.tz)
            if end <= start and p.last_day is None:
                end += timedelta(days=1)  # 22:00 to 01:00
        return calendar_book.check_fields(title=p.title, start=start, end=end, all_day=p.start is None, place=p.place, notes=p.notes,
                                          repeat=p.repeat)

    def change(action: str, event_id: int | None = None, payload: EventPayload | None = None, only_on: date | None = None) -> dict[str, Any]:
        private()
        conn = connect(db_path)
        try:
            eid = calendar_book.apply_change(conn, action, event_id=event_id, fields=fields_of(payload) if payload else None,
                                             only_on=only_on, now=_now(), tz=settings.tz, remind=payload.remind if payload else None)
            return {"ok": True, "id": eid}
        except CalendarError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            conn.close()

    @app.get("/api/calendar/events")
    def api_events(start: date | None = None, days: int = Query(14, ge=1, le=62)) -> dict[str, Any]:
        private()
        now = _now().astimezone(settings.tz)
        lo = datetime.combine(start or now.date(), time(0), settings.tz)
        hi = lo + timedelta(days=days)
        conn = connect(db_path)
        try:
            rows = [{"id": o.event_id, "title": o.title, "start": o.start.isoformat(), "end": o.end.isoformat(), "all_day": o.all_day,
                     "place": o.place, "calendar": o.calendar, "repeats": o.repeats, "kind": "event"}
                    for o in calendar_book.expand(conn, start=lo, end=hi)]
            rows += [{"id": None, "title": label, "start": s.isoformat(), "end": e.isoformat(), "all_day": False, "place": "",
                      "calendar": "Class timetable", "repeats": True, "kind": "class"}
                     for s, e, label in study_flow.class_slots(conn, start=lo, end=hi)]
            due, also = item_care.one_each(conn, repo.items_due_between(conn, lo, hi), tz=settings.tz)
            for r in due:
                at = datetime.fromisoformat(r["due_at"]).astimezone(settings.tz)
                rows.append({"id": None, "item_id": int(r["id"]), "title": r["title"], "start": at.isoformat(), "end": at.isoformat(),
                             "all_day": not r["time_known"], "place": "", "calendar": "", "repeats": False,
                             "kind": r["type"], **source_brief(conn, int(r["id"]), settings), "also_in": also.get(int(r["id"]), []), "note": item_care.extra(conn, int(r["id"]))["note"],
                             "remind": reminders.of_item(conn, int(r["id"]))})
            found = []
            for a, b in calendar_book.clashes(conn, now=now, tz=settings.tz):
                move, times = calendar_book.way_out(conn, a, b, now=now, tz=settings.tz)
                found.append({"a": _clash(a), "b": _clash(b), "move": move.title if times else "", "free": [t.isoformat() for t in times]})
            return {"start": lo.date().isoformat(), "days": days, "events": sorted(rows, key=lambda x: (x["start"][:10], not x["all_day"], x["start"])),
                    "clashes": found[:10], "calendars": calendar_book.sources(conn),
                    "not_for_you": item_care.not_for_you(conn, now=datetime.combine(now.date(), time(0), settings.tz))}
        finally:
            conn.close()

    @app.get("/api/calendar/events/{event_id}")
    def api_event(event_id: int) -> dict[str, Any]:
        private()
        conn = connect(db_path)
        try:
            ev = calendar_book.get(conn, event_id)
        finally:
            conn.close()
        if ev is None:
            raise HTTPException(status_code=404, detail="That event is no longer in the calendar.")
        s, e = (datetime.fromisoformat(ev[k]).astimezone(settings.tz) for k in ("start_at", "end_at"))
        last = (e - timedelta(days=1)).date() if ev["all_day"] else e.date()
        return {"id": event_id, "title": ev["title"], "day": s.date().isoformat(), "start": "" if ev["all_day"] else f"{s:%H:%M}",
                "end": "" if ev["all_day"] else f"{e:%H:%M}", "last_day": last.isoformat() if last > s.date() else "",
                "place": ev["place"], "notes": ev["notes"], "remind": reminders.of_event(ev), "repeats": bool(ev["rrule"]), "imported": ev["source_id"] is not None,
                "repeat": next((k for k, v in calendar_book.REPEATS.items() if v and ev["rrule"].startswith(v)), "")}

    @app.post("/api/calendar/events", dependencies=[Depends(guard)])
    def api_add(payload: EventPayload) -> dict[str, Any]:
        return change("add", payload=payload)

    @app.put("/api/calendar/events/{event_id}", dependencies=[Depends(guard)])
    def api_change(event_id: int, payload: EventPayload) -> dict[str, Any]:
        return change("move", event_id, payload, payload.only_on)

    @app.delete("/api/calendar/events/{event_id}", dependencies=[Depends(guard)])
    def api_remove(event_id: int, only_on: date | None = None) -> dict[str, Any]:
        return change("remove", event_id, only_on=only_on)

    @app.post("/api/calendar/import", dependencies=[Depends(parts.guard_file)])
    async def api_import(request: Request) -> dict[str, Any]:
        private()
        data = await request.body()
        name = form_fill.sanitize_upload_name(form_fill.decode_header_name(request.headers.get("x-filename") or "calendar.ics"))

        def work() -> dict[str, Any]:
            conn = connect(db_path)
            try:
                return calendar_book.import_file(conn, data, file_name=name, tz=settings.tz, now=_now())
            finally:
                conn.close()

        try:
            got = await asyncio.to_thread(work)
        except CalendarError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "message": f"{got['name']}: {got['events']} events are in your calendar.", **got}

    @app.post("/api/calendar/connect", dependencies=[Depends(guard)])
    def api_connect(payload: LinkPayload) -> dict[str, Any]:
        private()
        conn = connect(db_path)
        try:
            got = calendar_sync.connect(conn, settings, payload.link, name=payload.name, now=_now())
            return {"ok": True, "message": f"{got['name']} is connected: {got['events']} events. I check it for changes by myself.", **got}
        except CalendarError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            conn.close()

    @app.post("/api/calendar/sync", dependencies=[Depends(guard)])
    def api_sync(force: bool = False) -> dict[str, Any]:
        """The page asks for this when it opens; a calendar read in the last half hour is not read again."""
        private()
        conn = connect(db_path)
        try:
            return {"ok": True, "read": calendar_sync.sync(conn, settings, now=_now(), force=force)}
        finally:
            conn.close()

    @app.delete("/api/calendar/calendars/{source_id}", dependencies=[Depends(guard)])
    def api_disconnect(source_id: int) -> dict[str, Any]:
        private()
        conn = connect(db_path)
        try:
            return {"ok": calendar_sync.disconnect(conn, settings, source_id, now=_now())}
        finally:
            conn.close()
