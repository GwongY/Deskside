"""Outlook on the web reader (secretary/collectors/portal/outlook_web.py): only Outlook's read requests pass, each
message row opens the reading pane, and every message becomes an "outlook" page for the mail pipeline.

Offline: a fake Outlook page stands in for the browser."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest

from secretary.collectors.cdp import SessionExpired
from secretary.collectors.portal import outlook_web as ow
from secretary.collectors.portal.readonly import NavigationRefused, ReadOnlyPage, ReadOnlyViolation, decide_request
from secretary.collectors.sites import SiteRunReport

HKT = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 21, 18, 0, tzinfo=HKT)
SVC = "https://outlook.office.com/owa/service.svc"


# ---------------------------------------------------------------- the request rule

@pytest.mark.parametrize("url,headers,ok", [
    (SVC + "?action=FindItem&app=Mail", {"Action": "FindItem"}, True),
    (SVC + "?action=GetItem", {}, True),
    (SVC, {"action": "GetConversationItems"}, True),
    ("https://outlook.office.com/owa/0/service.svc?action=FindConversation", {}, True),
    ("https://outlook.office.com/owa/startupdata.ashx?app=Mail", {}, True),
    (SVC + "?action=CreateItem", {}, False),            # send / draft
    (SVC + "?action=UpdateItem", {}, False),            # mark read, flag
    (SVC + "?action=DeleteItem", {}, False),
    (SVC + "?action=MoveItem", {}, False),
    (SVC + "?action=SetUserConfiguration", {}, False),
    (SVC + "?action=SomethingNew", {}, False),          # unknown: fails closed
    (SVC + "?action=GetItem", {"Action": "UpdateItem"}, False),  # the two disagree
    (SVC, {}, False),                                   # no action named
    (SVC + "?action=GetItem&action=DeleteItem", {}, False),
    ("https://evil.example/owa/service.svc?action=GetItem", {}, False),
    ("http://outlook.office.com/owa/service.svc?action=GetItem", {}, False),
    ("https://outlook.office.com/owa/other.svc?action=GetItem", {}, False),
])
def test_only_named_read_actions_pass(url, headers, ok):
    assert ow.owa_read_post("POST", url, headers) is ok


def test_decide_request_lets_a_read_post_through_only_in_the_background_on_an_allowed_host():
    hosts = ("outlook.office.com",)
    assert decide_request("POST", SVC, is_navigation=False, allowed_hosts=hosts, read_post=True) == "continue"
    assert decide_request("POST", SVC, is_navigation=False, allowed_hosts=hosts) == "abort"
    assert decide_request("POST", SVC, is_navigation=True, allowed_hosts=hosts, read_post=True) == "abort"
    assert decide_request("POST", "https://evil.example/x", is_navigation=False, allowed_hosts=hosts,
                          read_post=True) == "abort"
    assert decide_request("DELETE", SVC, is_navigation=False, allowed_hosts=hosts, read_post=True) == "abort"


# ---------------------------------------------------------------- parsing

LIST_HTML = """<html><body><div role="listbox" aria-label="Message list">
<div role="option" data-convid="AAQkADAwATM0MDAAMS1hYmNkLTEyMzQAEAAx" aria-label="Unread Dr Chan Lab 3 report due Friday 26/12">
  <span>Dr Chan</span><span>Lab 3 report due</span></div>
