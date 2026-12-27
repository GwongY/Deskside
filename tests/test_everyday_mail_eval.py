"""Offline validation of eval/everyday_mail/{dev,holdout}.jsonl and eval/everyday_mail.py."""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval import everyday_mail as em  # noqa: E402
from secretary.pipeline.extract import ExtractResult, ExtractedItem  # noqa: E402
from secretary.pipeline.triage import TriageDecision  # noqa: E402

REQUIRED_CATEGORIES = {
    "electricity_bill",
    "water_bill",
    "gas_bill",
    "phone_bill",
    "card_bill",
    "insurance_renewal",
    "licence_renewal",
    "passport_renewal",
    "subscription_renewal",
    "free_trial",
    "clinic_appointment",
    "hospital_appointment",
    "moved_appointment",
    "cancelled_appointment",
    "parcel_pickup",
    "parent_school_notice",
    "colleague_request",
    "student_coursework",
    "skip_sale",
    "skip_newsletter",
    "skip_last_chance",
    "skip_receipt",
}


def test_everyday_mail_splits_counts_and_disjointness() -> None:
    dev = em.load_rows("dev")
    holdout = em.load_rows("holdout")
    assert len(dev) == 80
    assert len(holdout) == 50

    assert all(r["split"] == "dev" for r in dev)
    assert all(r["split"] == "holdout" for r in holdout)

    # Zero overlap in senders, subjects, or bodies between dev and holdout
    assert not ({r["sender"] for r in dev} & {r["sender"] for r in holdout})
    assert not ({r["subject"] for r in dev} & {r["subject"] for r in holdout})
    assert not ({r["body"] for r in dev} & {r["body"] for r in holdout})

    for name, rows in (("dev", dev), ("holdout", holdout)):
        owners = Counter(r["owner_kind"] for r in rows)
        assert set(owners) == {"working", "family", "retired", "student"}, f"{name} owners: {owners}"
        langs = Counter(r["lang"] for r in rows)
        en_frac = langs["en"] / len(rows)
        assert 0.40 <= en_frac <= 0.60, f"{name} en_frac={en_frac}"
        cats = {r["expected"]["category"] for r in rows}
        assert REQUIRED_CATEGORIES.issubset(cats), f"{name} missing: {REQUIRED_CATEGORIES - cats}"


def test_everyday_mail_scoring_offline_counts_only() -> None:
    rows = em.load_rows("dev")[:4] + [r for r in em.load_rows("dev") if not r["expected"]["keep"]][:2]

    class FakeLLM:
        def __init__(self) -> None:
            self.by_subj = {r["subject"]: r for r in rows}

        def complete_json(self, *, system: str, user: str, schema, step: str, private: bool = True, max_tokens: int = 2000):  # noqa: ANN001
            matched = next(r for subj, r in self.by_subj.items() if subj in user)
            exp = matched["expected"]
            if schema is TriageDecision:
                return TriageDecision(
                    bucket="course_or_deadline" if exp["keep"] else "promo_or_fyi",
                    reason="action needed" if exp["keep"] else "promo or receipt",
                )
            quote = matched["body"].splitlines()[1]
            return ExtractResult(items=[
                ExtractedItem(
                    type="deadline",
                    title=exp["title_words"][0] + " item",
                    due_at=exp["due_date"],
                    due_date=exp["due_date"],
                    due_time=exp["due_time"],
                    time_known=exp["due_time"] is not None,
                    evidence_quote=quote,
                )
            ])

    res = em.evaluate_split(FakeLLM(), rows, split_name="dev")
    assert res["action_kept"] == 4
    assert res["action_total"] == 4
    assert res["skip_skipped"] == 2
    assert res["skip_total"] == 2
    assert res["date_exact"] == 4
    assert res["invented_dates"] == 0
    line = em.format_summary(res)
    assert "[Simulated]" in line
    for r in rows:
        assert r["subject"] not in line
        assert r["sender"] not in line
