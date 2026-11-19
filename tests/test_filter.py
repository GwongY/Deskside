"""Tests for promo and noise classifier, verifying P3 accuracy gate (>= 90%)."""
import json
from pathlib import Path
from secretary.pipeline.filter import classify_promo_noise

FIXTURES_PATH = Path("tests/fixtures/synthetic_emails.json")


def test_classify_clear_academic_and_promo():
    is_promo, reason = classify_promo_noise(
        title="Lab Report 2 is due Friday 23:59",
        text="Please submit your lab report on Blackboard.",
        sender="prof@polyu.edu.hk",
    )
    assert is_promo is False

    is_promo, reason = classify_promo_noise(
        title="Exclusive Credit Card 20% Discount Flash Sale",
        text="Enjoy discount with promo code. Click to unsubscribe.",
        sender="offers@bank.com",
    )
    assert is_promo is True


def test_promo_filter_accuracy_on_160_fixtures():
    data = json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))
    assert len(data) >= 150

    correct = 0
    failures = []

    for item in data:
        is_promo, reason = classify_promo_noise(
            title=item["title"],
            text=item["body"],
            sender=item.get("sender", ""),
        )
        expected = item["expected_promo"]
        if is_promo == expected:
            correct += 1
        else:
            failures.append({
                "id": item["id"],
                "title": item["title"],
                "expected": expected,
                "got": is_promo,
                "reason": reason,
            })

    total = len(data)
    accuracy = correct / total
    print(f"\nPromo Filter Accuracy: {correct}/{total} ({accuracy:.1%})")
    if failures:
        print(f"Failures ({len(failures)}):")
        for f in failures[:5]:
            print(f"  [{f['id']}] Expected {f['expected']}, got {f['got']} ({f['reason']}): {f['title']}")

    # Spec P3 gate requirement: >= 90% accuracy
    assert accuracy >= 0.90, f"Accuracy {accuracy:.1%} is below the 90% threshold"