<div role="option" data-convid="AAQkADAwATM0MDAAMS1hYmNkLTEyMzQAEAAy" aria-label="Campus Shop 50% off hoodies"></div>
<div role="option" data-convid="AAQkADAwATM0MDAAMS1hYmNkLTEyMzQAEAAy" aria-label="duplicate row"></div>
<div role="option" aria-label="no id: not a message row"></div>
<div style="display:none"><div role="option" data-convid="AAQkADAwATM0hidden00000" aria-label="hidden"></div></div>
</div></body></html>"""


def test_message_rows_reads_ids_and_labels_once():
    rows = ow.message_rows(LIST_HTML)
    assert [r["label"] for r in rows] == ["Unread Dr Chan Lab 3 report due Friday 26/12", "Campus Shop 50% off hoodies"]
    assert rows[0]["attr"] == "data-convid"


def pane_html(subject, sender, body):
    return (f'<div id="ReadingPaneContainerId"><h2 role="heading">{subject}</h2>'
            f'<span title="{sender}">Sender Name</span><div>21/12/2026 10:32</div><br/>'
            f'<div aria-label="Message body"><p>{body}</p><p><a href="https://learn.example.edu/lab3">Submit here</a></p>'
            f'<script>ignored()</script></div></div><div role="complementary">Ad</div>')


def test_reading_pane_gives_subject_sender_text_links_and_date():
    pane = ow.reading_pane("<html><body>" + pane_html("Lab 3 report", "chan@school.edu.hk", "Due 26/12 at 23:59.")
                           + "</body></html>")
    assert pane["subject"] == "Lab 3 report" and pane["sender"] == "chan@school.edu.hk"
    assert "Due 26/12 at 23:59." in pane["text"] and "ignored" not in pane["text"] and "Ad" not in pane["text"]
    page = ow.page_from_pane(pane, {"id": "AAQkADAwATM0x", "label": "x"}, now=NOW)
    assert page.kind == "outlook" and page.source_name == "outlook:chan@school.edu.hk"
    assert page.received == datetime(2026, 12, 21, 10, 32, tzinfo=HKT) and page.meta["received_estimated"] is False
    assert page.meta["from_domain"] == "school.edu.hk" and page.meta["links"][0]["host"] == "learn.example.edu"
    assert page.url is None and page.external_id.startswith("owa_")


def test_no_pane_is_none():
    assert ow.reading_pane("<html><body><p>nothing open</p></body></html>") is None


# ---------------------------------------------------------------- the reader on a fake Outlook

class _Req:
    def __init__(self, method, url, nav, headers=None):
        self.method, self.url, self._nav, self.headers = method, url, nav, headers or {}

    def is_navigation_request(self):
        return self._nav


class _Route:
    def __init__(self):
        self.result = None

    def continue_(self):
        self.result = "continue"

    def abort(self, *a):
        self.result = "abort"


class _Rows:
    def __init__(self, page, selector):
        self.page = page
        m = re.search(r'\[data-convid="([^"]+)"\]', selector)
        self.id = m.group(1) if m else ""

    def count(self):
        return len([r for r in ow.message_rows(LIST_HTML) if r["id"] == self.id])

    def click(self, timeout=0):
        self.page.open(self.id)


class _Frame:
    def __init__(self, page):
        self.page, self.url = page, page.url

    def locator(self, selector):
        return _Rows(self.page, selector)

    def content(self):
        return self.page.content()


class FakeOutlook:
    """Outlook's web app: the list arrives by a FindItem POST; opening a row sends GetItem (a read) and UpdateItem
    (mark as read); a send button would send CreateItem. Requests go through the page's route like a browser."""

    def __init__(self, signed_in=True):
        self.signed_in = signed_in
        self.url = "about:blank"
        self.handler = None
        self.log: list[tuple[str, str]] = []
        self.pane = ""
        self.marked_read: list[str] = []
        self.list_loaded = False

    def route(self, pattern, handler):
        self.handler = handler

    def on(self, *a):
        pass

    def _send(self, method, url, nav=False, action=""):
        r = _Route()
        self.handler(r, _Req(method, url, nav, {"Action": action} if action else {}))
        self.log.append((action or url, r.result))
        return r.result == "continue"

    def goto(self, url, **k):
        if not self._send("GET", url, nav=True):
            raise RuntimeError("aborted")
        if not self.signed_in:
            self._send("GET", "https://login.microsoftonline.com/common/oauth2", nav=True)
            raise RuntimeError("aborted")
        self.url = url
        self.list_loaded = self._send("POST", SVC + "?action=FindItem", action="FindItem")

    def open(self, conv):
        if self._send("POST", SVC + "?action=GetItem", action="GetItem"):
            subject = "Lab 3 report" if conv.endswith("x") else "50% off hoodies"
            self.pane = pane_html(subject, "chan@school.edu.hk", f"Body of {subject}.")
        if self._send("POST", SVC + "?action=UpdateItem", action="UpdateItem"):
            self.marked_read.append(conv)

    def content(self):
        return "<html><body>" + (LIST_HTML if self.list_loaded else "") + self.pane + "</body></html>"

    @property
    def frames(self):
        return [_Frame(self)]

    @property
    def main_frame(self):
        return _Frame(self)

    def wait_for_load_state(self, *a, **k):
        pass

    def close(self):
        pass


class _Ctx:
    def __init__(self, page):
        self.page = page

    def new_page(self):
        return self.page


class _Browser:
    def __init__(self, page):
        self.contexts = [_Ctx(page)]


def test_reader_reads_each_message_and_never_marks_one_read():
    fake = FakeOutlook()
    report = SiteRunReport(site_name="Outlook")
    pages = ow.collect_outlook_web(_Browser(fake), now=NOW, start_url="https://outlook.office.com/mail/",
                                   site_hosts=("outlook.office.com",), report=report)
    assert [p.title for p in pages] == ["Lab 3 report", "50% off hoodies"]
    assert all(p.kind == "outlook" for p in pages)
    assert fake.marked_read == []  # UpdateItem was aborted every time
    assert ("UpdateItem", "abort") in fake.log and ("GetItem", "continue") in fake.log
    assert report.counts["read_posts"] == 3 and report.counts["blocked_non_get"] == 2


def test_signed_out_outlook_raises_session_expired_and_types_nothing():
    fake = FakeOutlook(signed_in=False)
    with pytest.raises(SessionExpired):
        ow.collect_outlook_web(_Browser(fake), now=NOW, start_url="https://outlook.office.com/mail/",
                               site_hosts=("outlook.office.com",), signin_hosts=("login.microsoftonline.com",))


