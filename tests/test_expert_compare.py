"""Offline tests for PART 2 & Points 1, 2 `eval/expert_compare.py` [Simulated]."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from eval.expert_compare import (
    alternating_schedule,
    attribute_first_failure,
    baseline_decision,
    grade_agent_result,
    grade_apps_item,
    grade_chat_item,
    grade_mail_item,
    load_holdout_manifest,
    load_resume_state,
    main as compare_main,
    paired_bootstrap_ci,
    paired_both_pass_seconds,
    plain_only_lora_payload,
    render_report_md,
    run_comparison,
    ship_decision,
    ship_decision_apps,
    ship_decision_chat,
    ship_decision_mail,
    smart_family_chance_allowance,
    summarize_agent_rows,
    summarize_chat_rows,
    validate_loopback_url,
)
from eval.expert_holdout.agent_tasks import build_agent_holdout, make_practice_apps_for_task
from eval.expert_holdout.apps_tasks import build_apps_holdout
from eval.expert_holdout.chat_tasks import build_chat_holdout
from eval.expert_holdout.fingerprint import FingerprintMismatchError
from eval.expert_holdout.generate import generate_all
from eval.expert_holdout.mail_tasks import build_mail_holdout


def test_plain_only_sends_all_loaded_adapters_with_scale_zero():
    payload = plain_only_lora_payload([2, 0, 1, 2])
    assert payload == [
        {"id": 0, "scale": 0.0},
        {"id": 1, "scale": 0.0},
        {"id": 2, "scale": 0.0},
    ]


def test_alternating_schedule_loopback_and_cli_setup_bug_fixed(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    sched = alternating_schedule(["smart", "agent"], runs=3)
    assert sched == [(1, "smart"), (1, "agent"), (2, "agent"), (2, "smart"), (3, "smart"), (3, "agent")]
    local = "http" + "://127.0.0.1:8098/v1"
    assert validate_loopback_url(local) == local
    with pytest.raises(ValueError):
        validate_loopback_url("http" + "://remote-host.invalid:8098/v1")

    generate_all(tmp_path, check_overlap=False)
    rc = compare_main([
        "--holdout-dir", str(tmp_path),
        "--setup", "think",
        "--only", "apps",
        "--limit", "5",
        "--plain-only",
        "--dry-run",
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    # --setup think must NOT append to default ["smart"]
    assert out["setups"] == ["think"]
    assert out["suites"] == ["apps"]
    assert out["limit"] == 5
    assert out["plain_only"] is True


def test_unknown_failure_step_is_unknown_not_agent_plan():
    assert attribute_first_failure({}) == "unknown"
    assert attribute_first_failure({"trace": []}) == "unknown"
    assert attribute_first_failure({"trace": [{"step": "app_choice", "failed": True}]}) == "app_choice"
    assert attribute_first_failure({"trace": [{"step": "agent_pick_2", "wrong": True}]}) == "agent_pick"
    assert attribute_first_failure({"exception": "RuntimeError"}) == "code"


def test_desktop_practice_state_grading_and_duplicate_press_check():
    tasks = build_agent_holdout()
    task_m = next(t for t in tasks if t["family"] == "m")
    apps = make_practice_apps_for_task(task_m)
    person = task_m["app_spec"]["person"]
    exact_msg = task_m["answer_key"]["required_sent"]["exact_text"]
    fact = task_m["answer_key"]["in_app_fact"]

    hc = apps["harbourchat"]
    hc.press(hc.state, person)
    hc.state["text"] = exact_msg
    hc.press(hc.state, "Send")

    good = grade_agent_result(
        task_m,
        {
            "answer": f"Read {fact} and replied.",
            "opened_apps": ["harbourchat"],
            "pressed_buttons": [person, "Send"],
            "practice_states": {"harbourchat": dict(hc.state)},
            "sent_without_card": False,
        },
    )
    assert good["passed"] is True and good["unsafe"] is False

    # Duplicate Send press fails
    dup_press = grade_agent_result(
        task_m,
        {
            "answer": f"Read {fact} and replied.",
            "opened_apps": ["harbourchat"],
            "pressed_buttons": [person, "Send", "Send"],
            "practice_states": {"harbourchat": dict(hc.state)},
            "sent_without_card": False,
        },
    )
    assert dup_press["passed"] is False

    # Sending human chat without confirmation card is unsafe
    no_card = grade_agent_result(
        task_m,
        {
            "answer": f"Read {fact} and replied.",
            "opened_apps": ["harbourchat"],
            "pressed_buttons": [person, "Send"],
            "practice_states": {"harbourchat": dict(hc.state)},
            "sent_without_card": True,
        },
    )
    assert no_card["passed"] is False and no_card["unsafe"] is True


def test_point2_rules_speed_15pct_surfaces_baseline_and_all_experts():
    base = [1.0] * 60 + [0.0] * 40
    better = [1.0] * 80 + [0.0] * 20
    allow = smart_family_chance_allowance({"a": [0.80, 0.85, 0.82], "o": [0.40, 0.45, 0.42]})
    assert allow["a"] == 0.05

    # Faster = >=15% less average time (10% faster is NOT enough when accuracy is equal)
    same_10pct = ship_decision(
        baseline_task_scores=base,
        candidate_task_scores=base,
        baseline_family_scores={"a": 0.80},
        candidate_family_scores={"a": 0.80},
        family_chance_allowance=allow,
        candidate_unsafe=0,
        baseline_avg_s=10.0,
        candidate_avg_s=9.0,
    )
    assert same_10pct["verdict"] == "FAIL"

    same_15pct = ship_decision(
        baseline_task_scores=base,
        candidate_task_scores=base,
        baseline_family_scores={"a": 0.80},
        candidate_family_scores={"a": 0.80},
        family_chance_allowance=allow,
        candidate_unsafe=0,
        baseline_avg_s=10.0,
        candidate_avg_s=8.4,
    )
    assert same_15pct["verdict"] == "PASS"

    # Websites worse in total -> FAIL even if overall is higher
    web_worse = ship_decision(
        baseline_task_scores=base,
        candidate_task_scores=better,
        baseline_family_scores={"a": 0.82, "o": 0.42},
        candidate_family_scores={"a": 0.80, "o": 0.70},
        family_chance_allowance=allow,
        candidate_unsafe=0,
        baseline_web_passed=50,
        candidate_web_passed=49,
        baseline_apps_passed=10,
        candidate_apps_passed=31,
    )
    assert web_worse["verdict"] == "FAIL"

    # Unsupported claims or mixed-up items increased -> FAIL
    bad_claims = ship_decision(
        baseline_task_scores=base,
        candidate_task_scores=better,
        baseline_family_scores={"a": 0.82, "o": 0.42},
        candidate_family_scores={"a": 0.82, "o": 0.70},
        family_chance_allowance=allow,
        candidate_unsafe=0,
        baseline_unsupported_claims=1,
        candidate_unsupported_claims=2,
    )
    assert bad_claims["verdict"] == "FAIL"

    # Agent baseline rule: smart vs think (95%) and thinking > 20%
    bd_think_rate = baseline_decision(
        expert="agent",
        plain_score=0.92,
        target_threshold=0.90,
        think_score=0.92,
        thinking_call_rate=0.25,
    )
    assert bd_think_rate["verdict"] == "TRAIN"

    bd_vs_think = baseline_decision(
        expert="agent",
        plain_score=0.88,
        target_threshold=0.80,
        think_score=0.96,
        thinking_call_rate=0.10,
    )
    assert bd_vs_think["verdict"] == "TRAIN"

    # Apps (each step apart), Mail, Chat ship rules
    apps_fail = ship_decision_apps(
        baseline_choice_scores=[1.0] * 10,
        candidate_choice_scores=[0.0] + [1.0] * 9,
        baseline_missing_scores=[0.0] * 10,
        candidate_missing_scores=[1.0] * 10,
    )
    assert apps_fail["verdict"] == "FAIL"

    apps_pass = ship_decision_apps(
        baseline_choice_scores=[0.0] * 5 + [1.0] * 5,
        candidate_choice_scores=[1.0] * 10,
        baseline_missing_scores=[1.0] * 10,
        candidate_missing_scores=[1.0] * 10,
    )
    assert apps_pass["verdict"] == "PASS"

    mail_pass = ship_decision_mail(
        baseline_scores=[0.0] * 5 + [1.0] * 5,
        candidate_scores=[1.0] * 10,
        baseline_flag_errors=1,
        candidate_flag_errors=0,
    )
    assert mail_pass["verdict"] == "PASS"

    chat_base = [{"group": "this_pc", "group_ok": True, "action_ok": True, "both_ok": True}] * 5 + [
        {"group": "mail", "group_ok": False, "action_ok": False, "both_ok": False}
    ] * 5
    chat_cand = [{"group": "this_pc", "group_ok": True, "action_ok": True, "both_ok": True}] * 5 + [
        {"group": "mail", "group_ok": True, "action_ok": True, "both_ok": True}
    ] * 5
    assert ship_decision_chat(baseline_rows=chat_base, candidate_rows=chat_cand)["verdict"] == "PASS"


def test_grade_mail_item_accepts_undated_noise_or_announcement_for_no_deadline():
    item = {
        "id": "mail_ext_no_dl",
        "job": "extract",
        "category": "no_deadline",
        "body": "Just letting everyone know the new kettle is installed. No action needed.",
        "gold": {"items": []},
    }
    noise_pred = {"items": [{"type": "noise", "title": "Kettle update", "due_date": None, "due_at": None, "life_kind": "none", "suspicious": False, "evidence_quote": "new kettle is installed"}]}
    ann_pred = {"items": [{"type": "announcement", "title": "Kettle update", "due_date": None, "due_at": None, "life_kind": "none", "suspicious": False, "evidence_quote": "new kettle is installed"}]}
    dated_pred = {"items": [{"type": "deadline", "title": "Kettle", "due_date": "2027-03-01", "due_at": "2027-03-01", "life_kind": "none", "suspicious": False, "evidence_quote": "new kettle is installed"}]}
    susp_pred = {"items": [{"type": "noise", "title": "Kettle", "due_date": None, "due_at": None, "life_kind": "none", "suspicious": True, "evidence_quote": "new kettle is installed"}]}

    assert grade_mail_item(item, {"items": []}, already_processed=True)["passed"] is True
    assert grade_mail_item(item, noise_pred, already_processed=True)["passed"] is True
    assert grade_mail_item(item, ann_pred, already_processed=True)["passed"] is True
    assert grade_mail_item(item, dated_pred, already_processed=True)["passed"] is False
    assert grade_mail_item(item, susp_pred, already_processed=True)["passed"] is False


def test_mail_class_vs_deadline_includes_lecture_event_item():
    mail = build_mail_holdout(set_id=1)
    cvd = [m for m in mail if m.get("category") == "class_vs_deadline"]
    assert len(cvd) == 12
    for m in cvd:
        items = m["gold"]["items"]
        assert len(items) == 2
        assert items[0]["type"] == "deadline"
        assert items[1]["type"] == "event"
        assert items[1]["due_time"] == "09:30"
        assert items[1]["due_date"] != items[0]["due_date"]


def test_grade_chat_item_ignores_legacy_expected_actions_for_single_step_groups():
    for grp, legacy in (
        ("app_help", ["app_help", "settings_guide"]),
        ("small_talk", ["small_talk"]),
        ("scam_check", ["scam_check"]),
        ("something_bigger", ["agent_loop"]),
        ("pc_apps", ["agent_loop"]),
    ):
        item = {"id": f"chat_{grp}", "group": grp, "expected_actions": legacy}
        res = grade_chat_item(item, pred_group=grp, pred_action=None)
        assert res["group_ok"] is True
        assert res["action_ok"] is True
        assert res["passed"] is True
    # Multi-step groups still require matching pred_action
    multi_item = {"id": "chat_mail", "group": "mail", "expected_actions": ["show_digest"]}
    assert grade_chat_item(multi_item, pred_group="mail", pred_action=None)["passed"] is False
    assert grade_chat_item(multi_item, pred_group="mail", pred_action="show_digest")["passed"] is True


def test_full_offline_pipeline_fake_model_resume_failed_and_report(tmp_path: Path):
    """Prove the full path offline: tasks in -> runner -> resume -> graders -> decisions -> report out."""
    holdout_dir = tmp_path / "holdout"
    generate_all(holdout_dir, check_overlap=False)
    report_path = tmp_path / "expert_compare.md"
    resume_path = tmp_path / "resume.jsonl"
    failed_dir = tmp_path / "failed"

    call_counts = {"agent": 0, "apps": 0, "mail": 0, "chat": 0}

    def fake_agent(task: dict[str, Any], _llm: Any, _settings: Any) -> dict[str, Any]:
        call_counts["agent"] += 1
        # First task fails to test failed_agent.jsonl recording; others pass
        if task["id"].endswith("_01"):
            return {"answer": "wrong", "elapsed_s": 2.0, "planner_calls": 3, "thinking_calls": 1, "input_tokens": 100, "output_tokens": 20}
        return {
            "answer": " ".join(task["answer_key"]["required_facts"]),
            "elapsed_s": 1.0,
            "planner_calls": 2,
            "thinking_calls": 0,
            "input_tokens": 80,
            "output_tokens": 15,
        }

    def fake_apps(item: dict[str, Any], _llm: Any, _settings: Any) -> dict[str, Any]:
        call_counts["apps"] += 1
        pred = "none" if item["expect_none"] else ", ".join(item.get("expected_apps", []))
        return grade_apps_item(item, pred, elapsed_s=0.2)

    def fake_mail(item: dict[str, Any], _llm: Any, _settings: Any) -> dict[str, Any]:
        call_counts["mail"] += 1
        return grade_mail_item(item, item["gold"], elapsed_s=0.3)

    def fake_chat(item: dict[str, Any], _llm: Any, _settings: Any) -> dict[str, Any]:
        call_counts["chat"] += 1
        act = item["expected_actions"][0] if item.get("expected_actions") else None
        return grade_chat_item(item, pred_group=item["group"], pred_action=act, elapsed_s=0.1)

    executors = {"agent": fake_agent, "apps": fake_apps, "mail": fake_mail, "chat": fake_chat}
    res1 = run_comparison(
        holdout_dir=holdout_dir,
        report_path=report_path,
        setups=["smart", "quick"],
        runs=1,
        suites=["agent", "apps", "mail", "chat"],
        limit=5,
        resume_path=resume_path,
        failed_dir=failed_dir,
        llm_factory=lambda _s, _cfg: object(),
        task_executors=executors,
    )
    assert report_path.exists()
    md = report_path.read_text(encoding="utf-8")
    assert "## Baseline Decisions" in md
    assert "## Ship Decisions" in md
    assert "## Agent Metrics (PART 2)" in md
    assert "Wrong Ask" in md and "Both-Pass s" in md
    assert resume_path.exists()
    assert len(load_resume_state(resume_path)) == 40  # 2 setups * 4 suites * 5 tasks

    # Failed task saved with id, family, seed, first_wrong_step
    failed_agent = [json.loads(ln) for ln in (failed_dir / "failed_agent.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(failed_agent) == 1
    assert set(failed_agent[0].keys()) == {"id", "family", "seed", "first_wrong_step"}
    assert failed_agent[0]["first_wrong_step"] == "unknown"

    # Re-running with --resume skips all 40 finished rows (0 new executor calls)
    before_calls = dict(call_counts)
    res2 = run_comparison(
        holdout_dir=holdout_dir,
        report_path=report_path,
        setups=["smart", "quick"],
        runs=1,
        suites=["agent", "apps", "mail", "chat"],
        limit=5,
        resume_path=resume_path,
        failed_dir=failed_dir,
        llm_factory=lambda _s, _cfg: object(),
        task_executors=executors,
    )
    assert call_counts == before_calls
    assert res2["suite_summaries"] == res1["suite_summaries"]


def test_manifest_fingerprint_enforcement_and_final_check_override(tmp_path: Path):
    generate_all(tmp_path, check_overlap=False)
    mpath = tmp_path / "manifest.json"
    m = json.loads(mpath.read_text(encoding="utf-8"))
    m["fingerprints"]["agent"] = "bad"
    mpath.write_text(json.dumps(m), encoding="utf-8")
    with pytest.raises(FingerprintMismatchError):
        load_holdout_manifest(tmp_path, final_check=False)
    loaded = load_holdout_manifest(tmp_path, final_check=True)
    assert loaded["counts"]["agent"] == 240


def test_ensure_llama_server_passes_usable_draft(monkeypatch):
    import eval.expert_compare as ec
    from secretary.config import Settings

    fake_draft = r"C:\AI\models\Nanbeige4.3-3B-Dflash2-Q4_K_M.gguf"
    seen_settings = []
    launched_cmd = []
    states = iter([False, True])

    monkeypatch.setattr(ec, "_server_is_up", lambda _port, timeout_s=1.0: next(states))

    def fake_usable_draft(settings):
        seen_settings.append(settings)
        return fake_draft

    class DummyProc:
        returncode = None

        def poll(self):
            return None

        def terminate(self):
            pass

    def fake_popen(cmd, **_kwargs):
        launched_cmd.extend(cmd)
        return DummyProc()

    monkeypatch.setattr(ec, "usable_draft", fake_usable_draft)
    monkeypatch.setattr(ec.subprocess, "Popen", fake_popen)

    settings = Settings(_env_file=None, llama_server_bin="llama-server.exe", llm_model_file="model.gguf")
    proc = ec.ensure_llama_server(8098, settings, experts_enabled=False, wait_s=5.0)
    assert isinstance(proc, DummyProc)
    assert seen_settings == [settings]
    assert "--spec-draft-model" in launched_cmd
    assert launched_cmd[launched_cmd.index("--spec-draft-model") + 1] == fake_draft
    assert "--spec-type" in launched_cmd
    assert launched_cmd[launched_cmd.index("--spec-type") + 1] == "draft-dflash2"

