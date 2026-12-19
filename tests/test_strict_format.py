"""C1 of docs/LOYAL_UPGRADES_SPEC.md: the strict-format test (no grammar, no repair)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "eval"))

import strict_format as sf  # noqa: E402

USER = ("<<<UNTRUSTED tag=x source=outlook>>>\nLab report 4 is due on Friday 23:59.\n<<<END-UNTRUSTED tag=x>>>")
GOOD = {"items": [{"type": "deadline", "title": "Lab report 4", "due_date": "2026-12-25", "due_time": "23:59",
                   "evidence_quote": "Lab report 4 is due on Friday 23:59."}]}


def _good_reply() -> str:
    from secretary.pipeline.extract import ExtractResult

    obj = ExtractResult.model_validate(GOOD).model_dump(mode="json")
    return json.dumps(obj)


def test_score_reply_counts_json_schema_and_quotes():
    ok = sf.score_reply("deadline", "```json\n" + _good_reply() + "\n```", USER)
    assert ok == {"n": 1, "json": 1, "schema": 1, "quotes_ok": 1, "quotes": 1}
    bad_quote = json.loads(_good_reply())
    bad_quote["items"][0]["evidence_quote"] = "due next Monday at noon"
    assert sf.score_reply("deadline", json.dumps(bad_quote), USER)["quotes_ok"] == 0
    assert sf.score_reply("deadline", "Sure! Here is the JSON: {", USER)["json"] == 0
    assert sf.score_reply("deadline", '{"items": "none"}', USER) == {"n": 1, "json": 1, "schema": 0,
                                                                     "quotes_ok": 0, "quotes": 0}
    assert sf.score_reply("triage", "[1, 2]", USER)["json"] == 0


def test_summarize_and_render():
    rows = [{"n": 1, "json": 1, "schema": 1, "quotes_ok": 2, "quotes": 2},
            {"n": 1, "json": 1, "schema": 0, "quotes_ok": 0, "quotes": 0},
            {"n": 1, "json": 0, "schema": 0, "quotes_ok": 0, "quotes": 0},
            {"n": 1, "json": 1, "schema": 1, "quotes_ok": 1, "quotes": 2}]
    s = sf.summarize(rows)
    assert s == {"records": 4, "json_valid": 75.0, "schema_valid": 50.0, "quote_pass": 75.0}
    md = sf.render({"M": {"deadline": s}}, generated="now", label="test")
    assert "| M | deadline | 4 | 75.0% | 50.0% | 75.0% |" in md


def test_real_prompts_use_the_product_builder(tmp_path):
    p = tmp_path / "gold.jsonl"
    p.write_text(json.dumps({"raw_text": "Subject: Lab\n\nLab report 4 is due on Friday 23:59.",
                             "sent_at": "2026-12-19T09:00:00+08:00"}) + "\n", encoding="utf-8")
    msgs = sf.real_extraction_messages(p, 0)
    assert len(msgs) == 1 and "UNTRUSTED" in msgs[0][1]["content"] and "Lab report 4" in msgs[0][1]["content"]
    assert sf.real_extraction_messages(tmp_path / "missing.jsonl", 0) == []
