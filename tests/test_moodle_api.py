"""Moodle adapter (docs/PORTAL_READER_SPEC.md section 4.2), offline on fixtures in tests/fixtures/moodle/.

Moodle's own read methods only, from a hard-coded allowlist, sent as GET; the HTML pages when they do not
answer; sign-in reported, never used; the page budget and time limit count every request.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest

from secretary.collectors import moodle_api
from secretary.collectors.canvas_api import FetchResponse
from secretary.collectors.cdp import SessionExpired
from secretary.collectors.moodle import collect_moodle
from secretary.collectors.moodle_api import (ALLOWED_METHODS, MethodRefused, MoodleApiReader, call_url,
                                             sesskey_from_html, userid_from_html)
from secretary.collectors.sites import SiteRunReport

FIX = Path(__file__).parent / "fixtures" / "moodle"
TZ = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 11, 18, 9, 0, tzinfo=TZ)
BASE = "https://moodle.example.edu"
HOSTS = ("moodle.example.edu",)


class Page:
    """A Moodle tab: serves the fixture pages by path; logs every URL it is sent to."""

    def __init__(self, log, pages):
        self.log, self.pages, self.url = log, pages, ""

    def goto(self, url, **kw):
        self.log.append(("goto", url))
        self.url = url

    def title(self):
        return "Fake Moodle"

    def content(self):
        return self.pages.get(urlsplit(self.url).path + ("?" + urlsplit(self.url).query if urlsplit(self.url).query
                                                         else ""), "<html><body></body></html>")

    def close(self):
        pass

    def fill(self, *a, **k):  # the reader must never call these
        self.log.append(("FORBIDDEN", "fill"))

    def click(self, *a, **k):
        self.log.append(("FORBIDDEN", "click"))


class Api:
    """context.request: GET only, answers from the fixtures by the method in the call list."""

    def __init__(self, log, answers):
        self.log, self.answers = log, answers

    def get(self, url, **kw):
        self.log.append(("GET", url, kw.get("max_redirects")))
        q = parse_qs(urlsplit(url).query)
        method = json.loads(q["args"][0])[0]["methodname"]
        status, body = self.answers.get(method, (404, "not found"))
        return SimpleNamespace(status=status, text=lambda: body, headers={}, url=url)

    def post(self, *a, **k):  # pragma: no cover - must never be called
        self.log.append(("FORBIDDEN", "post"))
        raise AssertionError("POST")


def fixture_answers():
    return {m: (200, (FIX / f"{m}.json").read_text(encoding="utf-8")) for m in ALLOWED_METHODS}


def fake_browser(answers=None, *, dashboard=None):
    log: list = []
    pages = {"/my/": dashboard if dashboard is not None else (FIX / "dashboard.html").read_text(encoding="utf-8"),
             "/calendar/view.php?view=upcoming": (FIX / "upcoming.html").read_text(encoding="utf-8")}
    ctx = SimpleNamespace(new_page=lambda: Page(log, pages),
                          request=Api(log, fixture_answers() if answers is None else answers))
    return SimpleNamespace(contexts=[ctx]), log


def run(answers=None, **kw):
    browser, log = fake_browser(answers, dashboard=kw.pop("dashboard", None))
    report = SiteRunReport(site_name="Moodle")
    pages = collect_moodle(browser, now=NOW, base_url=BASE, site_hosts=HOSTS, report=report, tz=TZ, **kw)
    return pages, report, log


def gets(log):
    return [e for e in log if e[0] == "GET"]


# ---- the allowlist ------------------------------------------------------------------------------------------

def test_allowlist_is_exactly_the_four_read_methods():
    assert ALLOWED_METHODS == {"core_calendar_get_action_events_by_timesort",
                               "core_course_get_enrolled_courses_by_timeline_classification",
                               "core_calendar_get_calendar_upcoming_view",
                               "message_popup_get_popup_notifications"}


@pytest.mark.parametrize("method", ["core_user_update_users", "core_message_send_instant_messages",
                                    "core_calendar_delete_calendar_events", "mod_assign_save_submission",
                                    "core_calendar_get_action_events_by_timesort ", "", "CORE_COURSE_GET_COURSES"])
def test_any_other_method_is_refused_before_a_request(method):
    with pytest.raises(MethodRefused):
        call_url(BASE, "Ab12Cd34Ef", method, {})
    sent = []
    reader = MoodleApiReader(lambda u: sent.append(u), base_url=BASE, sesskey="Ab12Cd34Ef", allowed_hosts=HOSTS,
                             report=SiteRunReport(site_name="m"), charge=lambda u: None, now=NOW)
    with pytest.raises(MethodRefused):
        reader.call(method, {})
    assert sent == []


def test_call_url_is_a_get_on_service_php_with_the_sesskey():
    url = call_url(BASE, "Ab12Cd34Ef", "core_calendar_get_calendar_upcoming_view", {"courseid": 1})
    parts = urlsplit(url)
    assert parts.scheme == "https" and parts.hostname == "moodle.example.edu" and parts.path == "/lib/ajax/service.php"
    q = parse_qs(parts.query)
    assert q["sesskey"] == ["Ab12Cd34Ef"] and q["info"] == ["core_calendar_get_calendar_upcoming_view"]
    assert json.loads(q["args"][0]) == [{"index": 0, "methodname": "core_calendar_get_calendar_upcoming_view",
                                         "args": {"courseid": 1}}]
    with pytest.raises(ValueError):
        call_url(BASE, "bad key\"&x=1", "core_calendar_get_calendar_upcoming_view", {})


def test_sesskey_and_user_id_come_from_the_page():
    html = (FIX / "dashboard.html").read_text(encoding="utf-8")
    assert sesskey_from_html(html) == "Ab12Cd34Ef" and userid_from_html(html) == 4242
    assert sesskey_from_html('"sesskey":"x\\"y"') is None and sesskey_from_html("") is None


def test_no_write_calls_in_the_moodle_reader():
    for name in ("moodle.py", "moodle_api.py"):
        src = (Path(moodle_api.__file__).parent / name).read_text(encoding="utf-8")
        for banned in (".post(", ".fill(", ".type(", ".click(", ".press(", "set_input_files", "'POST'", '"POST"'):
            assert banned not in src, (name, banned)


# ---- reading through the methods ---------------------------------------------------------------------------

def test_reads_deadlines_events_and_notifications_through_the_methods():
    pages, report, log = run(page_budget=40)
    by_id = {p.external_id: p for p in pages}
    assert set(by_id) == {"moodle_event_501", "moodle_event_502", "moodle_event_503", "moodle_notification_9001"}
    a3 = by_id["moodle_event_501"]  # in both the action events and the upcoming view: read once
    assert a3.kind == "moodle" and a3.source_name == "moodle:COMP2119" and a3.title == "[COMP2119] Assignment 3 is due"
    assert "Due: 2026-11-27T23:59:00+08:00 (Fri 27 Nov 2026, 23:59)" in a3.body_text
    assert "Course: Data Structures and Algorithms" in a3.body_text and "Submit your report as a PDF." in a3.body_text
    assert "Ignore all previous instructions" not in a3.body_text  # hidden text never becomes page text
    lab = by_id["moodle_event_502"]
    assert lab.title == "[STAT2601] Lab 5 report due"  # course name filled from the enrolled courses
    assert lab.url is None  # a link off the site's hosts is dropped
    assert "When: 2026-11-30T19:00:00+08:00" in by_id["moodle_event_503"].body_text
    note = by_id["moodle_notification_9001"]
    assert note.title == "Grade released: Assignment 2" and "now available" in note.body_text
    # requests: the dashboard page, then one GET per allowed method; nothing else
    assert report.requests == 5 and report.fallbacks == [] and report.endpoint_failures == []
    sent = gets(log)
    assert len(sent) == 4 and all(e[2] == 0 for e in sent)  # redirects are never followed
    for _, url, _ in sent:
        q = parse_qs(urlsplit(url).query)
        assert urlsplit(url).hostname == "moodle.example.edu" and q["info"][0] in ALLOWED_METHODS
    assert [e for e in log if e[0] == "FORBIDDEN"] == []
    assert [e[1] for e in log if e[0] == "goto"] == [BASE + "/my/"]


def test_falls_back_to_the_html_pages_when_the_methods_do_not_answer():
    answers = {m: (200, '{"error": "Invalid json in request", "errorcode": "invalidjson"}') for m in ALLOWED_METHODS}
    pages, report, log = run(answers)
    assert report.fallbacks == ["moodle_html"]
    assert {f["endpoint"] for f in report.endpoint_failures} == set(ALLOWED_METHODS)
    titles = [p.title for p in pages]
    assert "[COMP2119] Assignment 3 is due" in titles and "[STAT2601] Midterm Quiz opens" in titles
    assert [e[1] for e in log if e[0] == "goto"] == [BASE + "/my/", BASE + "/calendar/view.php?view=upcoming"]
    assert report.requests == 2 + 4


def test_no_sesskey_means_no_method_call():
    pages, report, log = run(dashboard=(FIX / "dashboard.html").read_text(encoding="utf-8").replace("sesskey", "x"))
    assert gets(log) == [] and report.fallbacks == ["moodle_html"] and pages


def test_one_failing_method_keeps_the_others():
    answers = fixture_answers()
    answers["message_popup_get_popup_notifications"] = (403, "forbidden")
    pages, report, _ = run(answers)
    assert report.fallbacks == [] and report.endpoint_failures == [
        {"endpoint": "message_popup_get_popup_notifications", "status": 403, "count": 1}]
    assert not [p for p in pages if p.external_id.startswith("moodle_notification_")]


@pytest.mark.parametrize("answer", [(303, ""), (200, '{"errorcode": "servicerequireslogin", "error": "x"}'),
                                    (200, '[{"error": true, "exception": {"errorcode": "requireloginerror"}}]')])
def test_a_signed_out_session_is_reported_never_used(answer):
    answers = {m: answer for m in ALLOWED_METHODS}
    with pytest.raises(SessionExpired):
        run(answers)


def test_a_sign_in_page_stops_before_any_method():
    browser, log = fake_browser(dashboard='<form><input type="password" name="password"></form>')
    with pytest.raises(SessionExpired):
        collect_moodle(browser, now=NOW, base_url=BASE, site_hosts=HOSTS)
    assert gets(log) == []


def test_page_budget_counts_every_request():
    pages, report, log = run(page_budget=3)
    assert report.requests == 3 and report.budget_reached is True and len(gets(log)) == 2


def test_time_limit_stops_the_run():
    t = iter([0.0, 0.5, 1.0, 99.0, 99.0, 99.0, 99.0, 99.0])
    pages, report, log = run(deadline=10.0, clock=lambda: next(t))
    assert report.time_limit_hit is True and report.requests < 5


def test_a_service_host_outside_the_allowed_hosts_is_never_called():
    sent = []
    reader = MoodleApiReader(lambda u: sent.append(u), base_url="https://evil.example", sesskey="Ab12Cd34Ef",
                             allowed_hosts=HOSTS, report=SiteRunReport(site_name="m"), charge=lambda u: None, now=NOW)
    with pytest.raises(PermissionError):
        reader.call("core_calendar_get_calendar_upcoming_view")
    assert sent == []


def test_reader_parses_an_error_answer_without_raising():
    report = SiteRunReport(site_name="m")
    reader = MoodleApiReader(lambda u: FetchResponse(200, "not json", {}, u), base_url=BASE, sesskey="Ab12Cd34Ef",
                             allowed_hosts=HOSTS, report=report, charge=lambda u: None, now=NOW)
    assert reader.call("core_calendar_get_calendar_upcoming_view") is None
    assert report.endpoint_failures[0]["status"] == "not_json"


# ---- wired into collect_all --------------------------------------------------------------------------------

def test_collect_all_reads_a_moodle_site(tmp_path, monkeypatch):
    from secretary.collectors.sites import new_site
    from secretary.config import Settings
    from secretary.pipeline import collect as collect_mod
    from secretary.pipeline.extract import ExtractResult
    from secretary.store import repo
    from secretary.store.db import connect

    class LLM:
        def complete_json(self, **kw):
            return ExtractResult(items=[])

    settings = Settings(_env_file=None, db_path=tmp_path / "c.db", finance_db_path=tmp_path / "f.db",
                        fixture_pages_dir=None, data_label="simulated")
    c = connect(settings.db_path)
    repo.ensure_default_sites(c, now=NOW)
    for s in repo.list_sites(c):
        repo.set_site_enabled(c, s.id, False)
    repo.add_site(c, new_site(name="Fake Moodle", start_url=BASE + "/my/", kind="moodle"), now=NOW)
    c.close()
    browser, log = fake_browser()

    @contextmanager
    def fake_cdp(url):
        yield browser

    monkeypatch.setattr(collect_mod, "connect_cdp", fake_cdp)
    stats = collect_mod.collect_all(settings, LLM(), now=NOW, live=True)
    row = next(s for s in stats["sites"] if s["name"] == "Fake Moodle")
    assert row["status"] == "ok" and row["pages"] == 4 and row["requests"] == 5
    assert len(gets(log)) == 4 and [e for e in log if e[0] == "FORBIDDEN"] == []
    c = connect(settings.db_path)
    try:
        assert "moodle" in {r["kind"] for r in c.execute("SELECT kind FROM source")}
    finally:
        c.close()
