"""Read-only dashboard API routes for lecture recordings and verified exam tips (Part 5).

Shows each tip with its exact quote and timestamp, and marks `date` tips with
`offer_deadline: true` and `auto_saved: false` (never auto-saved as a deadline).
Never returns any recording password or secret query URL.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException

from secretary.dashboard.parts import DashboardParts
from secretary.lectures.store import get_recording, list_recordings
from secretary.lectures.transcript import lectures_dir
from secretary.store.db import connect


def _load_tips_sidecar(settings: Any, tips_file: str | None) -> tuple[str, list[dict[str, Any]]]:
    if not tips_file:
        return "pending", []
    root = lectures_dir(settings).resolve()
    path = (root / Path(tips_file).name).resolve()
    if path.parent != root or not path.is_file():
        return "pending", []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "pending", []
    if not isinstance(data, dict):
        return "pending", []
    status = str(data.get("status") or "pending")
    raw_tips = data.get("tips") if isinstance(data.get("tips"), list) else []
    tips: list[dict[str, Any]] = []
    for t in raw_tips:
        if not isinstance(t, dict):
            continue
        kind = str(t.get("kind") or "emphasis")
        is_date = kind == "date"
        tips.append({
            "kind": kind,
            "quote": str(t.get("quote") or ""),
            "summary": str(t.get("summary") or ""),
            "start": t.get("start"),
            "stamp": str(t.get("stamp") or ""),
            "speaker": t.get("speaker"),
            "offer_deadline": is_date,
            "auto_saved": False,
        })
    return status, tips


def register(app: FastAPI, parts: DashboardParts) -> None:
    _no_my_data_in_sandbox = parts._no_my_data_in_sandbox
    db_path = parts.db_path
    settings = parts.settings

    @app.get("/api/lectures")
    def api_lectures(course: str | None = None) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            rows = list_recordings(conn, course=course)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            conn.close()
        return {
            "recordings": [
                {
                    "id": r.id,
                    "course": r.course,
                    "title": r.title,
                    "recorded_at": r.recorded_at,
                    "host": r.host,
                    "source_kind": r.source_kind,
                    "status": r.status,
                    "has_transcript": bool(r.file_name),
                    "tip_count": r.tip_count,
                    "coverage_note": r.coverage_note,
                    "notified_at": r.notified_at,
                    "error": r.error,
                    "updated_at": r.updated_at,
                }
                for r in rows
            ]
        }

    @app.get("/api/lectures/{recording_id}/tips")
    def api_lecture_tips(recording_id: int) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            rec = get_recording(conn, recording_id)
        finally:
            conn.close()
        if rec is None:
            raise HTTPException(status_code=404, detail="Recording not found.")
        tips_status, tips = _load_tips_sidecar(settings, rec.tips_file)
        return {
            "recording": {
                "id": rec.id,
                "course": rec.course,
                "title": rec.title,
                "recorded_at": rec.recorded_at,
                "host": rec.host,
                "status": rec.status,
                "has_transcript": bool(rec.file_name),
                "tip_count": rec.tip_count,
                "coverage_note": rec.coverage_note,
                "tips_status": tips_status,
            },
            "tips": tips,
        }
