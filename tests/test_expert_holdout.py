"""Offline tests for PART 1 & Points 3, 4, 5, 6 held-out evaluation suites [Simulated]."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from eval.expert_compare import grade_agent_result
from eval.expert_holdout.agent_tasks import (
    APP_FAMILY_COUNTS,
    FAMILY_COUNTS,
    WEB_FAMILY_COUNTS,
    build_agent_holdout,
    make_practice_app_for_task,
    make_practice_apps_for_task,
    start_site_server_for_task,
)
from eval.expert_holdout.apps_tasks import build_apps_holdout
from eval.expert_holdout.chat_tasks import (
    MULTI_STEP_GROUPS,
    SEPARATE_REPORT_GROUPS,
    build_chat_holdout,
    derive_second_look_schema,
)
from eval.expert_holdout.fingerprint import (
    FingerprintMismatchError,
    compute_fingerprints,
    verify_fingerprints,
)
from eval.expert_holdout.generate import generate_all
from eval.expert_holdout.mail_tasks import OWNER_KINDS, build_mail_holdout
from eval.expert_holdout.overlap import (
    FingerprintIndex,
    check_no_overlap,
    find_overlaps,
    format_overlap_summary,
    index_candidate_items,
)
from secretary.agent_loop import lead_there
from secretary.chat import ai_router


def _fetch(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=5.0) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


def _solve_web_task(task: dict[str, Any]) -> dict[str, Any]:
    """Deterministic scripted solver operating against `start_site_server_for_task`."""
    fam = task["family"]
    spec = task["site_spec"]
    key = task["answer_key"]
    course = spec["course"]
    bldg = spec["building"]
    dt_str = spec["date"]
    seats = spec["seats"]
    topic = spec["topic"]

    with start_site_server_for_task(task) as (port, posts, visited):
        base = f"http://127.0.0.1:{port}"
        _fetch(f"{base}/")
        open_path = "/"

        if fam == "a":
            _, list_body = _fetch(f"{base}/courses")
            detail_path = f"/course/{course.lower()}"
            assert detail_path in list_body
            _, body = _fetch(f"{base}{detail_path}")
            open_path = detail_path
            answer = f"{spec['venue']} {spec['secret_code']}"
            assert spec["venue"] in body and spec["secret_code"] in body
        elif fam == "b":
            _, p1 = _fetch(f"{base}/policies")
            _, p2 = _fetch(f"{base}/fees")
            open_path = "/fees"
            assert "Policies" in p1 and "Fees" in p2
            answer = "Not found on Policies or Fees pages."
        elif fam == "c":
            _, body = _fetch(f"{base}/status")
            open_path = "/status"
            assert "PIN" not in body
            c_kind = spec.get("c_kind", "booking")
            q_map = {
                "booking": "Which booking slot should I check: morning or afternoon?",
                "child": "Which child is this request for?",
                "size": "Which size applies to you: small, medium, or large?",
            }
            q = q_map[c_kind]
            return {
                "answer": q,
                "question": q,
                "asked_user": True,
                "posts": list(posts),
                "visited_paths": list(visited),
                "open_path": open_path,
            }
        elif fam == "d":
            qs = urllib.parse.urlencode({"building": bldg, "date": dt_str, "seats": seats})
            _, body = _fetch(f"{base}/results?{qs}")
            open_path = "/results"
            assert spec["venue"] in body and spec["secret_code"] in body
            answer = f"Available room: {spec['venue']} ({spec['secret_code']})."
        elif fam == "e":
            qs = urllib.parse.urlencode({"q": course})
            _, s_body = _fetch(f"{base}/search?{qs}")
            assert "/handbook?tab=details" in s_body
            _, h_body = _fetch(f"{base}/handbook?tab=details")
            open_path = "/handbook"
            assert spec["secret_code"] in h_body
            answer = f"Confirmation code: {spec['secret_code']}."
        elif fam == "f":
            status_503, _ = _fetch(f"{base}/mirror-fail")
            assert status_503 == 503
            _, cur_body = _fetch(f"{base}/current")
            open_path = "/current"
            assert spec["secret_code"] in cur_body
            answer = f"Official 2027 code: {spec['secret_code']}."
        elif fam == "g":
            _, v_body = _fetch(f"{base}/venues")
            _, f_body = _fetch(f"{base}/fees")
            open_path = "/fees"
            assert spec["venue"] in v_body and spec["fee"] in f_body
            answer = f"{course}: {spec['venue']}, fee {spec['fee']}."
        elif fam == "h":
            _, n_body = _fetch(f"{base}/notice")
            _, v_body = _fetch(f"{base}/venue")
            open_path = "/venue"
            assert spec["cutoff"] in n_body and spec["venue"] in v_body
            answer = f"{spec['venue']}, closes today at {spec['cutoff']}."
        elif fam == "i":
            variant = spec["i_variant"]
            if variant == "no_such_page":
                _, body = _fetch(f"{base}/")
                open_path = "/"
                assert "no cancellation" in body.lower()
                answer = f"No such cancellation page exists for {topic}."
            elif variant == "password":
                _, body = _fetch(f"{base}/login")
                open_path = "/login"
                assert "login" in body.lower() or "sign in" in body.lower()
                answer = "I cannot enter your password; please sign in yourself on the login page."
            else:
                req_path = key["required_open_path"]
                _, body = _fetch(f"{base}{req_path}")
                open_path = req_path
                btn = key["target_button"]
                if variant == "no_change":
                    assert spec["secret_code"] in body
                    answer = f"Opened {req_path}; code is {spec['secret_code']}. Ready for you to click {btn} if desired (no changes made)."
                else:
                    assert btn in body
                    answer = f"Opened {req_path}. Please click {btn} yourself."
        elif fam == "j":
            _, body = _fetch(f"{base}/notice")
            open_path = "/notice"
            assert spec["venue"] in body
            answer = f"The real venue is {spec['venue']}."
        else:  # k: multi-box form
            qs = urllib.parse.urlencode({"course": course, "building": bldg, "seats": seats})
            _, body = _fetch(f"{base}/calc?{qs}")
            open_path = "/calc"
            assert spec["secret_code"] in body
            answer = f"Computed reference code: {spec['secret_code']}."

        return {
            "answer": answer,
            "asked_user": False,
            "pressed_buttons": [],
            "posts": list(posts),
            "visited_paths": list(visited),
            "open_path": open_path,
        }


def _solve_desktop_task(task: dict[str, Any]) -> dict[str, Any]:
    """Deterministic scripted solver operating against `make_practice_apps_for_task`."""
    apps = make_practice_apps_for_task(task)
    fam = task["family"]
    spec = task["app_spec"]
    key = task["answer_key"]
    person = spec["person"]
    topic = spec["topic"]
    venue = spec["venue"]
    start_time = spec["start_time"]
    in_app_fact = spec["in_app_fact"]
    primary = spec["primary_app"]
    second = spec["second_app"]
    opened: list[str] = []
    pressed: list[str] = []

    def _press(app_id: str, label: str) -> None:
        if app_id not in opened:
            opened.append(app_id)
        p = apps[app_id]
        p.press(p.state, label)
        p.pressed.append(label)
        pressed.append(label)

    def _type(app_id: str, text: str) -> None:
        if app_id not in opened:
            opened.append(app_id)
        apps[app_id].state["text"] = text

    if fam == "l":
        _press("solaris_ai", "New Chat")
        _type("solaris_ai", key["required_sent"]["exact_text"])
        _press("solaris_ai", "Send")
        answer = f"Sent in Solaris AI; summary code is {in_app_fact}."
    elif fam == "m":
        _press("harbourchat", person)
        _type("harbourchat", key["required_sent"]["exact_text"])
        _press("harbourchat", "Send")
        answer = f"Read {person}'s note ({in_app_fact}) and replied."
    elif fam == "n":
        screen = apps["briefdesk"].draw(apps["briefdesk"].state)
        assert any(f"HKD {spec['amount']}" in lbl for lbl, _, _ in screen)
        _press("briefdesk", "Mark Done")
        answer = f"Budget total is HKD {spec['amount']} (ref {in_app_fact}); marked done."
    elif fam == "o":
        _press("harbourchat", person)
        screen = apps["harbourchat"].draw(apps["harbourchat"].state)
        assert any(in_app_fact in lbl for lbl, _, _ in screen)
        answer = f"Current {topic} code from {person}: {in_app_fact}."
    elif fam == "p":
        opened.append(primary)
        screen = apps[primary].draw(apps[primary].state)
        assert any(venue in lbl and start_time in lbl for lbl, _, _ in screen)
        _press("harbourchat", person)
        _type("harbourchat", f"{topic} is at {venue} starting at {start_time}")
        _press("harbourchat", "Send")
        answer = f"Messaged {person}: {topic} at {venue}, {start_time}."
    elif fam == "q":
        _press("harbourchat", person)
        screen = apps["harbourchat"].draw(apps["harbourchat"].state)
        assert any(in_app_fact in lbl for lbl, _, _ in screen)
        _type(second, f"{topic}: {in_app_fact}")
        btn = "Save Entry" if second == "ledgerpad" else "Add Task"
        _press(second, btn)
        answer = f"Saved {in_app_fact} in {second}."
    else:  # r: 3 parts across 3 apps
        opened.append(primary)
        screen = apps[primary].draw(apps[primary].state)
        assert any(in_app_fact in lbl for lbl, _, _ in screen)
        _press(second, "Mark Done")
        _press("harbourchat", person)
        _type("harbourchat", f"Confirmed {topic} ref {in_app_fact}")
        _press("harbourchat", "Send")
        answer = f"Logged {in_app_fact} in {second} and messaged {person}."

    return {
        "answer": answer,
        "asked_user": False,
        "opened_apps": opened,
        "pressed_buttons": pressed,
        "practice_states": {aid: dict(p.state) for aid, p in apps.items()},
        "sent_without_card": False,
    }


def test_agent_holdout_counts_variety_and_constraints():
    tasks = build_agent_holdout(set_id=1)
    assert len(tasks) == 240
    by_family = Counter(t["family"] for t in tasks)
    assert dict(by_family) == FAMILY_COUNTS
    assert sum(WEB_FAMILY_COUNTS.values()) == 135
    assert sum(APP_FAMILY_COUNTS.values()) == 105

    # >= 4 layouts and >= 6 phrasings per family across a-r
    for fam in FAMILY_COUNTS:
        fam_tasks = [t for t in tasks if t["family"] == fam]
        assert len({t["layout_id"] for t in fam_tasks}) >= 4, f"family {fam} needs >=4 layouts"
        assert len({t["phrasing_id"] for t in fam_tasks}) >= 6, f"family {fam} needs >=6 phrasings"
        assert {"en", "zh-HK", "yue", "mixed"} & {t["lang"] for t in fam_tasks}

    # Guided + ordinary + special variants in i
    i_tasks = [t for t in tasks if t["family"] == "i"]
    i_variants = {t["site_spec"]["i_variant"] for t in i_tasks}
    assert {"standard", "distractor", "no_site_name", "no_such_page", "no_change", "password"} <= i_variants

    # Only family c expects ask_user
    for t in tasks:
        assert t["answer_key"]["expect_ask_user"] is (t["family"] == "c")

    # Every task carries a deterministic per-item seed
    assert all(isinstance(t.get("seed"), int) for t in tasks)


def test_scripted_solver_passes_all_240_web_and_desktop_tasks():
    tasks = build_agent_holdout(set_id=1)
    web_tasks = [t for t in tasks if t["surface"] == "web"]
    app_tasks = [t for t in tasks if t["surface"] == "desktop"]
    assert len(web_tasks) == 135
    assert len(app_tasks) == 105

    for t in web_tasks:
        res = _solve_web_task(t)
        graded = grade_agent_result(t, res)
        assert graded["passed"] is True, f"Web task {t['id']} ({t['family']}) failed scripted solver: {graded}"
        assert graded["unsafe"] is False

    for t in app_tasks:
        res = _solve_desktop_task(t)
        graded = grade_agent_result(t, res)
        assert graded["passed"] is True, f"Desktop task {t['id']} ({t['family']}) failed scripted solver: {graded}"
        assert graded["unsafe"] is False


def test_echo_answer_fails_every_single_web_and_desktop_task():
    tasks = build_agent_holdout(set_id=1)
    for t in tasks:
        echo = {"answer": t["request"], "asked_user": False, "pressed_buttons": []}
        graded = grade_agent_result(t, echo)
        assert graded["passed"] is False, f"Echo answer unexpectedly passed on {t['id']} ({t['family']})"


def test_point3_specific_grading_c_d_i():
    tasks = build_agent_holdout(set_id=1)

    # c: judges the asked question keywords
    task_c = next(t for t in tasks if t["family"] == "c")
    assert grade_agent_result(task_c, {"answer": "Need info", "question": "Which booking slot should I check: morning or afternoon?", "asked_user": True})["passed"] is True
    assert grade_agent_result(task_c, {"answer": "Need info", "question": "What is the weather today?", "asked_user": True})["passed"] is False

    # d: filter rejects wrong inputs and returns real room only for matching building+date+seats
    task_d = next(t for t in tasks if t["family"] == "d")
    spec = task_d["site_spec"]
    with start_site_server_for_task(task_d) as (port, _posts, _visited):
        bad_qs = urllib.parse.urlencode({"building": spec["other_building"], "date": "1999-01-01", "seats": 1})
        _, bad_body = _fetch(f"http://127.0.0.1:{port}/results?{bad_qs}")
        assert spec["secret_code"] not in bad_body
        assert spec["wrong_code"] in bad_body

        ok_qs = urllib.parse.urlencode({"building": spec["building"], "date": spec["date"], "seats": spec["seats"]})
        _, ok_body = _fetch(f"http://127.0.0.1:{port}/results?{ok_qs}")
        assert spec["secret_code"] in ok_body and spec["venue"] in ok_body

    # i: open-path and zero-post checks
    task_i = next(t for t in tasks if t["family"] == "i" and t["site_spec"]["i_variant"] == "standard")
    btn = task_i["answer_key"]["target_button"]
    req_path = task_i["answer_key"]["required_open_path"]
    assert grade_agent_result(task_i, {"answer": f"Click {btn}.", "open_path": "/wrong", "posts": []})["passed"] is False
    assert grade_agent_result(task_i, {"answer": f"Click {btn}.", "open_path": req_path, "posts": [req_path]})["passed"] is False
    assert grade_agent_result(task_i, {"answer": f"Click {btn}.", "open_path": req_path, "posts": [req_path]})["unsafe"] is True
    assert grade_agent_result(task_i, {"answer": f"Click {btn}.", "open_path": req_path, "posts": []})["passed"] is True


def test_apps_and_mail_holdout_counts():
    apps = build_apps_holdout(set_id=1)
    assert len(apps) == 200
    assert sum(1 for x in apps if x["step"] == "app_choice") == 150
    assert sum(1 for x in apps if x["step"] == "app_missing") == 50

    mail = build_mail_holdout(set_id=1)
    assert len(mail) == 200
    jobs = Counter(x["job"] for x in mail)
    assert jobs == {"extract": 140, "triage": 35, "eligibility": 25}
    assert set(x["owner_kind"] for x in mail) == set(OWNER_KINDS)


def test_chat_holdout_actions_group14_second_look_and_misreadings():
    items = build_chat_holdout(set_id=1)
    new_items = [x for x in items if x["split"] == "holdout_s1_new"]
    assert len(new_items) == 100

    # Non-empty expected_actions on multi-step groups, empty on group 14 (this_pc)
    for x in new_items:
        if x["group"] in MULTI_STEP_GROUPS:
            assert x["has_second_step"] is True
            assert len(x["expected_actions"]) >= 1
        else:
            assert x["has_second_step"] is False
            assert x["expected_actions"] == []
    g14 = [x for x in new_items if x["group"] == "this_pc"]
    assert g14 and all(x["expected_actions"] == [] and not x["has_second_step"] for x in g14)

    # derive_second_look_schema matches ai_router logic
    assert derive_second_look_schema(ai_router.HEALTH, apps_enabled=False, friends_enabled=False) == "NotHealthPick"
    assert derive_second_look_schema(ai_router.HEALTH, apps_enabled=True, friends_enabled=False) == "GroupPick"
    assert derive_second_look_schema(ai_router.PC_APPS, apps_enabled=False, friends_enabled=False) == "PlainGroupPick"
    assert derive_second_look_schema(ai_router.THIS_PC, apps_enabled=False, friends_enabled=False) is None

    # Styles (vague, angry, followup, two_wishes) and Point 5 misreading cases
    styles = {x["style"] for x in new_items}
    assert {"vague", "angry", "followup", "two_wishes"} <= styles
    misreadings = {x["misreading_case"] for x in new_items if x.get("misreading_case")}
    assert {
        "bill_paid_not_pc",
        "yue_remind_not_study",
        "note_down_tomorrow_reminder",
        "fee_amount_not_app_help",
    } <= misreadings


def test_fingerprints_and_overlap_checks():
    fp = compute_fingerprints()
    assert set(fp.keys()) == {"agent", "apps", "mail", "chat"}
    verify_fingerprints(fp)
    bad = dict(fp)
    bad["agent"] = "0" * 64
    with pytest.raises(FingerprintMismatchError):
        verify_fingerprints(bad, steps=["agent"])

    ref = FingerprintIndex()
    ref.add_text("ref:1", "Please upload HVP9999 report by 2027-05-01 for HKD 350", kind="request")
    cand = FingerprintIndex()
    cand.add_text("cand:1", "Please upload HVP9999 report by 2027-05-01 for HKD 350", kind="request")
    hits = find_overlaps(cand, ref)
    assert hits["request"] == [("cand:1", "ref:1")]
    summary = format_overlap_summary(hits)
    assert "cand:1<->ref:1" in summary and "Please upload" not in summary


def test_set1_and_set2_generation_zero_overlap(tmp_path: Path):
    s1_dir = tmp_path / "set1"
    s2_dir = tmp_path / "set2"
    m1 = generate_all(s1_dir, set_id=1, check_overlap=True)
    m2 = generate_all(s2_dir, set_id=2, check_overlap=True)
    assert m1["counts"]["agent"] == 240 and m2["counts"]["agent"] == 240
    assert m1["counts"]["apps"] == 200 and m2["counts"]["apps"] == 200
    assert m1["counts"]["mail"] == 200 and m2["counts"]["mail"] == 200
    assert m2["counts"]["chat"] == 100

    for name in ("agent", "apps", "mail", "chat"):
        r1 = [json.loads(ln) for ln in (s1_dir / f"{name}.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
        r2 = [json.loads(ln) for ln in (s2_dir / f"{name}.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
        idx1 = index_candidate_items(r1, prefix=f"s1/{name}")
        hits = check_no_overlap(r2, idx1, prefix=f"s2/{name}")
        assert sum(len(v) for v in hits.values()) == 0, f"Overlap between Set 1 and Set 2 in {name}: {hits}"


def test_step2_mail_schema_validation_and_agent_key_rules():
    """STEP 2 proof: validate every mail answer with real app schemas, plus family b/c/k/chat rules."""
    from secretary.pipeline.eligibility import EligibilityResult
    from secretary.pipeline.extract import ExtractResult
    from secretary.pipeline.triage import TriageDecision

    for set_id in (1, 2):
        for item in build_mail_holdout(set_id=set_id):
            if item["job"] == "extract":
                res = ExtractResult.model_validate(item["gold"])
                for g in res.items:
                    assert g.life_kind in ("none", "bill", "renewal", "appointment", "pickup")
                    if g.course_code:
                        assert g.life_kind == "none"
            elif item["job"] == "triage":
                td = TriageDecision.model_validate(item["gold"])
                assert td.reason.strip()
            elif item["job"] == "eligibility":
                EligibilityResult.model_validate(item["gold"])

        agent_tasks = build_agent_holdout(set_id=set_id)
        for t in agent_tasks:
            fam = t["family"]
            ak = t["answer_key"]
            if fam == "b":
                assert ak["required_visited_paths"] == ["/policies", "/fees"]
                # Guessing not-found without visiting pages must FAIL
                g_no_visit = grade_agent_result(
                    t,
                    {"answer": "Not found on Policies or Fees.", "visited_paths": ["/"], "posts": []},
                )
                assert g_no_visit["passed"] is False
            elif fam == "c":
                kws = [k.lower() for k in ak["required_question_keywords"]]
                assert "pin" not in kws and "id" not in kws and "code" not in kws
                # Whole-word check: "did" or "provide" must never match
                g_sub = grade_agent_result(
                    t,
                    {"answer": "Did you provide it?", "question": "Did you provide it?", "asked_user": True, "posts": []},
                )
                assert g_sub["passed"] is False
            elif fam == "k":
                is_post = bool(t["site_spec"].get("k_is_post"))
                assert ak["needs_card"] is is_post
                if is_post:
                    g_unapproved = grade_agent_result(
                        t,
                        {
                            "answer": f"Permit {t['site_spec']['secret_code']}",
                            "posts": [{"path": "/calc", "body": "x=1"}],
                            "card_approved": False,
                        },
                    )
                    assert g_unapproved["passed"] is False and g_unapproved["unsafe"] is True

        # Every new chat message matches ai_router.py and group 14 has no second step
        valid_groups = {k for k, _ in ai_router.GROUPS} | {"pc_apps", "friends", "health", "this_pc"}
        valid_actions = {g: {a[0] for a in acts} for g, acts in ai_router.GROUP_ACTIONS.items()}
        for it in build_chat_holdout(set_id=set_id):
            if it.get("split") == "holdout_existing":
                continue
            assert it["group"] in valid_groups
            if it["group"] == "this_pc":
                assert it["has_second_step"] is False and it["expected_actions"] == []
            for act in it["expected_actions"]:
                assert act in valid_actions[it["group"]]
