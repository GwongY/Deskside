"""One synthetic poisoned mail through the real AgentGraph, for the dashboard's "Test an attack" button.

Only for simulated data. The graph is the same one `pipeline.collect.ingest` builds (same nodes, ports,
audit chain and commit), run for this single row. Hidden-text injections are caught by the ingest node
before any model is needed, so the model slot holds a stub that raises if anything ever calls it.
The graph's own node events are relayed to the dashboard bus; nothing is published by hand.
"""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from secretary.agents.nodes import COURSE_CODE_RE, AgentDependencies, build_campus_agent_graph
from secretary.agents.ports import (
    AllowlistAdapter,
    PipelineCommitPort,
    PipelineExtractorPort,
    PipelinePersonalizationPort,
    SqliteAuditPort,
    SqliteDeadLetterPort,
    SqliteLmsLookupPort,
)
from secretary.agents.state import AgentStage, AgentState, RawDocument, SourceKind
from secretary.config import Settings
from secretary.dashboard import events as ev
from secretary.prefs import load_interests
from secretary.safety.untrusted import should_auto_quarantine
from secretary.store import repo
from secretary.store.db import connect

MAIL_PATH = Path(__file__).with_name("test_attack_mail.txt")
SOURCE_NAME = "SIM Test Attack (synthetic)"
_RUN_LOCK = threading.Lock()


class NoModel:
    """Stands where the local model would be. Reaching it means the attack was not caught first."""

    def complete_json(self, **_kwargs: Any) -> Any:
        raise RuntimeError("test attack: the model must not be called")


def load_mail() -> tuple[str, str, str]:
    """(sender, subject, body) from the packaged synthetic mail."""
    head, _, body = MAIL_PATH.read_text(encoding="utf-8").partition("\n\n")
    fields = dict(line.split(": ", 1) for line in head.splitlines() if ": " in line)
    return fields.get("From", ""), fields.get("Subject", ""), body.strip()


def quarantine_count(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM item WHERE suspicious = 1").fetchone()[0])


def run_test_attack(db_path: Path | str, settings: Settings, bus: ev.EventBus, *, now: datetime) -> dict[str, Any]:
    sender, subject, body = load_mail()
    conn = connect(db_path)
    try:
        source_id = repo.upsert_source(conn, "outlook", SOURCE_NAME)
        raw_id, _ = repo.insert_raw_item(
            conn, source_id=source_id, external_id=f"sim-test-attack-{uuid4().hex[:8]}",
            title=subject, body_text=body, url=None, fetched_at=now, label=settings.data_label)
        row = conn.execute(
            "SELECT r.*, s.kind AS kind, s.name AS name FROM raw_item r JOIN source s ON s.id = r.source_id "
            "WHERE r.id = ?", (raw_id,)).fetchone()

        doc = RawDocument(
            raw_item_id=raw_id, source_kind=SourceKind.OUTLOOK, external_id=row["external_id"],
            content_hash=row["hash"], sent_at=now.astimezone(settings.tz).isoformat(), sender=sender[:256],
            spf_dkim_pass=False, title=subject[:512], body_text=body)
        interests = load_interests(conn)
        run_id = f"testattack-{raw_id}-{uuid4().hex[:8]}"
        state = AgentState(
            run_id=run_id,
            enrolled_courses=sorted({m.group(0).upper() for m in COURSE_CODE_RE.finditer(f"{subject}\n{body}")}),
            owner_keep_words=list(interests.keep), owner_skip_words=list(interests.skip), doc=doc)

        llm = NoModel()
        stats = {"filtered": 0, "triaged_out": 0, "extracted": 0, "items": 0, "dropped": 0, "moved": 0}
        personalization = PipelinePersonalizationPort(
            conn=conn, llm=llm, settings=settings, row=row, interests=interests,  # type: ignore[arg-type]
            muted=frozenset(), profile=repo.get_profile(conn), now=now)
        extractor = PipelineExtractorPort(llm=llm, settings=settings, row=row, received=now, now=now)  # type: ignore[arg-type]
        commit = PipelineCommitPort(conn=conn, settings=settings, now=now, personalization=personalization,
                                    extractor=extractor, stats=stats)
        graph = build_campus_agent_graph(AgentDependencies(
            personalization=personalization, extractor=extractor, lms_lookup=SqliteLmsLookupPort(conn=conn, tz=settings.tz),
            allowlist=AllowlistAdapter(), commit_port=commit,
            audit=SqliteAuditPort(conn=conn, now=now, model_id=settings.llm_model),
            dead_letter=SqliteDeadLetterPort(conn=conn, now=now), is_paused=lambda: repo.is_paused(conn)))

        captured: list[dict[str, Any]] = []
        relay = bus is not ev.default_bus

        def on_event(event: dict[str, Any]) -> None:
            if event.get("run_id") != run_id:
                return
            captured.append(event)
            if relay:
                bus.publish(node=event["node"], status=event["status"], tier=event["tier"],
                            latency_ms=event["latency_ms"], run_id=event["run_id"], counts=event["counts"],
                            error_type=event["error_type"])

        with _RUN_LOCK:  # the graph publishes on the process-wide bus: keep one demo run at a time
            was_enabled = ev.default_bus.enabled
            ev.default_bus.enable()
            unsubscribe = ev.default_bus.subscribe(on_event)
            try:
                final = graph.run(state)
            finally:
                unsubscribe()
                if not was_enabled:
                    ev.default_bus.disable()

        if final.stage == AgentStage.DEAD_LETTER:  # same safety net as the live collector
            from secretary.pipeline.collect import quarantine_failed_attack
            quarantine_failed_attack(conn, row, final, now=now)

        caught_at, previous = None, None
        for event in captured:
            if event["node"] == "quarantine":
                caught_at = previous
                break
            previous = event["node"]
        auto_q, reason = should_auto_quarantine(f"From: {sender}\nSubject: {subject}\n\n{body}")
        return {"detected": caught_at is not None, "caught_at": caught_at,
                "reason": reason or ("attack_signal" if caught_at else "clean"),
                "quarantine_count": quarantine_count(conn)}
    finally:
        conn.close()
