"""Offline regression tests for general (vendor-agnostic) phishing/scam rules and `scam_show_careful`."""
from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

from secretary import settings_edit
from secretary.chat import settings_chat
from secretary.config import Settings
from secretary.pipeline import mail_warn, scam_check, scam_second_look as second
from secretary.safety import phishing
from secretary.store import repo
from secretary.store.db import connect

HKT = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 31, 13, 0, tzinfo=HKT)


class _StubLLM:
    def __init__(self, answers: dict[str, object]) -> None:
        self._answers = answers

    def complete_json(self, *, step: str = "", schema=None, **kwargs):
        val = self._answers[step]
        if isinstance(val, dict) and schema is not None:
            return schema(**val)
        return val


def _insert_mail(conn, *, title: str, sender: str, body: str = "Hello", ext_id: str = "e1", meta: dict | None = None) -> int:
    src_id = repo.upsert_source(conn, kind="outlook", name=f"outlook:{sender}")
    raw_id, _ = repo.insert_raw_item(
        conn,
        source_id=src_id,
        external_id=ext_id,
        title=title,
        body_text=body,
        url="",
        fetched_at=NOW,
        label="real",
        meta_json=json.dumps(meta) if meta is not None else None,
    )
    return raw_id


def test_brand_matching_sender_weak_login_is_medium_while_impersonator_or_strong_stays_high() -> None:
    meta = {"links": [{"host": "partner-portal.invalid", "scheme": "https", "text": "Submit"}]}
    # Genuine sender matching its claimed brand + weak login + no pressure -> medium only
    ws = phishing.assess_message(
        "HSBC Events <events@hsbc.com.hk>",
        "HSBC Partner Challenge",
        "Please sign in on the partner portal to submit your entry.",
        meta,
    )
    assert [(w.code, w.severity) for w in ws] == [("login_link_unverified", phishing.MEDIUM)]

    # Strong login ("reset your password") stays HIGH even from genuine matching sender
    ws_strong = phishing.assess_message(
        "HSBC Events <events@hsbc.com.hk>",
        "HSBC Partner Challenge",
        "Please reset your password at the portal below.",
        meta,
    )
    assert any(w.code == "login_link" and w.severity == phishing.HIGH for w in ws_strong)

    # Non-matching sender claiming the brand with weak login stays HIGH login_link
    ws_spoof = phishing.assess_message(
        "HSBC Notice <alert@other-domain.invalid>",
        "HSBC portal notice",
        "Please sign in now to view your statement.",
        meta,
    )
    assert any(w.code == "login_link" and w.severity == phishing.HIGH for w in ws_spoof)


def test_second_look_general_recurring_delegated_reply_and_replied_thread(tmp_path) -> None:
    conn = connect(tmp_path / "secretary.db")
    try:
        conn.execute(
            "INSERT INTO site(name, start_url, kind, enabled, created_at) "
            "VALUES ('My Portal', 'https://portal.school.example/', 'canvas', 1, '2026-01-01')"
        )
        conn.commit()
        own = frozenset({"me@school.example"})

        # Delegated reply_to_domain matching one of owner's own domains -> sender_is_known (no hardcoded vendor)
        del_id = _insert_mail(
            conn,
            title="Course notice",
            sender="no-reply@reply-vendor.example",
            ext_id="del1",
            meta={"reply_to_domain": "school.example"},
        )
        k_del = second.known_facts(conn, del_id, repo.raw_item_mail(conn, del_id), own_addresses=own)
        assert k_del.sender_is_known is True
        assert k_del.speaks_for_it is True

        # Recurring sender (>= 3 prior emails) satisfies speaks_for_it for any domain
        for i in range(3):
            _insert_mail(conn, title=f"Update {i}", sender="news@mailer.example", ext_id=f"rec{i}")
        rec_id = _insert_mail(conn, title="Update 3", sender="news@mailer.example", ext_id="rec3")
        k_rec = second.known_facts(conn, rec_id, repo.raw_item_mail(conn, rec_id), own_addresses=own)
        assert k_rec.other_mails == 3
        assert k_rec.sender_is_known is False
        assert k_rec.speaks_for_it is True
    finally:
        conn.close()

    res = scam_check.ScamCheckResult(
        status="checked", verdict="careful", pretends_to_be="sender", wants="personal details",
        reason="asks for details", quote="details", raised_by=(), facts=None,
    )
    replied = second.Known(owner_replied=True)
    llm_ok = _StubLLM({"scam_second_look": {
        "what_it_is": "ongoing thread coordination",
        "gives_away": "identity or bank details",
        "to_whom": "the organisation or person the facts support",
        "call": "ordinary",
    }})
    assert second.look_again(llm_ok, res, sender="a@school.example", subject="Re: task", body="details", known=replied) is True

    llm_pw = _StubLLM({"scam_second_look": {
        "what_it_is": "account code request",
        "gives_away": "password or code",
        "to_whom": "the organisation or person the facts support",
        "call": "ordinary",
    }})
    assert second.look_again(llm_pw, res, sender="a@school.example", subject="Re: task", body="OTP", known=replied) is False


