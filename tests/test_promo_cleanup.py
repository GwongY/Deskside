"""B1 of docs/LOYAL_UPGRADES_SPEC.md: the promo cleanup card."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from secretary import lessons, prefs, promo_cleanup
from secretary.collectors.gmail import parse_email_bytes
from secretary.store import repo
from secretary.store.db import connect

NOW = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)


def _mail(conn, sender: str, title: str, *, skipped: bool, meta: dict | None = None, days_ago: int = 1, n: int = 0):
    sid = repo.upsert_source(conn, "outlook", f"outlook:{sender}")
    rid, _ = repo.insert_raw_item(conn, source_id=sid, external_id=f"{sender}-{title}-{n}", title=title,
                                  body_text=f"{title} body", url=None, fetched_at=NOW - timedelta(days=days_ago),
                                  label="simulated", meta_json=json.dumps(meta) if meta else None)
    if skipped:
        conn.execute("UPDATE raw_item SET filtered_reason = 'promo_keyword_in_title' WHERE id = ?", (rid,))
    conn.commit()
    return rid


def _db(tmp_path):
    return connect(tmp_path / "s.db")


def test_lists_promo_senders_with_their_unsubscribe_options(tmp_path):
    conn = _db(tmp_path)
    shop = "Bubble Tea Club <news@shop.example>"
    unsub = {"unsubscribe": {"url": "https://shop.example/unsub?id=1", "mailto": None, "source": "header"},
             "from_domain": "shop.example", "links": []}
    for i in range(3):
        _mail(conn, shop, f"Winter sale {i}", skipped=True, meta=unsub, n=i)
    _mail(conn, "Dr Chan <chan@example.edu>", "Lab report due", skipped=False)
    _mail(conn, "Old Promo <old@x.example>", "Old sale", skipped=True, days_ago=60)
    senders = promo_cleanup.list_promo_senders(conn, now=NOW)
    assert [p.sender for p in senders] == [shop]
    p = senders[0]
    assert (p.count, p.skipped, p.rule, p.can_skip) == (3, 3, None, True)
    assert p.unsubscribe_url == "https://shop.example/unsub?id=1" and p.unsubscribe_host == "shop.example"


def test_keep_and_unsubscribe_write_sender_lessons(tmp_path):
    conn = _db(tmp_path)
    shop = "Bubble Tea Club <news@shop.example>"
    _mail(conn, shop, "Winter sale", skipped=True,
          meta={"unsubscribe": {"url": None, "mailto": "leave@shop.example", "source": "header"}})
    r = promo_cleanup.apply(conn, shop, "unsubscribe", now=NOW)
    assert r["ok"] and "leave@shop.example" in r["message"]
    assert prefs.sender_key(shop) in prefs.load_interests(conn).skip_senders
    assert [row["kind"] for row in lessons.list_lessons(conn)] == ["skip_sender"]
    r = promo_cleanup.apply(conn, shop, "keep", now=NOW)
    assert r["ok"]
    cur = prefs.load_interests(conn)
    assert prefs.sender_key(shop) in cur.keep_senders and prefs.sender_key(shop) not in cur.skip_senders
    assert [row["kind"] for row in lessons.list_lessons(conn)] == ["keep_sender"]
    assert promo_cleanup.apply(conn, shop, "clear", now=NOW)["ok"]
    assert lessons.list_lessons(conn) == []


def test_never_hides_a_sender_who_sent_course_mail(tmp_path):
    conn = _db(tmp_path)
    office = "Faculty Office <fo@example.edu>"
    _mail(conn, office, "Career fair this Friday", skipped=True)
    _mail(conn, office, "ABCT2326 timetable change", skipped=False, n=1)
    (p,) = promo_cleanup.list_promo_senders(conn, now=NOW)
    assert not p.can_skip
    assert not promo_cleanup.apply(conn, office, "unsubscribe", now=NOW)["ok"]


def test_only_listed_senders_can_be_changed(tmp_path):
    conn = _db(tmp_path)
    assert not promo_cleanup.apply(conn, "anyone@example.com", "unsubscribe", now=NOW)["ok"]


def test_unsafe_unsubscribe_link_is_not_offered(tmp_path):
    conn = _db(tmp_path)
    shop = "PolyU Library <library@polyu.edu.hk>"
    meta = {"unsubscribe": {"url": "https://polyu-edu-hk.login-verify.example/unsub", "mailto": None,
                            "source": "body"}, "from_domain": "polyu.edu.hk", "links": []}
    _mail(conn, shop, "Newsletter", skipped=True, meta=meta)
    (p,) = promo_cleanup.list_promo_senders(conn, now=NOW)
    assert p.unsubscribe_url is None or not p.link_warning  # never both a warning and a link
    if p.link_warning:
        assert p.unsubscribe_host is None


def test_gmail_reads_list_unsubscribe_and_body_links():
    msg = EmailMessage()
    msg["From"] = "Shop <news@shop.example>"
    msg["Subject"] = "Sale"
    msg["Date"] = "Sat, 19 Dec 2026 10:00:00 +0800"
    msg["List-Unsubscribe"] = "<mailto:leave@shop.example?subject=unsub>, <https://shop.example/u/1>"
    msg.set_content("Sale now on")
    msg.add_alternative('<p>Sale</p><a href="https://shop.example/prefs">Unsubscribe</a>', subtype="html")
    meta = parse_email_bytes(msg.as_bytes(), uid="1", now=NOW).meta
    assert meta["unsubscribe"] == {"url": "https://shop.example/u/1", "mailto": "leave@shop.example",
                                   "source": "header"}
    msg2 = EmailMessage()
    msg2["From"] = "Club <club@x.example>"
    msg2["Subject"] = "News"
    msg2.set_content("News")
    msg2.add_alternative('<a href="https://x.example/leave">取消訂閱</a>', subtype="html")
    assert parse_email_bytes(msg2.as_bytes(), uid="2", now=NOW).meta["unsubscribe"]["source"] == "body"


def test_weekly_summary_lists_only_undecided_senders_of_this_week(tmp_path):
    conn = _db(tmp_path)
    assert promo_cleanup.weekly_summary(conn, now=NOW) is None
    for i in range(3):
        _mail(conn, "deals@shop.example", "Secret sale", skipped=True, n=i)
    _mail(conn, "old@shop.example", "Old", skipped=True, days_ago=12)
    _mail(conn, "kept@club.example", "Club", skipped=True)
    assert promo_cleanup.apply(conn, "kept@club.example", "keep", now=NOW)["ok"]
    text = promo_cleanup.weekly_summary(conn, now=NOW)
    assert "3 mails from 1 sender" in text and "shop.example: 3" in text
    assert "Secret sale" not in text and "old@" not in text and "club" not in text
    assert "@shop" not in text  # no ping
    small = promo_cleanup.weekly_summary(conn, now=NOW, minimal=True)
    assert "3 mails from 1 sender" in small and "shop" not in small


def test_weekly_summary_caps_the_names(tmp_path):
    conn = _db(tmp_path)
    for i in range(12):
        _mail(conn, f"s{i}@shop.example", "Sale", skipped=True)
    text = promo_cleanup.weekly_summary(conn, now=NOW)
    assert text.count("shop.example") == promo_cleanup.WEEKLY_SENDERS and "and 4 more" in text


def test_bot_sends_it_once_with_the_weekly_review(tmp_path):
    import asyncio
    from datetime import timedelta as td
    from zoneinfo import ZoneInfo

    from test_discord_nl import FakeLLM, OWNER

    from secretary.bot.discord_bot import SecretaryBot
    from secretary.config import Settings

    sunday = datetime(2026, 12, 20, 20, 5, tzinfo=ZoneInfo("Asia/Hong_Kong"))
    s = Settings(_env_file=None, db_path=tmp_path / "s.db", data_label="simulated", discord_owner_id=OWNER)
    conn = _db(tmp_path)
    _mail(conn, "deals@shop.example", "Sale", skipped=True)
    conn.close()
    clock = {"now": sunday - td(minutes=20)}
    sent: list[str] = []

    async def go():
        bot = SecretaryBot(s, FakeLLM(), now_fn=lambda: clock["now"])

        async def dm(text, view=None):
            sent.append(text)

        bot._dm_owner = dm
        await bot._digest_tick()
        early = [t for t in sent if "Promo mail" in t]
        clock["now"] = sunday
        await bot._digest_tick()
        await bot._digest_tick()
        return early

    assert asyncio.run(go()) == []
    assert len([t for t in sent if "Promo mail" in t]) == 1
    assert len([t for t in sent if "Weekly Review" in t]) == 1