def test_other_readers_cannot_open_rows_or_post():
    fake = FakeOutlook()
    page = ReadOnlyPage(fake, allowed_hosts=("outlook.office.com",))
    with pytest.raises(ReadOnlyViolation):
        page.open_row("AAQkADAwATM0MDAAMS1hYmNkLTEyMzQAEAAx")
    page.goto("https://outlook.office.com/mail/")
    assert not fake.list_loaded  # without the Outlook rule its FindItem POST is aborted


def test_open_row_refuses_an_id_that_could_break_out_of_the_selector():
    page = ReadOnlyPage(FakeOutlook(), allowed_hosts=("outlook.office.com",), open_rows=True)
    with pytest.raises(NavigationRefused):
        page.open_row('x"] , [role=button')


# ---------------------------------------------------------------- adding Outlook as a site

def test_outlook_is_a_general_site_for_any_school():
    from secretary.chat.admin_intents import detect_admin_request
    from secretary.collectors import sites

    assert sites.detect_kind("https://outlook.office.com/mail/") == "outlook"
    assert detect_admin_request("add my Outlook").preset == "Outlook"
    assert detect_admin_request("add my HKU outlook").preset == "Outlook"
    p = sites.preset("Outlook")
    assert p["kind"] == "outlook" and "login.microsoftonline.com" in p["signin_hosts"]
    assert "outlook.office365.com" in p["allowed_hosts"]


def test_an_old_database_is_widened_to_take_outlook_sites_and_keeps_its_rows(tmp_path):
    """Databases from before 21 Dec refuse kind 'outlook' (a CHECK); connect() rebuilds the site table once."""
    import sqlite3

    from secretary.collectors import sites
    from secretary.store import repo
    from secretary.store.db import connect

    path = tmp_path / "old.db"
    conn = connect(path)
    conn.execute("DROP TABLE grade")
    conn.execute("DROP TABLE site")
    old = __import__("secretary.store.schema", fromlist=["SITE_DDL"]).SITE_DDL
    conn.executescript(old.replace(",'outlook'", ""))
    conn.execute("INSERT INTO site(name, start_url, kind, created_at) VALUES ('Canvas', 'https://c.example', "
                 "'canvas', '2026-01-01T00:00:00Z')")
    conn.execute("INSERT INTO grade(site_id, course_id, course_name, title, fetched_at) VALUES (1, 'C1', 'Course', "
                 "'Total', '2026-01-01T00:00:00Z')")
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO site(name, start_url, kind, created_at) VALUES ('O', 'https://o', 'outlook', 'x')")
    conn.close()
    conn = connect(path)
    p = sites.preset("Outlook")
    repo.add_site(conn, sites.new_site(name="Outlook", start_url=p["start_url"], kind="outlook"), now=NOW)
    assert [s.kind for s in repo.list_sites(conn)] == ["canvas", "outlook"]
    assert conn.execute("SELECT COUNT(*) FROM grade WHERE site_id = 1").fetchone()[0] == 1
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    connect(path).close()  # a second open changes nothing


def test_received_time_reads_outlooks_iso_header_seen_live():
    """Live Outlook (21 Dec) shows "Sun 2026-12-21 10:32" in the reading pane."""
    got, estimated = ow._received("Dr Chan\nSun 2026-12-20 09:05\nHello", NOW)
    assert got == datetime(2026, 12, 20, 9, 5, tzinfo=HKT) and estimated is False
    assert ow._received("no date here", NOW) == (NOW, True)


def test_pane_wait_rereads_until_the_new_message_with_its_sender_shows():
    """Live Outlook fills the reading pane after the row's click returns (21 Dec)."""
    shots = ["<div id='ReadingPaneContainerId'><p>old</p></div>",
             "<div id='ReadingPaneContainerId'><p>loading</p></div>",
             "<div id='ReadingPaneContainerId'><h2>New</h2><span title='a@b.edu'>A</span><p>body</p></div>"]

    class P:
        def content(self):
            return shots.pop(0) if len(shots) > 1 else shots[0]

    t = [0.0]
    pane = ow._wait_for_pane(P(), "old", clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s),
                             deadline=100.0)
    assert pane["sender"] == "a@b.edu" and pane["subject"] == "New"


def test_read_only_page_hands_playwright_plain_functions():
    """Playwright stores a mapping on the route handler; a bound method of ReadOnlyPage refused that and
    every live portal read failed at start (found on a live Agent Chrome, 21 Dec)."""
    got = {}

    class P(FakeOutlook):
        def route(self, pattern, handler):
            handler.__playwright_mark = 1  # what Playwright's handler mapping does, in effect
            got["route"] = handler

        def on(self, event, handler):
            handler.__playwright_mark = 1

    ReadOnlyPage(P(), allowed_hosts=("outlook.office.com",))
    assert callable(got["route"])
