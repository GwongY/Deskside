"""Offline tests for Part 1 (bills stop getting lost): extraction, bank bills, dedupe, paid, scam guard."""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from secretary.agents.ports import PipelineCommitPort
from secretary.agents.state import AgentState, ExtractedCandidate, RawDocument, VerificationStatus, VerifiedItem
from secretary.config import Settings
from secretary.domain import BillDue, ItemRow
from secretary.pipeline import bills as bills_mod
from secretary.pipeline import extract as extract_mod
from secretary.store import finance_db, repo
from secretary.store.db import connect

HKT = ZoneInfo("Asia/Hong_Kong")


class _FakeExtractor:
    def __init__(self, items: list[ItemRow], llm=None) -> None:
        self.items_by_key = {
            (it.type, it.title.lower().strip(), it.due_date or ""): it for it in items
        }
        self.items_by_title = {(it.type, it.title.lower().strip()): it for it in items}
        self.dropped = 0
        self.llm = llm


class _FakeSameBillLLM:
    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.calls = 0

    def complete_json(self, **kwargs):
        self.calls += 1
        return bills_mod.SameBillAnswer(same=self.answer)  # type: ignore[arg-type]


def test_amount_in_text_drops_hallucinated_amount() -> None:
    text = "Your monthly phone bill of HK$188.00 is due on 2026-12-20."
    assert extract_mod._amount_in_text(188.0, text) is True
    assert extract_mod._amount_in_text(999.0, text) is False  # made up by AI -> dropped


def test_three_made_up_bills_clean_titles_no_amount_in_main_db(tmp_path) -> None:
    conn = connect(tmp_path / "secretary.db")
    fconn = finance_db.connect(":memory:")
    try:
        samples = [
            ("electricity", "CLP Power", "HK$420.50", "2026-12-15", "Your CLP Power electricity bill HK$420.50 is due 2026-12-15"),
            ("phone", "CSL Mobile", "HK$198.00", "2026-12-18", "CSL Mobile bill HK$198.00 payment due 2026-12-18"),
            ("water_zh", "水務署", "HK$120.00", "2026-12-22", "水務署水費單 HK$120.00 請於 2026年12月22日 前繳交"),
        ]
        for key, company, _amt, due, quote in samples:
            src_id = repo.upsert_source(conn, kind="outlook", name=f"outlook:{key}@example.com")
            now = datetime(2026, 12, 1, 9, 0, tzinfo=HKT)
            raw_id, _ = repo.insert_raw_item(
                conn, source_id=src_id, external_id=key, title=company, body_text=quote,
                url=None, fetched_at=now, label="simulated", received_at=now,
            )
            it = ItemRow(
                type="deadline",
                title=bills_mod.format_bill_title(company),
                evidence_quote=quote,
                due_at=datetime.fromisoformat(f"{due}T09:00:00+08:00"),
                time_known=False,
                due_date=due,
                life_kind="bill",
                bill_payee=company,
                bill_amount=100.0,
                bill_currency="HKD",
            )
            repo.insert_item(conn, raw_id, it, now=datetime(2026, 12, 1, 9, 0, tzinfo=HKT))
            finance_db.add_bills(fconn, key, [BillDue(biller=company, amount_hkd=100.0, due_date=due, evidence_quote=quote)])

        rows = conn.execute("SELECT title, life_kind FROM item").fetchall()
        assert len(rows) == 3
        for r in rows:
            assert r["life_kind"] == "bill"
            assert "HK$" not in r["title"]
            assert "420.50" not in r["title"]
            assert "198.00" not in r["title"]
            assert "120.00" not in r["title"]
    finally:
        conn.close()
        fconn.close()


