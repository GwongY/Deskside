"""Gmail (forwarded Outlook) collector over IMAP, with a fake server: never touches the network."""
from datetime import datetime, timezone
from email.message import EmailMessage

import pytest

from secretary.collectors.gmail import (
    TOKEN_BUDGET, TRUNCATED_MARK, collect_gmail_messages, estimate_tokens, fit_to_budget,
    parse_email_bytes,
)

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)


def make_mail(subject="PolyU Innovation Challenge 2026 Registration Open",
              body="The deadline to register is 30 Nov 2026 at 23:59.", html=None,
              msg_id="<abc123@polyu.edu.hk>", date="Thu, 19 Nov 2026 18:25:34 +0800") -> bytes:
    m = EmailMessage()
    m["Subject"] = subject
    m["From"] = "Innovation Office <innovation@polyu.edu.hk>"
    m["To"] = "student@connect.polyu.hk"
    if date:
        m["Date"] = date
    if msg_id:
        m["Message-ID"] = msg_id
    m.set_content(body)
    if html is not None:
        m.add_alternative(html, subtype="html")
    return m.as_bytes()


class FakeImap:
    def __init__(self, mails: dict[bytes, bytes], all_mail=True):
        self.mails = mails
        self.all_mail = all_mail
        self.calls: list[tuple] = []
        self.logged_out = False

    def __call__(self, host):
        self.host = host
        return self

    def login(self, user, password):
        self.calls.append(("login", user))
        return "OK", [b"logged in"]

    def list(self, *a):
        lines = [b'(\\HasNoChildren) "/" "INBOX"']
        if self.all_mail:
            lines.append(b'(\\All \\HasNoChildren) "/" "[Gmail]/All Mail"')
        return "OK", lines

    def select(self, mailbox="INBOX", readonly=False):
        self.calls.append(("select", mailbox, readonly))
        return "OK", [b"1"]

    def uid(self, command, *args):
        self.calls.append(("uid", command) + args)
        if command == "SEARCH":
            return "OK", [b" ".join(self.mails)]
        if command == "FETCH":
            uid = args[0]
            return "OK", [(b"1 (UID " + uid + b" BODY[] {99}", self.mails[uid]), b")"]
        raise AssertionError(command)

    def logout(self):
        self.logged_out = True
        return "BYE", []


def test_parse_plain_mail():
    page = parse_email_bytes(make_mail(), uid="7", now=NOW)
    assert page.kind == "outlook"
    assert "innovation@polyu.edu.hk" in page.source_name
    assert page.external_id.startswith("email_")
    assert page.title == "PolyU Innovation Challenge 2026 Registration Open"
    assert "30 Nov 2026 at 23:59" in page.body_text
    assert page.received.utcoffset().total_seconds() == 8 * 3600
    assert (page.received.month, page.received.day) == (11, 19)


def test_external_id_is_stable_and_falls_back_to_uid():
    a = parse_email_bytes(make_mail(), uid="1", now=NOW)
    b = parse_email_bytes(make_mail(), uid="2", now=NOW)
    assert a.external_id == b.external_id  # same Message-ID -> same item, whatever the UID
    c = parse_email_bytes(make_mail(msg_id=None), uid="3", now=NOW)
    d = parse_email_bytes(make_mail(msg_id=None), uid="4", now=NOW)
    assert c.external_id != d.external_id


def test_html_only_mail_is_cleaned():
    m = EmailMessage()
    m["Subject"] = "Quiz"
    m["Message-ID"] = "<h@x>"
    m.set_content("<p>Quiz 1 on <b>Monday</b>&nbsp;9:30</p><script>evil()</script>", subtype="html")
    page = parse_email_bytes(m.as_bytes(), uid="1", now=NOW)
    assert page.body_text == "Quiz 1 on Monday 9:30"
    assert page.received == NOW  # no Date header


def test_plain_part_preferred_over_html():
    page = parse_email_bytes(make_mail(body="plain text", html="<p>html text</p>"), uid="1", now=NOW)
    assert page.body_text == "plain text"


def test_chinese_mail_decodes():
    page = parse_email_bytes(make_mail(subject="誠邀出席理大校慶日升旗禮", body="截止日期：2026年11月30日"),
                             uid="1", now=NOW)
    assert page.title == "誠邀出席理大校慶日升旗禮"
    assert "2026年11月30日" in page.body_text


def test_long_body_is_cut_to_budget():
    assert fit_to_budget("short") == "short"
    long_en = "word " * 30000
    cut = fit_to_budget(long_en)
    assert cut.endswith(TRUNCATED_MARK)
    assert estimate_tokens(cut) <= TOKEN_BUDGET + estimate_tokens(TRUNCATED_MARK)
    cut_zh = fit_to_budget("理" * 9000)
    assert cut_zh.count("理") == TOKEN_BUDGET  # one CJK character is about one token


def test_collect_is_read_only_and_newest_first():
    fake = FakeImap({b"1": make_mail(subject="old", msg_id="<1@x>"),
                     b"2": make_mail(subject="mid", msg_id="<2@x>"),
                     b"3": make_mail(subject="new", msg_id="<3@x>")})
    pages = collect_gmail_messages(address="me@gmail.com", app_password="secret", query="newer_than:7d",
                                   max_results=2, now=NOW, imap_factory=fake)
    assert [p.title for p in pages] == ["new", "mid"]
    assert fake.host == "imap.gmail.com"
    assert ("select", '"[Gmail]/All Mail"', True) in fake.calls
    assert ("uid", "SEARCH", "X-GM-RAW", '"newer_than:7d"') in fake.calls
    fetches = [c for c in fake.calls if c[:2] == ("uid", "FETCH")]
    assert fetches and all(c[3] == "(BODY.PEEK[])" for c in fetches)  # PEEK: never marks mail read
    assert not any("secret" in str(c) for c in fake.calls)
    assert fake.logged_out


def test_collect_falls_back_to_inbox():
    fake = FakeImap({b"1": make_mail()}, all_mail=False)
    collect_gmail_messages(address="me@gmail.com", app_password="x", query="polyu", max_results=5,
                           now=NOW, imap_factory=fake)
    assert ("select", "INBOX", True) in fake.calls


def test_collect_logs_out_on_error():
    class Broken(FakeImap):
        def uid(self, command, *args):
            raise OSError("connection dropped")

    fake = Broken({})
    with pytest.raises(OSError):
        collect_gmail_messages(address="a", app_password="b", query="q", max_results=1, now=NOW,
                               imap_factory=fake)
    assert fake.logged_out


def test_non_ascii_query_refused():
    with pytest.raises(ValueError):
        collect_gmail_messages(address="a", app_password="b", query="理大", max_results=1, now=NOW,
                               imap_factory=FakeImap({}))
