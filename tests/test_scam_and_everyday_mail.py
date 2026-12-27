"""The scam check and everyday mail together: a scam's "bill" never reaches the Finance Vault, old mail is left alone."""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from secretary.collectors.base import FetchedPage
from secretary.config import Settings
from secretary.pipeline import triage
from secretary.pipeline.collect import ingest
from secretary.pipeline.extract import ExtractedItem, ExtractResult
from secretary.pipeline.scam_check import ScamJudgement
from secretary.store import finance_db, repo
from secretary.store.db import connect

NOW = datetime(2026, 12, 27, 10, 0, tzinfo=ZoneInfo("Asia/Hong_Kong"))
BODY = "Your electricity bill of HKD 580.40 is due on 2027-01-12. Pay now at the link below."


class _LLM:
    def __init__(self, verdict: str) -> None:
        self.verdict = verdict

    def complete_json(self, *, schema, **_kw):
        if schema is ScamJudgement:
            return ScamJudgement(pretends_to_be="CLP", wants="money", quote="Pay now at the link below.",
                                 reason="It asks for money.", verdict=self.verdict)
        if schema is triage.TriageDecision:
            return triage.TriageDecision(bucket="course_or_deadline", reason="a bill")
        return ExtractResult(items=[ExtractedItem(
            type="deadline", title="Pay CLP bill", due_at="2027-01-12", life_kind="bill", payee="CLP", amount=580.40, currency="HKD",
            evidence_quote="Your electricity bill of HKD 580.40 is due on 2027-01-12.")])


def _page(ext: str = "b1") -> FetchedPage:
    return FetchedPage(kind="outlook", source_name="outlook:billing@power.example", external_id=ext, title="Electricity bill",
                       body_text=BODY, url=None, received=NOW)


@pytest.mark.parametrize(("verdict", "bills", "held"), [("scam", 0, 1), ("no_signs", 1, 0)])
def test_only_an_honest_bill_goes_into_the_vault(tmp_path, monkeypatch, verdict, bills, held):
    monkeypatch.setenv("FINANCE_DB_PATH", str(tmp_path / "finance.db"))
    monkeypatch.setenv("FINANCE_DB_ENCRYPT", "0")
    monkeypatch.setenv("FINANCE_DB_DPAPI", "0")
    conn = connect(tmp_path / "s.db")
    ingest(conn, _LLM(verdict), Settings(db_path=tmp_path / "s.db", llm_triage=True, account_vaults=False), [_page()], now=NOW)
    assert conn.execute("SELECT suspicious FROM item").fetchone()[0] == held
    conn.close()
    vault = finance_db.connect(tmp_path / "finance.db")
    assert len(finance_db.list_bills(vault)) == bills
    vault.close()


def test_old_mail_is_not_judged_all_at_once(tmp_path):
    conn = connect(tmp_path / "s.db")
    sid = repo.upsert_source(conn, "outlook", "outlook:a@b.example")
    ids = [repo.insert_raw_item(conn, source_id=sid, external_id=str(d), title="Hello", body_text="Hi", url=None,
                                fetched_at=NOW - timedelta(days=d), label="simulated")[0] for d in (1, 30)]
    assert repo.unchecked_scam_raw_ids(conn, now=NOW) == [ids[0]]
    conn.close()
