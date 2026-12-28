"""B3 of docs/LOYAL_UPGRADES_SPEC.md: 'Prepare this' bundles."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from secretary.chat.service import _heuristic_route
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.domain import ItemRow, Opportunity
from secretary.pipeline import prepare
from secretary.store import repo
from secretary.store.db import connect

NOW = datetime(2026, 12, 19, 2, 0, tzinfo=timezone.utc)
BODY = ("Dear students, the PolyU Health Hackathon is open to all full-time students. Teams of up to 4 may join. "
        "Please submit the registration form and a short proposal by 10 January. Applicants must attach proof of "
        "student status and a CV. Contact the organiser with questions.")


def _settings(tmp_path):
    return Settings(_env_file=None, db_path=tmp_path / "s.db", finance_db_path=tmp_path / "f.db",
                    data_label="simulated")


def _seed(conn, *, body=BODY, meta=None, type_="opportunity", time_known=True, due_days=22):
    sid = repo.upsert_source(conn, "outlook", "outlook:Hackathon Team <hack@example.edu>")
    rid, _ = repo.insert_raw_item(conn, source_id=sid, external_id=f"m{type_}{due_days}", title="Health Hackathon",
                                  body_text=body, url=None, fetched_at=NOW, label="simulated",
                                  meta_json=json.dumps(meta) if meta else None)
    iid = repo.insert_item(conn, rid, ItemRow(type=type_, title="Health Hackathon registration",
                                              evidence_quote="by 10 January", due_at=NOW + timedelta(days=due_days),
                                              time_known=time_known), now=NOW)
    return iid


def test_opportunity_bundle_has_each_step_and_quotes(tmp_path):
    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    iid = _seed(conn, meta={"attachments": [{"name": "form.pdf", "inner": []}, {"name": "logo.png", "inner": []}]})
    oid = repo.insert_opportunity(conn, Opportunity(name="Health Hackathon", item_id=iid,
                                                    deadline=NOW + timedelta(days=22)))
    b = prepare.prepare(conn, settings, now=NOW, opp_id=oid)
    keys = [s["key"] for s in b["steps"]]
    assert keys == ["calendar", "form", "email", "checklist"]
    steps = {s["key"]: s for s in b["steps"]}
    assert steps["calendar"]["command"] == f"add #{iid} to calendar"
    assert "form.pdf" in steps["form"]["detail"] and "logo.png" not in steps["form"]["detail"]
    assert steps["form"]["status"] == "needs_you" and steps["form"]["command"] is None
    titles = steps["checklist"]["detail"]
    for t in ("Proof of student status", "CV", "Team details", "Proposal", "Registration form"):
        assert t in titles
    assert all(q in BODY for q in steps["checklist"]["quotes"])  # every line quotes the source verbatim
    assert "never submit" in b["stays_with_you"]


def test_commands_open_the_existing_flows():
    from fake_router import FakeRouterLLM
    from secretary.chat import ai_router
    from secretary.chat.ai_router import ActionPick, GroupPick
    assert ai_router.route(FakeRouterLLM([GroupPick(group_number=1), ActionPick(action_number=9, words=["#7"])]),
                           "add #7 to calendar").parsed.intent == "export_calendar"
    assert ai_router.route(FakeRouterLLM([GroupPick(group_number=1), ActionPick(action_number=4)]),
                           "plan my study for the next 14 days").parsed.intent == "plan_study"
    assert ai_router.route(FakeRouterLLM([GroupPick(group_number=2), ActionPick(action_number=11, words=["#7"])]),
                           "draft an email about #7 asking for the exact due time").parsed.intent == "stage_draft"


def test_deadline_bundle_plans_study_and_asks_for_time_only_when_missing(tmp_path):
    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    iid = _seed(conn, body="Lab report 4 is due on Friday.", type_="deadline", time_known=False, due_days=10)
    b = prepare.prepare(conn, settings, now=NOW, item_id=iid)
    steps = {s["key"]: s for s in b["steps"]}
    assert steps["study"]["command"] == "plan my study for the next 14 days"
    assert steps["email"]["command"] == f"draft an email about #{iid} asking for the exact due time"
    assert "checklist" not in steps and "form" not in steps
    iid2 = _seed(conn, body="Quiz on Monday.", type_="deadline", time_known=True, due_days=3)
    b2 = prepare.prepare(conn, settings, now=NOW, item_id=iid2)
    assert "email" not in {s["key"] for s in b2["steps"]}
    assert {s["key"]: s for s in b2["steps"]}["study"]["command"].endswith("7 days")


def test_past_or_missing_dates_are_not_possible_and_unknown_ids_are_none(tmp_path):
    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    iid = _seed(conn, type_="deadline", due_days=-1)
    b = prepare.prepare(conn, settings, now=NOW, item_id=iid)
    assert b["steps"][0]["status"] == "not_possible" and "study" not in {s["key"] for s in b["steps"]}
    assert prepare.prepare(conn, settings, now=NOW, item_id=999) is None
    assert prepare.prepare(conn, settings, now=NOW, opp_id=999) is None


def test_retention_blanked_body_falls_back_to_the_evidence_quote(tmp_path):
    from secretary.compliance import RETENTION_PLACEHOLDER

    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    iid = _seed(conn, body=RETENTION_PLACEHOLDER, type_="deadline")
    b = prepare.prepare(conn, settings, now=NOW, item_id=iid)
    assert all(RETENTION_PLACEHOLDER not in q for s in b["steps"] for q in s["quotes"])


def test_prepare_api(tmp_path):
    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    iid = _seed(conn, type_="deadline")
    conn.close()
    client = TestClient(create_dashboard_app(settings.db_path, settings=settings, now_fn=lambda: NOW))
    r = client.get(f"/api/prepare?item_id={iid}")
    assert r.status_code == 200 and r.json()["item_id"] == iid
    assert client.get("/api/prepare").status_code == 400
    assert client.get("/api/prepare?item_id=1&opp_id=1").status_code == 400
    assert client.get("/api/prepare?item_id=999").status_code == 404
