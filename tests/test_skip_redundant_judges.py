"""Tests for skipping redundant micro-judges and caching repeated app_choice calls."""
from __future__ import annotations

from typing import Any

from secretary.agent_loop import app_choice, box_check
from secretary.agent_loop.box_check import BoxReview, BoxState


class _CountingLLM:
    def __init__(self, *, short_out: tuple[str, float] = ("READY", 0.99)) -> None:
        self.short_out = short_out
        self.json_calls = 0
        self.short_calls = 0

    def complete_json(self, **kw: Any) -> BoxReview:
        self.json_calls += 1
        return BoxReview()

    def short_reply(self, **kw: Any) -> tuple[str, float]:
        self.short_calls += 1
        return self.short_out


def test_box_check_skips_llm_when_all_boxes_hold_exact_owner_given_text() -> None:
    llm = _CountingLLM()
    boxes = [BoxState(n=1, label="Message", value="see you at 6", large=True, control_n=1, owners=False)]
    out = box_check.review_boxes(llm, 'Tell Joe on Pingo "see you at 6"', boxes)
    assert out.fixes == [] and out.missing == ""
    assert llm.json_calls == 0

    # Also skips when given_texts supplies the exact text (e.g. from sess.words_for_them)
    out2 = box_check.review_boxes(llm, "Tell Joe on Pingo see you at 6", boxes, given_texts=("see you at 6",))
    assert out2.fixes == [] and out2.missing == ""
    assert llm.json_calls == 0


def test_box_check_still_calls_llm_when_any_box_empty_or_composed() -> None:
    llm = _CountingLLM()
    # Empty box -> must run review_boxes
    boxes_empty = [
        BoxState(n=1, label="Subject", value="", large=False, control_n=1, owners=False),
        BoxState(n=2, label="Body", value="see you at 6", large=True, control_n=2, owners=False),
    ]
    box_check.review_boxes(llm, 'Email Ann "see you at 6"', boxes_empty)
    assert llm.json_calls == 1

    # AI-composed text not literally given -> must run review_boxes
    boxes_composed = [
        BoxState(n=1, label="Body", value="Hi Ann, just checking if the lift is fixed.", large=True, control_n=1, owners=False),
    ]
    box_check.review_boxes(llm, "Draft an email to Ann about the broken lift", boxes_composed)
    assert llm.json_calls == 2


def test_box_check_skips_llm_when_all_boxes_are_preexisting_owner_text() -> None:
    llm = _CountingLLM()
    boxes = [
        BoxState(n=1, label="Subject", value="Old draft", large=False, control_n=1, owners=True),
        BoxState(n=2, label="Body", value="My own notes", large=True, control_n=2, owners=True),
    ]
    out = box_check.review_boxes(llm, "Check my draft", boxes)
    assert out.fixes == [] and out.missing == ""
    assert llm.json_calls == 0


def test_app_choice_micro_judges_cache_per_llm_instance() -> None:
    llm1 = _CountingLLM(short_out=("BUSY", 0.95))
    llm2 = _CountingLLM(short_out=("READY", 0.95))

    assert app_choice.screen_state("send hi to buddy", ["New", "Stop response"], llm1) == "busy"
    assert app_choice.screen_state("send hi to buddy", ["New", "Stop response"], llm1) == "busy"
    assert llm1.short_calls == 1  # second identical call served from cache

    # Different llm instance is never polluted by llm1's cache
    assert app_choice.screen_state("send hi to buddy", ["New", "Stop response"], llm2) == "ready"
    assert llm2.short_calls == 1

    # wants_writing caches identical request on same llm
    llm3 = _CountingLLM(short_out=("text", 0.99))
    assert app_choice.wants_writing("tell Ann the bus time", llm3) is True
    assert app_choice.wants_writing("tell Ann the bus time", llm3) is True
    assert llm3.short_calls == 1

    # sending caches identical request on same llm
    llm4 = _CountingLLM(short_out=("send", 0.98))
    assert app_choice.sending("ask pingo: hello", "hello", llm4) == "send"
    assert app_choice.sending("ask pingo: hello", "hello", llm4) == "send"
    assert llm4.short_calls == 1
