"""Run with: .venv/Scripts/python -m pytest -m live -s -v  (needs the model running at LLM_BASE_URL)."""
import time

import pytest
from pydantic import BaseModel

from secretary.config import Settings
from secretary.llm.client import LLMClient


class Probe(BaseModel):
    course_code: str
    is_deadline: bool


@pytest.mark.live
def test_local_model_returns_schema_valid_json():
    s = Settings()
    logs = []
    client = LLMClient(s.llm_base_url, s.llm_model, s.llm_timeout_s, on_log=logs.append,
                       reasoning_effort=s.llm_reasoning_effort)
    t0 = time.perf_counter()
    out = client.complete_json(
        system="Answer in JSON.",
        user="RS1010 Lab Report 2 is due on Friday 27 November 2026 at 23:59. "
             "Give the course code and whether this is a deadline.",
        schema=Probe, step="live_probe",
    )
    print(f"\nmodel={s.llm_model} seconds={time.perf_counter() - t0:.1f} "
          f"tokens_in={logs[0].tokens_in} tokens_out={logs[0].tokens_out}")
    assert out.course_code == "RS1010"
    assert out.is_deadline is True
from datetime import datetime
from zoneinfo import ZoneInfo

from secretary.pipeline.extract import extract_from_text


@pytest.mark.live
def test_live_extract_from_sample_email():
    s = Settings()
    tz = ZoneInfo("Asia/Hong_Kong")
    now = datetime(2026, 11, 18, 9, 0, tzinfo=tz)
    text = ("Subject: RS1010 Lab report due Fri 27 Nov 2026 23:59\n"
            "Dear students, please submit Lab Report 2 on Blackboard by Friday 27 November 2026, 23:59.\n"
            "Also, our department newsletter is out - read it online!")
    client = LLMClient(s.llm_base_url, s.llm_model, s.llm_timeout_s,
                       reasoning_effort=s.llm_reasoning_effort)
    items, dropped = extract_from_text(client, text=text, source="fixture:email-1", received=now, now=now, tz=tz)
    print(f"\nitems={items}\ndropped={dropped}")
    deadlines = [i for i in items if i.type == "deadline"]
    assert len(deadlines) == 1
    assert deadlines[0].due_at == datetime(2026, 11, 27, 23, 59, tzinfo=tz)
    assert deadlines[0].time_known is True


@pytest.mark.live
@pytest.mark.parametrize("choice", ["", "skip", "keep"])
def test_live_p1_gate_ingest_fixture_pages(tmp_path, choice):
    """An optional careers talk is skipped unless the student chose to keep that topic."""
    from pathlib import Path

    from secretary.collectors.fixture_pages import load_fixture_pages
    from secretary.pipeline.collect import ingest
    from secretary.prefs import update_interests
    from secretary.store.db import connect

    s = Settings(db_path=tmp_path / "live.db", data_label="simulated")
    tz = s.tz
    now = datetime(2026, 11, 18, 9, 0, tzinfo=tz)
    pages = load_fixture_pages(Path(__file__).parent / "fixtures" / "pages")
    client = LLMClient(s.llm_base_url, s.llm_model, s.llm_timeout_s,
                       reasoning_effort=s.llm_reasoning_effort)
    conn = connect(s.db_path)
    if choice:
        update_interests(conn, **{choice: "career talks"})
    t0 = time.perf_counter()
    stats = ingest(conn, client, s, pages, now=now)
    print(f"\nstats={stats} total_seconds={time.perf_counter() - t0:.1f}")
    rows = conn.execute("SELECT i.*, r.external_id FROM item i JOIN raw_item r ON r.id = i.raw_item_id").fetchall()
    for r in rows:
        print(f"  {r['external_id']}: {r['type']} | {r['title']} | due={r['due_at']} "
              f"time_known={r['time_known']} suspicious={r['suspicious']}")

    def local(r):
        return datetime.fromisoformat(r["due_at"]).astimezone(tz)

    def of(ext):
        return [r for r in rows if r["external_id"] == ext and r["due_at"]]

    assert any(r["type"] == "deadline" and local(r) == datetime(2026, 11, 27, 23, 59, tzinfo=tz)
               for r in of("canvas-rs1010-ann-201"))
    assert any(r["type"] in ("deadline", "event") and local(r).date().isoformat() == "2026-12-01"
               for r in of("bb-rs1020-ann-77"))
    talk = any(r["type"] == "event" and local(r) == datetime(2026, 11, 25, 15, 0, tzinfo=tz)
               for r in of("mail-careers-0042"))
    assert talk == (choice == "keep")
    assert not [r for r in rows if r["external_id"] == "mail-promo-0043" and r["type"] == "deadline"]
    assert stats["errors"] == 0
    conn.close()
