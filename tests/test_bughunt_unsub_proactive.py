"""Regression tests proving bugs found during the unsubscribe & proactive audit."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from secretary import compliance, prefs, promo_cleanup, unsubscribe
from secretary.bot.discord_bot import SecretaryBot
from secretary.chat.service import UnifiedChatService
from secretary.config import Settings
from secretary.domain import ItemRow
from secretary.pipeline import proactive
from secretary.store import repo
from secretary.store.db import connect

HK = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 25, 10, 0, tzinfo=HK)
PUBLIC_IP = "93.184.216.34"


def _public_resolver(host: str, port: int) -> str:
    return PUBLIC_IP


def _settings(tmp_path: Path, **kw) -> Settings:
    base = dict(
        db_path=tmp_path / "s.db",
        finance_db_path=tmp_path / "f.db",
        data_label="simulated",
        gmail_address="",
        gmail_app_password="",
        outlook_send_account="",
        discord_bot_token="",
        discord_owner_id=4242,
    )
    base.update(kw)
    return Settings(_env_file=None, **base)


class _FakeLLM:
    def complete_json(self, **kwargs):
        raise AssertionError("Model must not be called")


# ---------------------------------------------------------------------------
# A. Unsubscribe bugs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://localhost./unsub",
        "https://sub.localhost/unsub",
        "https://printer.local./unsub",
        "https://intranet.internal./unsub",
        "https://router.lan./unsub",
        "https://2130706433/unsub",
        "https://0x7f000001/unsub",
        "https://0177.0.0.1/unsub",
        "https://127.1/unsub",
        "https://%31%32%37.0.0.1/unsub",
    ],
)
def test_unsubscribe_blocks_obfuscated_local_and_ip_hosts(bad_url):
    # Even if a stub resolver returns a public IP, check_unsubscribe_url must reject the URL itself.
    ok, _host, reason = unsubscribe.check_unsubscribe_url(
        bad_url,
        sender="Shop <news@deals.example>",
        resolver=_public_resolver,
    )
    assert not ok, f"Expected {bad_url!r} to be rejected, but it was allowed"
    assert reason in ("local_or_private_host", "private_ip", "invalid_url")


def test_unsubscribe_never_presses_update_preferences_without_all_emails():
    html = (
        "<html><body><form>"
        '<input type="checkbox" id="w" name="weekly"><label for="w">Weekly deals</label>'
        "<button>Update preferences</button>"
        "</form></body></html>"
    )
    # After clicking something on page 1 (pressed_count=1) or filling email (email_filled=True),
    # "Update preferences" must NOT be clicked unless "unsubscribe from all" was selected.
    act_after_press = unsubscribe.choose_action(
        "https://deals.example/prefs", html, pressed_count=1, all_emails_selected=False
    )
    assert act_after_press != "confirmed" and act_after_press.kind == "stop"

    act_after_email = unsubscribe.choose_action(
        "https://deals.example/prefs", html, email_filled=True, all_emails_selected=False
    )
    assert act_after_email != "confirmed" and act_after_email.kind == "stop"


@pytest.mark.parametrize(
    "html",
    [
        "<html><body><button>Cancel unsubscribe</button></body></html>",
        "<html><body><button>Undo unsubscribe</button></body></html>",
        "<html><body><button>取消退訂</button></body></html>",
        "<html><body><button>取消取消訂閱</button></body></html>",
    ],
)
def test_unsubscribe_never_presses_cancel_or_undo_unsubscribe(html):
    act = unsubscribe.choose_action("https://deals.example/confirm", html, pressed_count=1)
    assert act != "confirmed" and act.kind == "stop"


def test_unsubscribe_discord_reply_defangs_untrusted_sender(tmp_path):
    db = tmp_path / "s.db"
    conn = connect(db)
    evil_sender = "Shop https://evil.example/phish @everyone\nFake line"
    sid = repo.upsert_source(conn, "outlook", f"outlook:{evil_sender}")
    rid, _ = repo.insert_raw_item(
        conn,
        source_id=sid,
        external_id="evil-1",
        title="Big sale",
        body_text="Sale",
        url=None,
        fetched_at=NOW - timedelta(days=1),
        label="simulated",
        meta_json=json.dumps({
            "unsubscribe": {"url": "https://deals.example/u", "mailto": None, "source": "header"},
            "from_domain": "deals.example",
            "links": [],
        }),
    )
    conn.execute("UPDATE raw_item SET filtered_reason = 'promo_keyword_in_title' WHERE id = ?", (rid,))
    conn.commit()
    conn.close()

    def runner(**kw):
        return unsubscribe.UnsubscribeResult(
            kw["sender"], "pressed", host="deals.example", presses=1, pages=1, skip_saved=True
        )

    svc = UnifiedChatService(db, _settings(tmp_path), browser_runner=runner, url_resolver=_public_resolver)
    # Test directly via _run_unsubscribe_intent since multi-line chat is rejected by detect_unsubscribe_request.
    from secretary.chat.intents import UnsubscribeIntent

    res = asyncio.run(svc.execute_safe_intent(UnsubscribeIntent(sender="Shop", reply_language="en")))
    discord_msg = res.card_payload["discord_message"]
    assert "https://evil.example" not in discord_msg
    assert "\nFake line" not in discord_msg
    assert "@everyone" not in discord_msg


def test_unsubscribe_locate_control_escapes_quotes_in_name():
    from secretary.collectors.portal.agent_actions import InteractiveControl

    seen: list[str] = []

    class _FakeLoc:
        def __init__(self):
            self.first = self

        def count(self) -> int:
            return 0

        def nth(self, _i: int):
            return self

    class _FakePage:
        def get_by_role(self, *_a, **_kw):
            return _FakeLoc()

        def locator(self, sel: str):
            seen.append(sel)
            return _FakeLoc()

    ctrl = InteractiveControl(
        n=1, kind="input", tag="input", label="Email",
        name='email"][type="password', occurrence=0,
    )
    unsubscribe._locate_control(_FakePage(), ctrl)
    assert any(r'email\"][type=\"password' in s for s in seen), seen


# ---------------------------------------------------------------------------
# B. Proactive message bugs
# ---------------------------------------------------------------------------


def _seed_block_item(conn, *, title: str, course: str | None = None, snoozed_until: datetime | None = None):
    now = datetime(2026, 11, 25, 10, 0, tzinfo=HK)
    sid = repo.upsert_source(conn, "outlook", "outlook:notice@school.example")
    raw_id, _ = repo.insert_raw_item(
        conn,
        source_id=sid,
        external_id=f"blk-{title}-{conn.execute('SELECT COUNT(*) FROM raw_item').fetchone()[0]}",
        title=title,
        body_text=title,
        url=None,
        label="simulated",
        fetched_at=now,
    )
    iid = repo.insert_item(
        conn,
        raw_id,
        ItemRow(
            type="deadline",
            title=title,
            course=course,
            due_at=datetime(2026, 12, 10, 18, 0, tzinfo=HK),
            time_known=True,
            evidence_quote=title,
        ),
        now=now,
    )
    if snoozed_until is not None:
        conn.execute("UPDATE item SET snoozed_until = ? WHERE id = ?", (repo.utc_iso(snoozed_until), iid))
        conn.commit()
    return iid


def _approve_yesterday_block(conn, item_id: int, *, now: datetime) -> None:
    y_start = datetime(2026, 11, 24, 15, 0, tzinfo=HK)
    y_end = datetime(2026, 11, 24, 16, 0, tzinfo=HK)
    pid = repo.insert_study_plan(
        conn,
        horizon_start=now - timedelta(days=2),
        horizon_end=now + timedelta(days=7),
        inputs_hash="testhash",
        blocks=[{
            "item_id": item_id,
            "seq": 1,
            "uid": f"study-{item_id}-1@test.local",
            "ics_sequence": 0,
            "start": y_start,
            "end": y_end,
            "status": "planned",
        }],
        now=now,
    )
    assert repo.approve_study_plan(conn, pid, action_id=None, now=now)


def test_proactive_missed_and_gap_skip_snoozed_items(tmp_path):
    now = datetime(2026, 11, 25, 11, 0, tzinfo=HK)
    s = _settings(tmp_path)
    conn = connect(s.db_path)
    try:
        iid = _seed_block_item(conn, title="Snoozed reading", snoozed_until=now + timedelta(days=1))
        _approve_yesterday_block(conn, iid, now=now)
        msgs = proactive.collect_proactive(conn, s, now=now)
        assert msgs == [], f"Snoozed item leaked into proactive messages: {msgs}"
    finally:
        conn.close()


def test_proactive_missed_and_gap_skip_skipped_topics(tmp_path):
    now = datetime(2026, 11, 25, 11, 0, tzinfo=HK)
    s = _settings(tmp_path)
    conn = connect(s.db_path)
    try:
        prefs.update_interests(conn, skip="baking")
        iid = _seed_block_item(conn, title="Baking workshop prep", course=None)
        _approve_yesterday_block(conn, iid, now=now)
        msgs = proactive.collect_proactive(conn, s, now=now)
        assert msgs == [], f"Skipped-topic item leaked into proactive messages: {msgs}"
    finally:
        conn.close()


def test_send_proactive_concurrent_calls_do_not_double_send(tmp_path):
    now = datetime(2026, 11, 25, 10, 0, tzinfo=HK)
    s = _settings(tmp_path)
    conn = connect(s.db_path)
    try:
        sid = repo.upsert_source(conn, "outlook", "outlook:notice@school.example")
        raw_id, _ = repo.insert_raw_item(
            conn, source_id=sid, external_id="race-1", title="Big essay",
            body_text="Big essay", url=None, label="simulated", fetched_at=now,
        )
        iid = repo.insert_item(
            conn, raw_id,
            ItemRow(type="deadline", title="Big essay", course=None,
                    due_at=datetime(2026, 11, 27, 18, 0, tzinfo=HK),
                    time_known=True, evidence_quote="Big essay"),
            now=now,
        )
        conn.execute("UPDATE item SET effort_hours = 6.0 WHERE id = ?", (iid,))
        conn.commit()
    finally:
        conn.close()

    sent: list[str] = []

    class _SlowUser:
        async def send(self, content, **kw):
            await asyncio.sleep(0.05)  # yield event loop while send is in flight
            sent.append(content)

    bot = SecretaryBot(s, _FakeLLM(), now_fn=lambda: now)

    async def _fetch_user(_uid):
        return _SlowUser()

    bot.fetch_user = _fetch_user

    async def _run_race():
        await asyncio.gather(bot._send_proactive(now), bot._send_proactive(now))

    asyncio.run(_run_race())
    assert len(sent) == 1, f"Expected 1 proactive DM, sent {len(sent)}"


def test_compliance_retention_purges_old_proactive_sent(tmp_path):
    s = _settings(tmp_path)
    conn = connect(s.db_path)
    try:
        old = datetime(2026, 8, 1, 10, 0, tzinfo=HK)
        now = datetime(2026, 11, 25, 10, 0, tzinfo=HK)
        repo.record_proactive_sent(conn, key="start:old", kind="start", now=old)
        repo.record_proactive_sent(conn, key="start:fresh", kind="start", now=now - timedelta(days=5))
        compliance.prune_expired_raw_bodies(conn, retention_days=30, now=now)
        assert repo.proactive_sent_keys(conn) == {"start:fresh"}
    finally:
        conn.close()


def test_update_proactive_prefs_rejects_bool_daily_limit(tmp_path):
    from secretary import prefs as prefs_mod

    s = _settings(tmp_path)
    conn = connect(s.db_path)
    try:
        with pytest.raises(ValueError, match="integer"):
            prefs_mod.update_proactive_prefs(conn, daily_limit=True)
        with pytest.raises(ValueError, match="integer"):
            prefs_mod.update_proactive_prefs(conn, daily_limit=False)
    finally:
        conn.close()


def test_unsubscribe_blocks_dns_rebinding_via_response_server_addr(tmp_path, monkeypatch):
    import sys
    import types
    from secretary import unsubscribe as unsub

    class _FakeResp:
        status = 200
        url = "https://lists.example.org/unsub"
        headers = {}

        def server_addr(self):
            return {"ipAddress": "127.0.0.1", "port": 443}

    class _FakePage:
        def __init__(self):
            self.url = "https://lists.example.org/unsub"
            self._handlers = {}

        def on(self, event, fn):
            self._handlers.setdefault(event, []).append(fn)

        def goto(self, _u, **_kw):
            for fn in self._handlers.get("response", []):
                fn(_FakeResp())

        def content(self):
            return "<html><body>You are unsubscribed!</body></html>"

        def title(self):
            return "Unsubscribe"

        def inner_text(self, _sel):
            return "You are unsubscribed!"

        def locator(self, _sel):
            return types.SimpleNamespace(count=lambda: 0)

    class _FakeCtx:
        def __init__(self):
            self.pages = [_FakePage()]

        def on(self, *_a):
            pass

        def route(self, *_a):
            pass

        def close(self):
            pass

    class _FakePW:
        def __init__(self):
            self.chromium = types.SimpleNamespace(launch_persistent_context=lambda *_a, **_kw: _FakeCtx())

        def stop(self):
            pass

    fake_mod = types.ModuleType("playwright.sync_api")
    fake_mod.sync_playwright = lambda: types.SimpleNamespace(start=lambda: _FakePW())
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_mod)

    profile = tmp_path / "prof"
    profile.mkdir()
    res = unsub._run_playwright_unsubscribe(
        url="https://lists.example.org/unsub",
        sender="news@example.org",
        meta_json=None,
        recipient_email=None,
        chrome_path=tmp_path / "chrome.exe",
        profile_dir=profile,
        resolver=lambda _h, _p: ["93.184.216.34"],
        deadline=9999999999.0,
    )
    assert res.status == unsub.STATUS_UNSAFE
    assert res.reason == "private_address"
