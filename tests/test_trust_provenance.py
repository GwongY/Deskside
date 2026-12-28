"""U1 of docs/TRUST_UPGRADES_SPEC.md: where every deadline came from, and sources that disagree. Offline."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from helpers import NOW, TZ
from secretary.dashboard.page import page_html
from secretary.bot import commands, messages
from secretary.chat.intents import (
    IntentTier,
    ResolveConflictIntent,
    ShowAuditIntent,
    detect_resolve_conflict,
    tier_for_intent,
)
from secretary.chat.service import FlatIntentCall, UnifiedChatService, _heuristic_route
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.domain import ItemRow
from secretary.pipeline import deadlines
from secretary.store import repo
from secretary.store.db import connect

LMS_DUE = datetime(2026, 12, 1, 23, 59, tzinfo=TZ)
ORG_DUE = datetime(2026, 12, 5, 0, 0, tzinfo=TZ)
EVIL_QUOTE = "**bold** @everyone [click](http://evil.example) `code` Lab 2 moved to 5 Dec"


def add_item(conn, *, kind, source, title="Lab 2", course="ABCT2326", due, time_known=True, quote="quote",
             subject=None, url=None, ext=None, now=NOW):
    src = repo.upsert_source(conn, kind, source)
    raw_id, _ = repo.insert_raw_item(conn, source_id=src, external_id=ext or f"{source}-{title}-{due:%m%d}",
                                     title=subject or title, body_text=quote, url=url, fetched_at=now,
                                     label="simulated")
    item = ItemRow(type="deadline", title=title, course=course, due_at=due, time_known=time_known,
                   evidence_quote=quote)
    return repo.insert_item(conn, raw_id, item, now=now), raw_id, item


def seed_conflict(conn, *, org_quote="Lab 2 moved to 2026-12-05", via_pipeline=True):
    lms_id, _, _ = add_item(conn, kind="blackboard", source="Blackboard ABCT2326", due=LMS_DUE,
                            quote="Lab 2 due 2026-12-01 23:59", url="https://learn.polyu.edu.hk/lab2")
    org_id, raw, item = add_item(conn, kind="outlook", source="outlook:Computing Society <club@external.org>",
                                 due=ORG_DUE, time_known=False, quote=org_quote, subject="Lab 2 moved")
    if via_pipeline:
        deadlines.record_move_if_any(conn, raw_item_id=raw, new_item_id=org_id, item=item, now=NOW)
        conn.commit()
    return lms_id, org_id


# ---- provenance ------------------------------------------------------------------------------------

def test_provenance_for_lms_item(conn):
    lms_id, _ = seed_conflict(conn)
    p = repo.item_provenance(conn, lms_id)
    assert p["source_label"] == "Blackboard" and p["source_group"] == "lms"
    assert p["authority"] == deadlines.AUTHORITY_LMS and p["authority_name"] == "LMS"
    assert p["url"] == "https://learn.polyu.edu.hk/lab2"
    assert p["evidence_quote"] == "Lab 2 due 2026-12-01 23:59"
    assert p["received_at"] and p["revisions"] == []


def test_provenance_for_email_item_names_sender_and_subject(conn):
    _, org_id = seed_conflict(conn)
    p = repo.item_provenance(conn, org_id)
    assert p["source_label"] == "Email from Computing Society <club@external.org>"
    assert p["source_group"] == "email" and p["subject"] == "Lab 2 moved"
    assert p["authority_name"] == "Student organisation"
    assert p["url"] is None  # only LMS pages carry a link


def test_provenance_hides_non_http_urls_and_missing_item(conn):
    item_id, _, _ = add_item(conn, kind="canvas", source="Canvas X", due=LMS_DUE, url="javascript:alert(1)")
    assert repo.item_provenance(conn, item_id)["url"] is None
    assert repo.item_provenance(conn, 9999) is None


def test_provenance_lists_revisions(conn):
    old_id, _, _ = add_item(conn, kind="outlook", source="outlook:Course Coordinator <chan@polyu.edu.hk>", title="Essay",
                            course="RS1010", due=datetime(2026, 12, 1, tzinfo=TZ), time_known=False,
                            subject="Essay", ext="a")
    new_id, raw, item = add_item(conn, kind="outlook", source="outlook:Course Coordinator <chan@polyu.edu.hk>", title="Essay",
                                 course="RS1010", due=datetime(2026, 12, 8, tzinfo=TZ), time_known=False,
                                 subject="Essay moved", ext="b", quote="Essay now due 8 Dec")
    assert deadlines.record_move_if_any(conn, raw_item_id=raw, new_item_id=new_id, item=item, now=NOW)
    conn.commit()
    revs = repo.item_provenance(conn, new_id)["revisions"]
    assert len(revs) == 1 and revs[0]["prev_due_date"] == "2026-12-01" and revs[0]["new_due_date"] == "2026-12-08"
    assert revs[0]["authority_name"] == "Course coordinator"
    assert deadlines.find_conflicts(conn, new_id) == []  # a merged move is not a disagreement


# ---- conflicts -------------------------------------------------------------------------------------

def test_lower_authority_email_conflicts_and_lms_date_is_kept(conn):
    lms_id, org_id = seed_conflict(conn)
    assert conn.execute("SELECT COUNT(*) FROM audit WHERE event='authority_conflict_with_lms'").fetchone()[0] == 1
    for me, other in ((lms_id, org_id), (org_id, lms_id)):
        [c] = deadlines.find_conflicts(conn, me)
        assert c.other_item_id == other and c.using_item_id == lms_id
        assert c.via_audit is True
        assert c.sentence == ("Using Blackboard's date (1 Dec 23:59) because the course page outranks "
                              "a student-society email.")
    # never resolved silently, never deleted
    assert {r["status"] for r in conn.execute("SELECT status FROM item")} == {"active"}


def test_conflict_found_without_audit_row(conn):
    lms_id, org_id = seed_conflict(conn, via_pipeline=False)
    [c] = deadlines.find_conflicts(conn, lms_id)
    assert c.other_item_id == org_id and c.via_audit is False and c.using_item_id == lms_id


def test_no_conflict_for_same_date_other_task_siblings_or_inactive(conn):
    lms_id, org_id = seed_conflict(conn, via_pipeline=False)
    add_item(conn, kind="outlook", source="outlook:Prof <p@polyu.edu.hk>", title="Lab 3", due=ORG_DUE,
             subject="Lab 3")  # another task
    add_item(conn, kind="outlook", source="outlook:Same <s@polyu.edu.hk>", title="Lab 2", due=LMS_DUE,
             subject="Lab 2 again")  # same task, same date
    assert [c.other_item_id for c in deadlines.find_conflicts(conn, lms_id)] == [org_id]
    conn.execute("UPDATE item SET status='done' WHERE id=?", (org_id,))
    assert deadlines.find_conflicts(conn, lms_id) == []
    assert deadlines.find_conflicts(conn, org_id) == []  # a finished item reports nothing


def test_same_standing_means_no_pick(conn):
    a, _, _ = add_item(conn, kind="outlook", source="outlook:Dept Office <office@polyu.edu.hk>", due=LMS_DUE,
                       subject="A", ext="a")
    b, _, _ = add_item(conn, kind="outlook", source="outlook:Dept Registry <registry@polyu.edu.hk>", due=ORG_DUE,
                       subject="B", ext="b")
    [c] = deadlines.find_conflicts(conn, a)
    assert c.other_item_id == b and c.using_item_id is None
    assert "have not picked one" in c.sentence


# ---- resolving -------------------------------------------------------------------------------------

def test_resolve_keeps_chosen_marks_other_done_and_audits_both_ids(conn):
    lms_id, org_id = seed_conflict(conn)
    kept, dropped = deadlines.resolve_conflict(conn, lms_id, org_id, now=NOW)
    assert (kept, dropped) == (org_id, [lms_id])
    status = {r["id"]: r["status"] for r in conn.execute("SELECT id, status FROM item")}
    assert status == {org_id: "active", lms_id: "done"}  # nothing deleted
    row = conn.execute("SELECT detail FROM audit WHERE event='conflict_resolved'").fetchone()
    detail = json.loads(row["detail"])
    assert detail == {"item_id": lms_id, "kept_item_id": org_id, "reason": "superseded_by_owner"}
    assert deadlines.find_conflicts(conn, org_id) == []


def test_resolve_refuses_an_id_that_does_not_conflict(conn):
    lms_id, org_id = seed_conflict(conn)
    other, _, _ = add_item(conn, kind="canvas", source="Canvas Other", title="Quiz 9", course="XYZ1000",
                           due=LMS_DUE, ext="q")
    with pytest.raises(deadlines.ConflictResolutionError):
        deadlines.resolve_conflict(conn, lms_id, other, now=NOW)
    with pytest.raises(deadlines.ConflictResolutionError):
        deadlines.resolve_conflict(conn, other, other, now=NOW)  # nothing disagrees with it
    assert {r["status"] for r in conn.execute("SELECT status FROM item")} == {"active"}
    assert conn.execute("SELECT COUNT(*) FROM audit WHERE event='conflict_resolved'").fetchone()[0] == 0


# ---- Discord text ----------------------------------------------------------------------------------

def test_audit_card_leads_with_provenance_then_conflicts_then_chain(conn):
    lms_id, org_id = seed_conflict(conn, org_quote=EVIL_QUOTE)
    repo.append_audit_chain(conn, run_id="r", node_name="verifier_critic", tier="T0", status="ok", now=NOW)
    out = commands.cmd_audit(conn, org_id, tz=TZ)
    assert out.startswith("I'm not sure about this one: ")  # B3: an uncertain item says so first
    assert out.split("Please check the source:\n", 1)[1].startswith("**Where this date came from**")
    assert out.index("Where this date came from") < out.index("Sources disagree") < out.index("Hash Chain")
    assert "Using Blackboard's date" in out
    assert "**bold**" not in out and "@everyone" not in out  # escaped
    assert "[click](" not in out and "\\[click\\](" in out and "\\`code\\`" in out
    assert "\\*\\*bold\\*\\*" in out and "@​everyone" in out
    assert "Hash Chain: ✅ Valid" in out


def test_digest_has_one_line_only_for_real_conflicts(conn):
    now = datetime(2026, 11, 25, 9, 0, tzinfo=TZ)
    plain, _, _ = add_item(conn, kind="blackboard", source="Blackboard ABCT2326", due=now + timedelta(days=3),
                           title="Lab 9", ext="p")
    quiet = messages.build_digest(conn, now=now, tz=TZ, paused=False)
    assert "say 'why'" not in quiet
    lms_id, org_id = seed_conflict(conn)
    text = messages.build_digest(conn, now=now, tz=TZ, paused=False)
    lines = [ln for ln in text.splitlines() if "say 'why' to see both" in ln]
    assert len(lines) == 1  # the pair is listed once
    assert lines[0] == "⚠ ABCT2326 Lab 2: Blackboard says 1 Dec 23:59, an email says 5 Dec — say 'why' to see both."
    assert plain  # the quiet item produced no line


def test_digest_line_is_escaped(conn):
    now = datetime(2026, 11, 25, 9, 0, tzinfo=TZ)
    add_item(conn, kind="blackboard", source="Blackboard X", title="Lab @everyone *2*", course=None, due=LMS_DUE,
             ext="a")
    add_item(conn, kind="outlook", source="outlook:Club <c@external.org>", title="Lab @everyone *2*", course=None,
             due=ORG_DUE, time_known=False, ext="b", subject="x")
    text = messages.build_digest(conn, now=now, tz=TZ, paused=False)
    assert "@everyone" not in text


# ---- chat ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "why is the ABCT2326 lab due Friday?",
    "where did you get that date?",
    "where did you find the deadline for Lab 2",
    "what is the source of the lab 2 deadline",
    "邊度話星期五交?",
    "點解ABCT2326 Lab 2係星期五交",
    "why?",
])
def test_provenance_questions_route_to_show_audit(text):
    from fake_router import SimRouterLLM
    from secretary.chat import ai_router
    assert isinstance(ai_router.route(SimRouterLLM(), text).parsed, ShowAuditIntent), text


def test_other_questions_do_not_route_to_audit():
    from fake_router import SimRouterLLM
    from secretary.chat import ai_router
    assert not isinstance(ai_router.route(SimRouterLLM(), "what is due this week?").parsed, ShowAuditIntent)
    assert not isinstance(ai_router.route(SimRouterLLM(), "why is my digest empty").parsed, ShowAuditIntent)


@pytest.mark.parametrize("text, source", [
    ("use the email date", "email"),
    ("Use the Blackboard date for ABCT2326 Lab 2", "lms"),
    ("keep the course page date", "lms"),
    ("用電郵個日期", "email"),
    ("用 Blackboard 個日期", "lms"),
])
def test_resolve_phrases_are_detected(text, source):
    got = detect_resolve_conflict(text)
    assert isinstance(got, ResolveConflictIntent) and got.keep_source == source and got.keep_item_id is None
    assert tier_for_intent(got) == IntentTier.T1_STATE


def test_resolve_by_id_and_non_choices():
    got = detect_resolve_conflict("use the date from #14")
    assert got.keep_item_id == "14" and got.item_id == "14"
    for text in ("which date should I use?", "use the email date?", "why is the email date different",
                 "use the email and Blackboard date", "I like the date", "用邊個日期好?"):
        assert detect_resolve_conflict(text) is None, text


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, db_path=tmp_path / "t.db", data_label="simulated")


@pytest.fixture
def seeded(settings):
    conn = connect(settings.db_path)
    ids = seed_conflict(conn, org_quote=EVIL_QUOTE)
    conn.close()
    return ids


def run(coro):
    return asyncio.run(coro)


def statuses(settings):
    conn = connect(settings.db_path)
    try:
        return {r["id"]: r["status"] for r in conn.execute("SELECT id, status FROM item")}
    finally:
        conn.close()


def test_chat_why_leads_with_provenance_for_an_ambiguous_title(settings, seeded):
    from fake_router import SimRouterLLM
    svc = UnifiedChatService(settings.db_path, settings, llm=SimRouterLLM())
    env = run(svc.parse_intent("why is the ABCT2326 Lab 2 due Friday?"))
    assert isinstance(env.parsed, ShowAuditIntent)
    out = run(svc.execute_safe_intent(env.parsed)).summary_text
    assert out.startswith("I'm not sure about this one: Another source gives a different date.")
    assert "Please check the source:\n**Where this date came from**" in out
    assert "Source: Blackboard" in out and "Sources disagree" in out  # leads with the trusted one
    assert "@everyone" not in out


def test_chat_use_the_email_date_keeps_only_that_item(settings, seeded):
    lms_id, org_id = seeded
    svc = UnifiedChatService(settings.db_path, settings, llm=None)
    env = run(svc.parse_intent("use the email date for ABCT2326 Lab 2"))
    assert isinstance(env.parsed, ResolveConflictIntent) and env.parsed.keep_source == "email"
    out = run(svc.execute_safe_intent(env.parsed)).summary_text
    assert out.startswith(f"Kept #{org_id}")
    assert statuses(settings) == {lms_id: "done", org_id: "active"}


def test_chat_resolve_without_a_hint_uses_the_only_conflict(settings, seeded):
    lms_id, org_id = seeded
    svc = UnifiedChatService(settings.db_path, settings, llm=None)
    out = run(svc.execute_safe_intent(detect_resolve_conflict("用電郵個日期"))).summary_text
    assert out.startswith(f"Kept #{org_id}")
    assert statuses(settings)[lms_id] == "done"


def test_chat_resolve_refuses_an_id_outside_the_conflict(settings, seeded):
    lms_id, org_id = seeded
    conn = connect(settings.db_path)
    stranger, _, _ = add_item(conn, kind="canvas", source="Canvas Other", title="Quiz 9", course="XYZ1000",
                              due=LMS_DUE, ext="q")
    conn.close()
    svc = UnifiedChatService(settings.db_path, settings, llm=None)
    out = run(svc.execute_safe_intent(ResolveConflictIntent(item_id=str(lms_id), keep_item_id=str(stranger)))).summary_text
    assert "not one of the items" in out
    assert set(statuses(settings).values()) == {"active"}
    out = run(svc.execute_safe_intent(ResolveConflictIntent(item_id="9999", keep_item_id="9999"))).summary_text
    assert out.startswith("Which deadline")
    assert set(statuses(settings).values()) == {"active"}


def test_model_cannot_resolve_a_conflict_the_owner_did_not_ask_for(settings, seeded):
    class StubLLM:
        def complete_json(self, **kwargs):
            return FlatIntentCall(intent="resolve_conflict", keep_source="email", title_hint="lab")

    svc = UnifiedChatService(settings.db_path, settings, llm=StubLLM())
    env = run(svc.parse_intent("what is due on Friday?"))
    assert not isinstance(env.parsed, ResolveConflictIntent)
    assert set(statuses(settings).values()) == {"active"}


def test_ambiguous_choice_keeps_nothing(settings):
    conn = connect(settings.db_path)
    lms_id, _, _ = add_item(conn, kind="blackboard", source="Blackboard ABCT2326", due=LMS_DUE, ext="l")
    for n in (1, 2):
        add_item(conn, kind="outlook", source=f"outlook:Club{n} <c{n}@external.org>", due=ORG_DUE + timedelta(days=n),
                 time_known=False, subject=f"s{n}", ext=f"e{n}")
    conn.close()
    svc = UnifiedChatService(settings.db_path, settings, llm=None)
    out = run(svc.execute_safe_intent(ResolveConflictIntent(keep_source="email", title_hint="ABCT2326 Lab 2"))).summary_text
    assert "could not tell which date" in out
    assert set(statuses(settings).values()) == {"active"}


# ---- dashboard -------------------------------------------------------------------------------------

def _client(settings):
    app = create_dashboard_app(settings.db_path, settings=settings, doctor_fn=lambda _s: {}, gpu_fn=lambda: None,
                               telemetry_interval=0.05, now_fn=lambda: datetime.now(ZoneInfo("Asia/Hong_Kong")))
    return TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))


def test_provenance_endpoint_and_resolve_button(settings, seeded):
    lms_id, org_id = seeded
    c = _client(settings)
    body = c.get(f"/api/items/{org_id}/provenance").json()
    assert body["provenance"]["source_group"] == "email" and body["provenance"]["evidence_quote"] == EVIL_QUOTE
    [conf] = body["conflicts"]
    assert conf["other_item_id"] == lms_id and conf["using_item_id"] == lms_id and conf["sentence"].startswith("Using")
    assert c.get("/api/items/9999/provenance").status_code == 404
    bad = c.post(f"/api/student/items/{lms_id}/resolve-conflict", json={"keep_item_id": 9999}).json()
    assert bad["ok"] is False and set(statuses(settings).values()) == {"active"}
    good = c.post(f"/api/student/items/{org_id}/resolve-conflict", json={"keep_item_id": lms_id}).json()
    assert good["ok"] is True and statuses(settings) == {lms_id: "active", org_id: "done"}
    assert c.post(f"/api/student/items/{org_id}/resolve-conflict", json={"keep_item_id": lms_id, "x": 1}).status_code == 422


def test_home_rows_carry_the_source_line_and_conflict_count(settings):
    now = datetime.now(ZoneInfo("Asia/Hong_Kong")).replace(microsecond=0)
    conn = connect(settings.db_path)
    due = now + timedelta(days=2)
    add_item(conn, kind="blackboard", source="Blackboard ABCT2326", due=due, quote="q", ext="l", now=now)
    add_item(conn, kind="outlook", source="outlook:Club <c@external.org>", due=due + timedelta(days=3),
             time_known=False, subject="moved", ext="e", now=now)
    conn.close()
    home = _client(settings).get("/api/home").json()
    by_label = {w["source_label"]: w for w in home["week"]}
    assert by_label["Blackboard"]["conflict_count"] == 1
    assert home["next_deadline"]["source_label"] == "Blackboard" and home["next_deadline"]["conflict_count"] == 1
    cal = _client(settings).get("/api/calendar").json()["upcoming"]
    assert any(u.get("source_label") == "Blackboard" and u["conflict_count"] == 1 for u in cal)


def test_page_wires_the_source_line_with_textcontent_only():
    from secretary.dashboard.app import STATIC_DIR

    html = page_html()
    for needle in ("/api/items/", "/provenance", "resolve-conflict", "' disagree'", "Use this date", "from: "):
        assert needle in html, needle
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML"):
        assert banned not in html


def test_dr_and_prof_without_full_stop_rank_as_coordinator():
    from secretary.pipeline.deadlines import AUTHORITY_COORDINATOR, AUTHORITY_STUDENT_ORG, classify_source_authority
    assert classify_source_authority("outlook", "outlook:Dr Chan <x@polyu.edu.hk>") == AUTHORITY_COORDINATOR
    assert classify_source_authority("outlook", "outlook:Prof Lee <y@polyu.edu.hk>") == AUTHORITY_COORDINATOR
    assert classify_source_authority("outlook", "outlook:Drama Club <d@gmail.com>") == AUTHORITY_STUDENT_ORG
