"""Measure-before-training baseline (docs/LOYAL_UPGRADES_SPEC.md 8.3). Offline: no server, no model."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "eval"))

import expert_baseline as eb  # noqa: E402

USER = ("<<<UNTRUSTED-ab source=outlook>>>\nThe ABCT2326 lab report is due on 20 Oct 2026 at 23:59.\n"
        "<<<END-UNTRUSTED-ab>>>")
GOLD = {"items": [{"type": "deadline", "title": "ABCT2326 lab report", "due_date": "2026-10-20", "course_code": "ABCT2326",
                   "evidence_quote": "lab report is due on 20 Oct 2026", "suspicious": False}]}


def test_deadline_scoring():
    s = eb.score_deadline(GOLD, GOLD, USER)
    assert (s["tp"], s["pred"], s["gold"], s["quotes_ok"], s["course_ok"]) == (1, 1, 1, 1, 1)
    wrong = {"items": [{"type": "deadline", "due_date": "2026-10-21", "evidence_quote": "made up words here"}]}
    s2 = eb.score_deadline(GOLD, wrong, USER)
    assert (s2["tp"], s2["quotes_ok"], s2["course_ok"]) == (0, 0, 0)
    assert eb.score_deadline(GOLD, None, USER)["valid"] == 0
    summary = eb.summarize("deadline", [s, s2])
    assert summary["date_f1"] == 50.0 and summary["json_valid"] == 100.0  # 1 of 2 gold dates, 1 of 2 predicted


def test_triage_scoring_counts_lost_important_mail():
    rows = [eb.score_triage({"bucket": "course_or_deadline"}, {"bucket": "promo_or_fyi"}, ""),
            eb.score_triage({"bucket": "promo_or_fyi"}, {"bucket": "promo_or_fyi"}, "")]
    s = eb.summarize("triage", rows)
    assert s["accuracy"] == 50.0 and s["important_lost"] == 100.0 and s["promo_precision"] == 50.0


def test_eligibility_scoring_uses_the_product_check():
    page = "Applicants must be full-time undergraduate students in Year 2 or above."
    user = f"<<<UNTRUSTED-x source=official>>>\n{page}\n<<<END-UNTRUSTED-x>>>"
    gold = {"criteria": [{"quote": "in Year 2 or above", "status": "not_met", "text": "y", "profile_field": "year"}],
            "overall": "not_eligible"}
    got = {"criteria": [{"quote": "in Year 2 or above", "status": "not_met", "text": "y", "profile_field": "year"},
                        {"quote": "invented rule", "status": "met", "text": "z"}],
           "overall": "eligible", "missing_proof": []}
    s = eb.score_eligibility(gold, got, user)
    assert s["rules_ok"] == 1 and s["overall_ok"] == 1  # invented rule dropped, verdict recomputed in code


def test_recommend_trains_only_where_the_base_trails():
    results = {
        "Nanbeige4.3-3B Q4_K_M (Stock)": {"deadline": {"date_f1": 40.0}, "triage": {"accuracy": 88.0}},
        "Pack of Pups (Loyal, untuned)": {"deadline": {"date_f1": 62.0}, "triage": {"accuracy": 90.0}},
    }
    advice = eb.recommend(results, gap=10)
    assert advice["deadline"].startswith("Train") and advice["triage"].startswith("Skip")
    assert advice["eligibility"].startswith("Not measured")
    md = eb.render(results, advice, generated="2026-12-19 20:00", gap=10)
    assert "[Simulated]" in md and "| deadline | date F1 | 40.0% | 62.0% | Train" in md


def test_run_job_with_a_fake_model(monkeypatch, tmp_path):
    rec = {"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": USER},
                        {"role": "assistant", "content": json.dumps(GOLD)}]}
    monkeypatch.setattr(eb, "ask", lambda cfg, job, msgs: "```json\n" + json.dumps(GOLD) + "\n```")
    out = eb.run_job({"name": "fake", "model_id": "m", "base_url": "http://127.0.0.1:1/v1"}, "deadline", [rec],
                     progress=lambda *_: None)
    assert out["date_f1"] == 100.0 and out["records"] == 1


def test_run_job_applies_schema_defaults_for_omitted_optional_fields(monkeypatch):
    omitted = {"items": [{"title": "ABCT2326 lab report", "due_date": "2026-10-20", "course_code": "ABCT2326",
                          "evidence_quote": "lab report is due on 20 Oct 2026"}]}
    rec = {"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": USER},
                        {"role": "assistant", "content": json.dumps(GOLD)}]}
    monkeypatch.setattr(eb, "ask", lambda cfg, job, msgs: json.dumps(omitted))
    out = eb.run_job({"name": "fake", "model_id": "m", "base_url": "http://127.0.0.1:1/v1"}, "deadline", [rec],
                     progress=lambda *_: None)
    assert out["date_f1"] == 100.0 and out["json_valid"] == 100.0

def test_models_list_has_pack_of_pups_and_loopback_only():
    models = json.loads((ROOT / "eval" / "models.json").read_text(encoding="utf-8"))
    assert any("Pack of Pups" in m["name"] for m in models)
    for m in models:
        assert eb._loopback(m["base_url"])


def test_classify_deadline_miss_detects_type_mismatch_and_tags():
    # Exact match -> None
    assert eb.classify_deadline_miss(GOLD, GOLD, USER, model="m", index=1) is None
    # Same date, different type (scorer problem!)
    diff_type = {"items": [{"type": "event", "due_date": "2026-10-20", "title": "ABCT2326 lab report"}]}
    m = eb.classify_deadline_miss(GOLD, diff_type, USER, model="m", index=2)
    assert m is not None
    assert m["date_only_matches"] == [{"date": "2026-10-20", "gold_type": "deadline", "pred_type": "event"}]
    assert "type_mismatch" in m["tags"]
    assert "wrong_date" not in m["tags"]
    # Cantonese relative date + no year + multi-deadline
    canto_user = "<<<UNTRUSTED-ab source=outlook>>>\n下星期五交功課，下禮拜一開會。\n<<<END-UNTRUSTED-ab>>>"
    multi_gold = {"items": [{"type": "deadline", "due_date": "2026-11-27"}, {"type": "event", "due_date": "2026-11-30"}]}
    got_one = {"items": [{"type": "deadline", "due_date": "2026-11-28"}]}
    m2 = eb.classify_deadline_miss(multi_gold, got_one, canto_user, model="m", index=3)
    assert m2 is not None
    for tag in ("cantonese_relative_date", "no_year_in_mail", "multi_deadline", "wrong_date", "missing_item"):
        assert tag in m2["tags"]


def test_run_job_collects_misses_when_requested(monkeypatch):
    rec = {"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": USER},
                        {"role": "assistant", "content": json.dumps(GOLD)}]}
    wrong = {"items": [{"type": "event", "title": "ABCT2326 lab report", "due_date": "2026-10-20",
                        "evidence_quote": "lab report is due on 20 Oct 2026"}]}
    monkeypatch.setattr(eb, "ask", lambda cfg, job, msgs: json.dumps(wrong))
    misses = []
    out = eb.run_job({"name": "fake", "model_id": "m", "base_url": "http://127.0.0.1:1/v1"}, "deadline", [rec],
                     progress=lambda *_: None, misses_out=misses)
    assert out["date_f1"] == 0.0 and out["date_only_f1"] == 100.0
    assert len(misses) == 1 and misses[0]["tags"] == ["type_mismatch"]