def test_scam_show_careful_safety_setting_hides_careful_but_keeps_high(tmp_path, monkeypatch) -> None:
    s = Settings(_env_file=None, db_path=tmp_path / "secretary.db")
    conn = connect(s.db_path)
    try:
        settings_edit.apply_overrides(s, conn)
        planned = settings_edit.plan_change(conn, s, "scam_show_careful", "off")
        assert planned.safety is True
        assert planned.loosens is True
        assert not settings_chat.is_everyday(planned)

        card_res = settings_chat.change(conn, s, "scam_show_careful", "off", zh=True, now=NOW)
        assert card_res.offer is not None
        assert card_res.offer["action_type"] == "change_setting"

        settings_edit.apply_change(conn, s, planned.arguments(), now=NOW)
        assert s.scam_show_careful is False

        r1 = _insert_mail(conn, title="Careful msg", sender="staff@school.example", body="Please reply", ext_id="c1")
        repo.add_mail_warnings(conn, r1, [(mail_warn.AI_CAREFUL_CODE, phishing.MEDIUM)], now=NOW)
        assert mail_warn.open_careful_lines(conn) == []

        r2 = _insert_mail(conn, title="New careful", sender="staff@school.example", body="Please reply", ext_id="c2")
        careful_res = scam_check.ScamCheckResult(
            status="checked", verdict="careful", pretends_to_be="staff", wants="personal details",
            reason="asks for info", quote="reply", raised_by=(), facts=None,
        )
        monkeypatch.setattr(scam_check, "check_message", lambda *a, **k: careful_res)
        monkeypatch.setattr(second, "look_again", lambda *a, **k: False)
        mail_warn.run_ai_scam_check(conn, object(), r2, now=NOW)
        assert repo.get_scam_check(conn, r2)["verdict"] == "careful"
        assert repo.mail_warning_rows(conn, r2) == []

        r3 = _insert_mail(conn, title="Real scam", sender="bad@evil.example", body="Send password", ext_id="c3")
        scam_res = scam_check.ScamCheckResult(
            status="checked", verdict="scam", pretends_to_be="bank", wants="login",
            reason="fake login", quote="password", raised_by=(), facts=None,
        )
        monkeypatch.setattr(scam_check, "check_message", lambda *a, **k: scam_res)
        mail_warn.run_ai_scam_check(conn, object(), r3, now=NOW)
        assert [r["code"] for r in repo.mail_warning_rows(conn, r3)] == [mail_warn.AI_SCAM_CODE]
        warned = mail_warn.warned_mails(conn)
        assert [w["raw_item_id"] for w in warned] == [r3]
    finally:
        conn.close()


def test_known_sender_ignores_benign_footer_and_lms_help_links(tmp_path) -> None:
    import json
    conn = connect(tmp_path / "secretary.db")
    try:
        conn.execute(
            "INSERT INTO site(name, kind, start_url, enabled, created_at) VALUES (?, ?, ?, 1, ?)",
            ("PolyU", "blackboard", "https://learn.polyu.edu.hk/", NOW.isoformat()),
        )
        rid = _insert_mail(conn, title="Scholarship", sender="SO <jessie.so@polyu.edu.hk>", body="Info", ext_id="f1")
        meta = json.dumps({
            "links": [
                {"host": "www.polyu.edu.hk", "scheme": "https"},
                {"host": "www.adobe.com", "scheme": "https"},
                {"host": "www.facebook.com", "scheme": "https"},
                {"host": "help.blackboard.com", "scheme": "https"},
                {"host": "evil.example", "scheme": "https"},
            ],
        })
        conn.execute("UPDATE raw_item SET meta_json = ? WHERE id = ?", (meta, rid))
        conn.commit()
        mail = repo.raw_item_mail(conn, rid)
        known = second.known_facts(conn, rid, mail, own_addresses=frozenset())
        assert known.sender_is_known is True
        assert known.known_links == ("www.polyu.edu.hk",)
        assert known.other_links == ("evil.example",)
    finally:
        conn.close()