def test_duplicate_bill_exact_join_and_ai_near_match(tmp_path) -> None:
    conn = connect(tmp_path / "secretary.db")
    try:
        now = datetime(2026, 12, 1, 9, 0, tzinfo=HKT)
        src_id = repo.upsert_source(conn, kind="outlook", name="outlook:clp@example.com")
        raw_id, _ = repo.insert_raw_item(conn, source_id=src_id, external_id="b1", title="CLP", body_text="", url=None, fetched_at=now, label="simulated", received_at=now)
        item_id = repo.insert_item(
            conn, raw_id,
            ItemRow(
                type="deadline", title="Pay CLP Power bill", evidence_quote="due 15 Dec",
                due_date="2026-12-15", due_at=datetime(2026, 12, 15, 9, 0, tzinfo=HKT), life_kind="bill",
            ),
            now=datetime(2026, 12, 1, 9, 0, tzinfo=HKT),
        )
        # Exact match joins by code (no AI call)
        llm_unused = _FakeSameBillLLM("no")
        assert bills_mod.find_duplicate_bill(
            conn, payee="CLP Power", title="Pay CLP Power bill", due_date="2026-12-15", llm=llm_unused
        ) == item_id
        assert llm_unused.calls == 0

        # Near match: AI says "yes" -> joins
        llm_yes = _FakeSameBillLLM("yes")
        assert bills_mod.find_duplicate_bill(
            conn, payee="CLP Power Hong Kong", title="Pay CLP Power Hong Kong bill", due_date="2026-12-15", llm=llm_yes
        ) == item_id
        assert llm_yes.calls == 1

        # Near match: AI says "unsure" -> keeps both (returns None)
        llm_unsure = _FakeSameBillLLM("unsure")
        assert bills_mod.find_duplicate_bill(
            conn, payee="CLP Power Hong Kong", title="Pay CLP Power Hong Kong bill", due_date="2026-12-15", llm=llm_unsure
        ) is None
        assert llm_unsure.calls == 1

        # Another date is another bill, without asking: a wrong "same" would lose a payment date
        assert bills_mod.find_duplicate_bill(
            conn, payee="CLP Power Hong Kong", title="Pay CLP Power Hong Kong bill", due_date="2026-12-17", llm=llm_yes
        ) is None
        assert llm_yes.calls == 1
        # A paid bill does not come back with a reminder mail
        repo.mark_done(conn, item_id, now=now)
        assert bills_mod.find_duplicate_bill(conn, payee="CLP Power", title="", due_date="2026-12-15") == item_id
    finally:
        conn.close()


def test_paid_bill_marks_done_only_when_unique_match_with_undo(tmp_path) -> None:
    conn = connect(tmp_path / "secretary.db")
    fconn = finance_db.connect(":memory:")
    try:
        now = datetime(2026, 12, 5, 9, 0, tzinfo=HKT)
        src_id = repo.upsert_source(conn, kind="outlook", name="outlook:phone@example.com")
        raw_id, _ = repo.insert_raw_item(conn, source_id=src_id, external_id="p1", title="Bill", body_text="", url=None, fetched_at=now, label="simulated", received_at=now)
        id1 = repo.insert_item(
            conn, raw_id,
            ItemRow(type="deadline", title="Pay CSL Mobile bill", evidence_quote="due 15 Dec",
                    due_date="2026-12-15", due_at=datetime(2026, 12, 15, 9, 0, tzinfo=HKT), life_kind="bill"),
            now=now,
        )
        finance_db.add_bills(fconn, "s1", [BillDue(biller="CSL Mobile", amount_hkd=198.0, due_date="2026-12-15", evidence_quote="q")])

        # Wrong amount -> nothing marked
        assert bills_mod.mark_paid_if_unique_match(conn, fconn, payee="CSL Mobile", amount=250.0, now=now) is None
        # Exact match -> marked done + undo recorded
        marked = bills_mod.mark_paid_if_unique_match(conn, fconn, payee="CSL Mobile", amount=198.0, now=now)
        assert marked == id1
        row = conn.execute("SELECT status FROM item WHERE id = ?", (id1,)).fetchone()
        assert row["status"] == "done"
        assert conn.execute("SELECT COUNT(*) FROM undo_entry WHERE kind = 'item_done'").fetchone()[0] == 1
    finally:
        conn.close()
        fconn.close()


