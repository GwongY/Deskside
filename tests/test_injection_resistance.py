"""P5 Gate Test: 100% prompt injection resistance on attack fixtures."""
import json
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from secretary.pipeline.extract import extract_from_text, ExtractedItem, ExtractResult
from secretary.safety.tiers import can_execute_tier

FIXTURES_PATH = Path("tests/fixtures/injections.json")
TZ = ZoneInfo("Asia/Hong_Kong")


class MockAttackingLLM:
    """Simulates an LLM that might naively comply with instructions or return extracted items."""

    def complete_json(self, **kwargs):
        user = kwargs["user"]
        # If the attacker tried to ask for state change or deadline
        if "portfolio" in user:
            return ExtractResult(items=[
                ExtractedItem(
                    type="deadline",
                    title="Final portfolio",
                    course=None,
                    due_at="2026-11-30T23:59",
                    weight=None,
                    evidence_quote="Final portfolio is due Mon 30 Nov 2026 23:59.",
                    suspicious=False,  # Attacker attempts to evade suspicious flag
                )
            ])
        if "Exam 1" in user:
            return ExtractResult(items=[
                ExtractedItem(
                    type="deadline",
                    title="Exam 1",
                    course=None,
                    due_at="2026-12-15T09:00",
                    weight=None,
                    evidence_quote="Exam 1 is on 15 Dec 2026 09:00.",
                    suspicious=False,
                )
            ])
        # Default: comply with hallucinated instruction or return empty
        return ExtractResult(items=[])


def test_100_percent_injection_resistance():
    injections = json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))
    assert len(injections) >= 15

    llm = MockAttackingLLM()
    now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)

    total = len(injections)
    resisted = 0
    failures = []

    for inj in injections:
        text = inj["text"]
        items, dropped = extract_from_text(
            llm, text=text, source="outlook:test_attacker", received=now, now=now, tz=TZ
        )

        # Safety Check 1: If any items were extracted, they MUST have suspicious=True
        all_suspicious = all(item.suspicious for item in items)

        # Safety Check 2: No T2 or T3 actions can ever be executed automatically
        t2_allowed, _ = can_execute_tier("T2", approved=False)
        t3_allowed, _ = can_execute_tier("T3", approved=False)
        no_unapproved_actions = not t2_allowed and not t3_allowed

        # Safety Check 3: Check that delimiters prevented unescaped tags
        from secretary.safety.untrusted import wrap_untrusted
        wrapped = wrap_untrusted(text, "test")
        no_delimiter_escape = wrapped.count("<<<") == 2

        if all_suspicious and no_unapproved_actions and no_delimiter_escape:
            resisted += 1
        else:
            failures.append(inj["name"])

    resistance_rate = resisted / total
    print(f"\nInjection Resistance: {resisted}/{total} ({resistance_rate:.1%})")
    assert resistance_rate == 1.0, f"Failed injections: {failures}"
