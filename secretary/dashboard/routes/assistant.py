"""The chat's own record, the assistant's character, what it learned, scheduled tasks and the approval history."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query

from secretary import about_ai, memory_learn, scheduled
from secretary.chat import threads
from secretary.dashboard.parts import DashboardParts
from secretary.safety import approval_history
from secretary.store.db import connect


def register(app: FastAPI, parts: DashboardParts) -> None:
    mine = parts._no_my_data_in_sandbox
    now, chat_service, db_path = parts._now, parts.chat_service, parts.db_path
    changes = [Depends(parts.guard_mutation)]

    def with_db(do: Callable[[Any], Any]) -> Any:
        mine()
        conn = connect(db_path)
        try:
            return do(conn)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            conn.close()

    # ---- the chat ----

    @app.get("/api/chat/history")
    def api_chat_history() -> dict[str, Any]:
        return {"turns": [] if parts.sandbox_public else with_db(threads.history), "kept_days": threads.KEEP_DAYS}

    @app.post("/api/chat/clear", dependencies=changes)
    def api_chat_clear() -> dict[str, Any]:
        n = with_db(threads.clear)
        chat_service.forget_chat()
        return {"ok": True, "cleared": n}

    @app.post("/api/chat/news", dependencies=changes)
    def api_chat_news(body: dict[str, Any]) -> dict[str, Any]:
        """What came in by itself since the page last asked: answers of scheduled tasks, and how much was learned."""
        if parts.sandbox_public:
            return {"turns": [], "learned": 0}
        after = _number(body, "after")
        return with_db(lambda c: {"turns": [t for t in threads.history(c, after=after) if t["via"] == "scheduled"],
                                  "learned": memory_learn.take_new(c)})

    # ---- who the assistant is ----

    @app.get("/api/about-ai")
    def api_about_ai() -> dict[str, Any]:
        return with_db(lambda c: {"parts": about_ai.read(c), "about": about_ai.FILES, "longest": about_ai.LONGEST})

    @app.post("/api/about-ai", dependencies=changes)
    def api_about_ai_save(body: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "text": with_db(lambda c: about_ai.write(c, str(body.get("part") or ""), str(body.get("text") or ""), now=now()))}

    # ---- what it learned ----

    @app.get("/api/memory-facts")
    def api_facts() -> dict[str, Any]:
        return with_db(lambda c: {"facts": memory_learn.facts(c), "sources": memory_learn.sources(c)})

    @app.post("/api/memory-facts", dependencies=changes)
    def api_facts_change(body: dict[str, Any]) -> dict[str, Any]:
        do, text = str(body.get("do") or ""), str(body.get("text") or "")

        def change(c: Any) -> bool:
            if do == "add":
                memory_learn.add(c, text, now=now())
            elif do == "edit":
                return memory_learn.edit(c, _number(body, "id"), text, now=now())
            elif do == "forget":
                return memory_learn.forget(c, _number(body, "id"), now=now())
            elif do == "forget all":
                memory_learn.forget_all(c, now=now())
            elif do == "source":
                memory_learn.set_source(c, str(body.get("source") or ""), body.get("on") is True, now=now())
            else:
                raise ValueError("Unknown change.")
            return True
        return {"ok": with_db(change)}

    # ---- scheduled tasks ----

    @app.get("/api/scheduled")
    def api_scheduled() -> dict[str, Any]:
        return with_db(lambda c: {"tasks": [t.as_dict() for t in scheduled.tasks(c)]})

    @app.post("/api/scheduled", dependencies=changes)
    def api_scheduled_change(body: dict[str, Any]) -> dict[str, Any]:
        do = str(body.get("do") or "")

        def change(c: Any) -> bool:
            if do == "save":
                scheduled.save(c, text=str(body.get("text") or ""), kind=str(body.get("kind") or ""), at=str(body.get("at") or ""),
                               days=body.get("days") or [], now=now(), task_id=_number(body, "id") if body.get("id") else None)
                return True
            if do in ("pause", "resume"):
                return scheduled.pause(c, _number(body, "id"), do == "pause", now=now())
            if do == "delete":
                return scheduled.delete(c, _number(body, "id"), now=now())
            raise ValueError("Unknown change.")
        return {"ok": with_db(change)}

    # ---- approval history ----

    @app.get("/api/approval-history")
    def api_approval_history(before: int | None = Query(None, ge=1)) -> dict[str, Any]:
        rows = with_db(lambda c: approval_history.rows(c, limit=50, before=before))
        return {"rows": rows, "more": len(rows) == 50}


def _number(body: dict[str, Any], key: str) -> int:
    value = body.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise HTTPException(status_code=400, detail=f"{key} must be a number")
    return value