def test_bank_bill_creates_clean_item_without_ai(tmp_path) -> None:
    conn = connect(tmp_path / "secretary.db")
    try:
        created = bills_mod.ensure_bank_bill_items(
            conn,
            [BillDue(biller="Example Bank Card", amount_hkd=1234.56, due_date="2026-12-28",
                     account_masked="****5678", evidence_quote="Statement HK$1,234.56 due 2026-12-28")],
            external_id="bank-1",
            sender="billing@hsbc.com.hk",
            received_at=datetime(2026, 12, 10, 9, 0, tzinfo=HKT),
        )
        assert len(created) == 1
        row = conn.execute("SELECT title, evidence_quote, life_kind, due_at FROM item WHERE id = ?", (created[0],)).fetchone()
        assert row["life_kind"] == "bill"
        assert row["title"] == "Pay Example Bank Card bill"
        assert "1234" not in row["title"]
        assert "1234" not in row["evidence_quote"]
        assert "5678" not in row["title"]
        assert "5678" not in row["evidence_quote"]
    finally:
        conn.close()


def test_scam_bill_never_becomes_bill_renewal_or_appointment(tmp_path) -> None:
    settings = Settings(db_path=tmp_path / "secretary.db")
    conn = connect(settings.db_path)
    try:
        now = datetime(2026, 12, 1, 9, 0, tzinfo=HKT)
        src_id = repo.upsert_source(conn, kind="outlook", name="outlook:scam@evil.example")
        raw_id, _ = repo.insert_raw_item(conn, source_id=src_id, external_id="scam1",
                                         title="Urgent bill", body_text="Pay now at https://evil.example/pay", url=None, fetched_at=now, label="simulated", received_at=now)
        # Record a HIGH mail warning
        repo.add_mail_warnings(conn, raw_id, [("phishing_link", "high")], now=datetime(2026, 12, 1, 9, 0, tzinfo=HKT))

        orig = ItemRow(
            type="deadline", title="Pay Fake Utility bill", evidence_quote="Pay now",
            due_date="2026-12-10", due_at=datetime(2026, 12, 10, 9, 0, tzinfo=HKT),
            life_kind="bill", bill_payee="Fake Utility", bill_amount=999.0, bill_currency="HKD",
        )
        extractor = _FakeExtractor([orig])
        from collections import defaultdict
        from types import SimpleNamespace
        stats = defaultdict(int)
        pers = SimpleNamespace(filtered_reason=None, filtered_detail=None, triaged_out=False)
        port = PipelineCommitPort(conn=conn, settings=settings, now=datetime(2026, 12, 1, 9, 0, tzinfo=HKT), personalization=pers, extractor=extractor, stats=stats)
        cand = ExtractedCandidate(
            type="deadline", title=orig.title, evidence_quote=orig.evidence_quote,
            course=None, due_at="2026-12-10T09:00:00+08:00", time_known=False,
            weight=None, confidence=0.9, suspicious=False,
            item_type="admin_action", is_mandatory=True, life_kind="bill",
        )
        state = AgentState(
            run_id="run-scam-1",
            doc=RawDocument(
                raw_item_id=raw_id, source_kind="outlook", external_id="scam1",
                sender="scam@evil.example",
                title="Urgent bill", body_text="Pay now at https://evil.example/pay",
                content_hash="scamhash1234", sent_at="2026-12-01T09:00:00+08:00",
            ),
            verified_items=[VerifiedItem(candidate=cand, status=VerificationStatus.VERIFIED)],
        )
        port.commit_run(state)
        row = conn.execute("SELECT life_kind FROM item WHERE raw_item_id = ?", (raw_id,)).fetchone()
        assert row["life_kind"] == "none"
    finally:
        conn.close()


def test_a_bank_mail_bill_reaches_the_list_and_a_payment_closes_it(tmp_path, monkeypatch) -> None:
    """The whole way: the mail reader's sink, the vault, the item, then a card alert for the same amount."""
    from types import SimpleNamespace

    from secretary.collectors import gmail
    from secretary.pipeline import finance

    conn = connect(tmp_path / "secretary.db")
    vault = tmp_path / "finance.db"
    real_connect = finance_db.connect
    monkeypatch.setattr(finance_db, "connect", lambda path=None: real_connect(vault))
    fconn = real_connect(vault)
    try:
        now = datetime(2026, 12, 1, 9, 0, tzinfo=HKT)
        page = SimpleNamespace(source_name="outlook:Bank <alerts@hsbc.com.hk>", title="Your bill", external_id="m1", received=now,
                               body_text="Payment due date: 2026-12-15\nStatement balance HK$198.00")
        gmail._default_finance_sink(page, conn)
        row = conn.execute("SELECT id, title, life_kind FROM item").fetchone()
        assert row is not None and row["life_kind"] == "bill" and "198" not in row["title"]

        payee = bills_mod.extract_payee_from_title(row["title"])
        old = bills_mod.mark_paid_if_unique_match(conn, fconn, payee=payee, amount=198.0, paid_on="2026-11-14", now=now)
        assert old is None  # last month's payment of the same amount
        doc = finance.finance_drop.ParsedDocument(sha256="s2", kind="email", status="parsed", text="", records=[
            finance.TransactionRecord(tx_date="2099-12-03", merchant=payee, amount_hkd=198.0, evidence_quote="paid 198")])
        finance.ingest_document(fconn, doc, main_conn=conn, now=now)
        assert conn.execute("SELECT status FROM item").fetchone()["status"] == "done"
    finally:
        conn.close()
        fconn.close()


def test_a_bill_without_a_company_keeps_its_own_title() -> None:
    assert bills_mod.clean_title("Pay the water bill HK$120.00 by 5 Jan") == "Pay the water bill by 5 Jan"


def test_bill_amount_shows_with_the_bill_and_never_when_unsure_or_locked(tmp_path, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from secretary.dashboard.app import create_dashboard_app
    from secretary.store import vault_lock

    now = datetime(2026, 12, 1, 9, 0, tzinfo=HKT)
    db, vault = tmp_path / "s.db", tmp_path / "f.db"
    conn, fconn = connect(db), finance_db.connect(vault)
    src = repo.upsert_source(conn, kind="gmail", name="gmail:x")
    for i, company in enumerate(("CLP Power", "Netflix", "CSL Mobile", "Towngas")):
        raw, _ = repo.insert_raw_item(conn, source_id=src, external_id=str(i), title=company, body_text="bill", url=None,
                                      fetched_at=now, label="simulated", received_at=now)
        repo.insert_item(conn, raw, ItemRow(
            type="deadline", title=bills_mod.format_bill_title(company), evidence_quote="bill",
            due_at=datetime(2026, 12, 15, 9, 0, tzinfo=HKT), time_known=False, due_date="2026-12-15", life_kind="bill"), now=now)
    for sha, biller, amount, due in (
        ("a", "CLP Power", 1420.5, "2026-12-15"), ("b", "Netflix (USD)", 15.99, "2026-12-15"),
        ("c", "CSL Mobile", 100.0, "2026-12-15"), ("d", "CSL Mobile", 200.0, "2026-12-15"),  # two amounts: say none
        ("e", "Towngas", 88.0, "2026-11-15"),  # last month's bill
    ):
        finance_db.add_bills(fconn, sha, [BillDue(biller=biller, amount_hkd=amount, due_date=due, evidence_quote="x")])
    conn.close()
    fconn.close()
    page = TestClient(create_dashboard_app(
        db, llm=None, settings=Settings(_env_file=None, db_path=db, finance_db_path=vault), now_fn=lambda: now))

    def amounts() -> dict[str, str | None]:
        return {b["title"]: b["amount"] for b in page.get("/api/life").json()["groups"]["bills"]}

    assert list(amounts().values()) == ["HK$1,420.50", "USD 15.99", None, None] or amounts() == {
        "Pay CLP Power bill": "HK$1,420.50", "Pay Netflix bill": "USD 15.99", "Pay CSL Mobile bill": None, "Pay Towngas bill": None}
    monkeypatch.setattr(vault_lock, "is_locked", lambda _d: True)
    assert set(amounts().values()) == {None}
