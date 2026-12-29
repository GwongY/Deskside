"""Site profiles (docs/PORTAL_READER_SPEC.md sections 3, 7 and 8): the site table, presets, PolyU defaults,
per-site hosts, generic sign-in detection, collect_all over sites, dashboard Sites routes, /sites, doctor.

Offline only: fakes for Chrome, the collectors and the model."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from secretary.dashboard.page import page_html
import secretary.__main__ as cli
from secretary.bot import commands
from secretary.collectors import sites as site_profiles
from secretary.collectors.base import FetchedPage
from secretary.collectors.cdp import CDPConnectionError, SessionExpired, has_visible_password_field, \
    is_identity_host, is_session_expired
from secretary.collectors.sites import GradeRecord, SiteError, new_site
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.pipeline import collect as collect_mod
from secretary.pipeline.extract import ExtractedItem, ExtractResult
from secretary.safety.allowlist import ALLOWED_PATTERNS, is_site_url_allowed, normalize_host, run_allowlist
from secretary.store import repo
from secretary.store.db import connect

TZ = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 13, 10, 0, tzinfo=TZ)
HDR = {"X-Secretary-Request": "1"}


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "s.db")
    yield c
    c.close()


# ---- the site table --------------------------------------------------------------------------------------

@pytest.mark.real_default_sites
def test_a_new_student_gets_no_site_and_no_school_is_assumed(conn):
    """Dec 21: no PolyU sites for everyone; which school a student attends is theirs to say."""
    assert site_profiles.DEFAULT_SITES == ()
    assert repo.ensure_default_sites(conn, now=NOW) == 0
    assert repo.list_sites(conn) == []


def test_default_sites_are_polyu_canvas_and_blackboard_and_seeded_once(conn):
    # with conftest's two test sites standing in for a student's own list
    assert repo.list_sites(conn) == []
    assert repo.ensure_default_sites(conn, now=NOW) == 2
    assert repo.ensure_default_sites(conn, now=NOW) == 0
    sites = repo.list_sites(conn)
    assert [(s.name, s.kind, s.host, s.enabled) for s in sites] == [
        ("Canvas", "canvas", "canvas.polyu.edu.hk", True), ("Blackboard", "blackboard", "learn.polyu.edu.hk", True)]
    assert [s.login_key for s in sites] == ["canvas", "blackboard"]  # the old needs_login keys
    assert "login.polyu.edu.hk" in sites[0].signin_hosts
    assert sites[0].base_url == "https://canvas.polyu.edu.hk"


def test_defaults_are_not_reseeded_after_the_student_changes_the_list(conn):
    repo.ensure_default_sites(conn, now=NOW)
    for s in repo.list_sites(conn):
        repo.set_site_enabled(conn, s.id, False)
    assert repo.ensure_default_sites(conn, now=NOW) == 0
    assert repo.list_sites(conn, enabled_only=True) == []


def test_add_list_update_and_toggle_a_site(conn):
    site = new_site(name="HKU Moodle", start_url="moodle.hku.hk/my/", allowed_hosts=["*.hku.hk"])
    assert site.kind == "moodle" and site.start_url == "https://moodle.hku.hk/my/"
    assert site.allowed_hosts == ("moodle.hku.hk", "*.hku.hk")
    sid = repo.add_site(conn, site, now=NOW)
    got = repo.get_site(conn, sid)
    assert got.name == "HKU Moodle" and got.enabled and got.last_run is None
    assert repo.get_site_by_name(conn, "hku moodle").id == sid  # names are case-insensitive
    with pytest.raises(SiteError):
        repo.add_site(conn, new_site(name="hku MOODLE", start_url="https://moodle.hku.hk"), now=NOW)
    assert repo.update_site(conn, sid, time_limit_s=120, signin_hosts=["idp.hku.hk"])
    got = repo.get_site(conn, sid)
    assert got.time_limit_s == 120 and got.signin_hosts == ("idp.hku.hk",)
    with pytest.raises(ValueError):
        repo.update_site(conn, sid, last_status="ok")  # not an editable field
    assert repo.set_site_enabled(conn, sid, False) is True
    assert repo.set_site_enabled(conn, sid, False) is False
    assert repo.list_sites(conn, enabled_only=True) == []
    repo.mark_site_run(conn, sid, status="ok", stats={"pages": 3}, when=NOW)
    got = repo.get_site(conn, sid)
    assert got.last_status == "ok" and got.last_stats == {"pages": 3} and got.last_run


@pytest.mark.parametrize("url", ["http://moodle.hku.hk", "https://10.0.0.5/", "https://localhost/x",
                                 "https://user:pw@moodle.hku.hk", "https://moodle.hku.hk:8443/", "", "https://intranet"])
def test_bad_start_urls_are_refused(url):
    with pytest.raises(SiteError):
        new_site(name="X", start_url=url)


def test_bad_names_kinds_and_hosts_are_refused():
    for name in ("", "   ", "a" * 41, "bad<b>", "x@y", "tab\x07"):
        with pytest.raises(SiteError):
            new_site(name=name, start_url="https://canvas.ust.hk")
    with pytest.raises(SiteError):
        new_site(name="X", start_url="https://canvas.ust.hk", kind="webct")
    with pytest.raises(SiteError):
        new_site(name="X", start_url="https://canvas.ust.hk", allowed_hosts=["192.168.1.1"])
    with pytest.raises(SiteError):
        new_site(name="X", start_url="https://canvas.ust.hk", time_limit_s=5)


def test_kind_is_detected_from_the_address():
    assert new_site(name="a", start_url="https://canvas.cityu.edu.hk").kind == "canvas"
    assert new_site(name="b", start_url="https://blackboard.cuhk.edu.hk").kind == "blackboard"
    assert new_site(name="c", start_url="https://learn.polyu.edu.hk").kind == "blackboard"
    assert new_site(name="d", start_url="https://moodle.eduhk.hk").kind == "moodle"
    assert new_site(name="e", start_url="https://www.polyu.edu.hk/estudent").kind == "generic"
    assert new_site(name="f", start_url="https://moodle.eduhk.hk", kind="generic").kind == "generic"


def test_presets_come_from_the_university_registry():
    ps = site_profiles.presets()
    codes = [p["code"] for p in ps]
    assert codes[0] != "PolyU-Canvas" and "PolyU-Canvas" in codes  # no school is put first
    assert {"PolyU", "HKU", "CUHK", "HKUST", "CityU", "HKBU", "Lingnan", "EdUHK"} <= set(codes)
    hkust = site_profiles.preset("hkust")
    assert hkust["kind"] == "canvas" and hkust["start_url"] == "https://canvas.ust.hk"
    assert site_profiles.preset("nope") is None
    for p in ps:  # every preset is a valid site
        assert new_site(name=p["label"], start_url=p["start_url"], kind=p["kind"]).host


def test_grades_are_stored_per_site_and_updated(conn):
    repo.ensure_default_sites(conn, now=NOW)
    sid = repo.list_sites(conn)[0].id
    repo.upsert_grade(conn, sid, GradeRecord(course_id="101", course_name="Anatomy", title="Lab 1",
                                             assignment_id="5004", score=15, points_possible=20), now=NOW)
    repo.upsert_grade(conn, sid, GradeRecord(course_id="101", course_name="Anatomy", title="Lab 1",
                                             assignment_id="5004", score=17, points_possible=20), now=NOW)
    rows = repo.list_grades(conn, site_id=sid)
    assert len(rows) == 1 and rows[0]["score"] == 17


# ---- per-site hosts -------------------------------------------------------------------------------------

def test_normalize_host_refuses_ips_and_local_names():
    assert normalize_host(" Canvas.UST.hk. ") == "canvas.ust.hk"
    assert normalize_host("*.hku.hk") == "*.hku.hk"
    for bad in ("10.0.0.1", "127.0.0.1", "localhost", "x.local", "corp.internal", "intranet", "a b.com",
                "https://x.com", "x.com:443", "*.com.", ""):
        assert normalize_host(bad) is None, bad


def test_site_url_allowlist_is_https_own_host_only():
    hosts = ("canvas.ust.hk", "*.ust.hk")
    assert is_site_url_allowed("https://canvas.ust.hk/api/v1/courses", hosts)
    assert is_site_url_allowed("https://files.ust.hk/x", hosts)
    assert is_site_url_allowed("https://ust.hk/", hosts)
    assert not is_site_url_allowed("http://canvas.ust.hk/", hosts)
    assert not is_site_url_allowed("https://canvas.ust.hk.evil.com/", hosts)
    assert not is_site_url_allowed("https://evilust.hk/", hosts)
    assert not is_site_url_allowed("https://u:p@canvas.ust.hk/", hosts)
    assert not is_site_url_allowed("https://canvas.ust.hk:8080/", hosts)
    assert not is_site_url_allowed("https://127.0.0.1/", ("127.0.0.1",))
    assert not is_site_url_allowed("https://canvas.ust.hk/", ())


def test_run_allowlist_keeps_the_fixed_list_and_adds_site_hosts():
    got = run_allowlist(["canvas.ust.hk", "10.0.0.1", "canvas.ust.hk"])
    assert got[: len(ALLOWED_PATTERNS)] == ALLOWED_PATTERNS
    assert got.count("canvas.ust.hk") == 1 and "10.0.0.1" not in got


# ---- generic sign-in detection (spec section 7) ---------------------------------------------------------

def test_identity_hosts_and_sign_in_labels():
    for host in ("login.microsoftonline.com", "accounts.google.com", "hku.okta.com", "sso.hku.hk", "cas.cuhk.edu.hk",
                 "idp.ust.hk", "adfs.cityu.edu.hk", "sso2.ln.edu.hk", "web-login.example.edu", "auth.eduhk.hk"):
        assert is_identity_host(host), host
    for host in ("canvas.ust.hk", "lessons.example.edu", "author.example.edu", "moodle.hku.hk", "learn.polyu.edu.hk",
                 "catalogue.hku.hk"):
        assert not is_identity_host(host), host


def test_sign_in_pages_are_spotted_by_host_title_heading_and_password_field():
    assert is_session_expired("https://sso.hku.hk/cas/login?service=x")
    assert is_session_expired("https://moodle.hku.hk/x", "登入 Moodle")
    assert is_session_expired("https://moodle.hku.hk/x", "統一登錄")
    assert is_session_expired("https://moodle.hku.hk/x", "Welcome", html="<h1>Sign in to continue</h1>")
    assert is_session_expired("https://moodle.hku.hk/x", "Welcome", html='<form><input type="password" name="pw"></form>')
    assert is_session_expired("https://canvas.ust.hk/courses", signin_hosts=("*.ust-idp.hk",)) is False
    assert is_session_expired("https://a.ust-idp.hk/", signin_hosts=("*.ust-idp.hk",))
    # ordinary pages are not sign-in pages
    assert not is_session_expired("https://moodle.hku.hk/my/", "Dashboard",
                                  html='<h1>My courses</h1><input type="hidden" name="sesskey">')
    assert not is_session_expired("https://moodle.hku.hk/my/", "Dashboard",
                                  html='<input type="password" style="display:none">')


def test_a_sites_own_host_is_not_flagged_for_its_name():
    assert is_session_expired("https://sso.example.edu/portal", "Portal")
    assert not is_session_expired("https://sso.example.edu/portal", "Portal", site_hosts=("sso.example.edu",))


def test_password_field_detection_skips_hidden_inputs():
    assert has_visible_password_field('<INPUT TYPE=password name=x>')
    assert not has_visible_password_field('<input type="password" hidden>')
    assert not has_visible_password_field('<input type="password" aria-hidden="true">')
    assert not has_visible_password_field('<input type="text" name="password">')


# ---- collect_all over the sites --------------------------------------------------------------------------

class NoLLM:
    def complete_json(self, **kwargs):
        return ExtractResult(items=[])


class DeadlineLLM:
    """Pulls one deadline out of each canvas assignment page (the evidence quote is in the page)."""

    def complete_json(self, **kwargs):
        user = kwargs["user"]
        for title, quote in (("Lab Report 3", "Lab Report 3 is due Fri 18 Dec 2026 23:59"),
                             ("Quiz 2 reflection", "Quiz 2 reflection is due Tue 15 Dec 2026 23:59")):
            if quote in user:
                return ExtractResult(items=[ExtractedItem(type="deadline", title=title, due_at="2026-12-18T23:59",
                                                          evidence_quote=quote, course="HSS2011")])
        return ExtractResult(items=[])


def _settings(tmp_path):
    return Settings(_env_file=None, db_path=tmp_path / "c.db", finance_db_path=tmp_path / "f.db",
                    fixture_pages_dir=None, data_label="simulated")


def _chrome(monkeypatch, browser=None):
    @contextmanager
    def fake_cdp(url):
        yield browser or object()
    monkeypatch.setattr(collect_mod, "connect_cdp", fake_cdp)


def _page(ext, title, body, kind="canvas"):
    return FetchedPage(kind=kind, source_name=f"{kind}:HSS2011", external_id=ext, title=title, body_text=body,
                       url=None, received=NOW)


def test_no_sites_reads_polyu_canvas_and_blackboard_as_before(tmp_path, monkeypatch):
    calls = []

    def canvas(browser, *, now, base_url, signin_hosts, site_hosts, **kw):
        calls.append(("canvas", base_url, tuple(site_hosts), "login.polyu.edu.hk" in signin_hosts))
        return []

    def blackboard(browser, *, now, base_url, **kw):
        calls.append(("blackboard", base_url))
        return []

    monkeypatch.setattr(collect_mod, "collect_canvas", canvas)
    monkeypatch.setattr(collect_mod, "collect_blackboard", blackboard)
    _chrome(monkeypatch)
    stats = collect_mod.collect_all(_settings(tmp_path), NoLLM(), now=NOW, live=True)
    assert calls == [("canvas", "https://canvas.polyu.edu.hk", ("canvas.polyu.edu.hk",), True),
                     ("blackboard", "https://learn.polyu.edu.hk")]
    assert stats["needs_login"] == [] and stats["chrome_closed"] is False
    assert [s["status"] for s in stats["sites"]] == ["ok", "ok"]


def test_collect_loops_enabled_sites_by_kind_with_their_own_names(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    c = connect(settings.db_path)
    repo.ensure_default_sites(c, now=NOW)
    bb = repo.get_site_by_name(c, "Blackboard")
    repo.set_site_enabled(c, bb.id, False)
    hku = repo.add_site(c, new_site(name="HKU Moodle", start_url="https://moodle.hku.hk"), now=NOW)
    portal = repo.add_site(c, new_site(name="eStudent", start_url="https://www.polyu.edu.hk/estudent"), now=NOW)
    later = repo.add_site(c, new_site(name="D2L", start_url="https://d2l.example.edu", kind="brightspace"), now=NOW)
    c.close()
    seen = []

    def canvas(browser, **kw):
        seen.append("canvas")
        return [_page("canvas_assignment_1", "Lab", "Lab text")]

    def moodle(browser, *, base_url, signin_hosts, site_hosts, **kw):
        seen.append(("moodle", base_url))
        raise SessionExpired("signed out", url="https://idp.hku.hk/idp/profile/SAML2")

    def generic(browser, *, start_url, site_name, site_hosts, page_budget, llm, recipe, **kw):
        seen.append(("generic", start_url, site_name, tuple(site_hosts), page_budget, recipe))
        assert llm is not None
        return [_page("portal_1", "Notices", "Notice text", kind="portal")]

    monkeypatch.setattr(collect_mod, "collect_canvas", canvas)
    monkeypatch.setattr(collect_mod, "collect_moodle", moodle)
    monkeypatch.setattr(collect_mod, "collect_generic", generic)
    monkeypatch.setattr(collect_mod, "collect_blackboard", lambda browser, **kw: pytest.fail("disabled site read"))
    _chrome(monkeypatch)
    stats = collect_mod.collect_all(settings, NoLLM(), now=NOW, live=True)
    assert seen == ["canvas", ("moodle", "https://moodle.hku.hk"),
                    ("generic", "https://www.polyu.edu.hk/estudent", "eStudent", ("www.polyu.edu.hk",), 40, None)]
    assert stats["needs_login"] == ["hku moodle"]
    assert stats["site_names"] == {"hku moodle": "HKU Moodle"}
    by_name = {s["name"]: s for s in stats["sites"]}
    assert by_name["Canvas"]["status"] == "ok" and by_name["Canvas"]["pages"] == 1
    assert by_name["HKU Moodle"]["status"] == "signed_out"
    assert by_name["eStudent"]["status"] == "ok" and by_name["eStudent"]["pages"] == 1  # the generic reader
    assert by_name["D2L"]["status"] == "not_built"  # brightspace is still a stub
    c = connect(settings.db_path)
    try:
        assert repo.get_site(c, hku).signin_hosts == ("idp.hku.hk",)  # learned for the next run
        assert repo.get_site(c, hku).last_status == "signed_out"
        assert repo.get_site(c, portal).last_status == "ok"
        assert repo.get_site(c, later).last_status == "not_built"
        events = [r["event"] for r in c.execute("SELECT event FROM audit ORDER BY id")]
        assert "site_skipped" in events and "session_expired" in events and events.count("site_run") == 4
        # the DM uses the site's own name
        texts = commands.login_alert_texts(c, stats, now=NOW)
        assert any("HKU Moodle needs you to sign in" in t for t in texts)
    finally:
        c.close()


def test_one_site_failing_does_not_stop_the_others(tmp_path, monkeypatch):
    monkeypatch.setattr(collect_mod, "collect_canvas", lambda browser, **kw: (_ for _ in ()).throw(RuntimeError("x")))
    monkeypatch.setattr(collect_mod, "collect_blackboard", lambda browser, **kw: [_page("bb_1", "N", "t", "blackboard")])
    _chrome(monkeypatch)
    stats = collect_mod.collect_all(_settings(tmp_path), NoLLM(), now=NOW, live=True)
    assert [s["status"] for s in stats["sites"]] == ["error", "ok"] and stats["pages"] == 1


def test_chrome_closed_marks_every_site(tmp_path, monkeypatch):
    def closed(url):
        raise CDPConnectionError("closed")
    monkeypatch.setattr(collect_mod, "connect_cdp", closed)
    settings = _settings(tmp_path)
    stats = collect_mod.collect_all(settings, NoLLM(), now=NOW, live=True)
    assert stats["chrome_closed"] is True
    assert [s["status"] for s in stats["sites"]] == ["chrome_closed", "chrome_closed"]


def test_per_site_time_limit_and_report_reach_the_collector(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    c = connect(settings.db_path)
    repo.ensure_default_sites(c, now=NOW)
    cv = repo.get_site_by_name(c, "Canvas")
    repo.update_site(c, cv.id, time_limit_s=30)
    repo.set_site_enabled(c, repo.get_site_by_name(c, "Blackboard").id, False)
    c.close()
    got = {}

    def canvas(browser, *, deadline, report, tz, **kw):
        got.update(deadline=deadline, report=report, tz=tz)
        report.fail("announcements", 403)
        report.fallbacks.append("announcements")
        return []

    monkeypatch.setattr(collect_mod, "collect_canvas", canvas)
    monkeypatch.setattr(collect_mod.time, "monotonic", lambda: 1000.0)
    _chrome(monkeypatch)
    stats = collect_mod.collect_all(settings, NoLLM(), now=NOW, live=True)
    assert got["deadline"] == 1030.0 and got["tz"] == settings.tz
    site = stats["sites"][0]
    assert site["status"] == "partial"
    assert site["endpoint_failures"] == [{"endpoint": "announcements", "status": 403, "count": 1}]
    assert site["fallbacks"] == ["announcements"]


def test_submitted_assignment_closes_its_deadline_and_grades_are_stored(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    lab3 = _page("canvas_assignment_5001", "Lab Report 3", "Lab Report 3 is due Fri 18 Dec 2026 23:59")
    quiz = _page("canvas_assignment_5002", "Quiz 2 reflection", "Quiz 2 reflection is due Tue 15 Dec 2026 23:59")
    submitted = {"now": set()}

    def canvas(browser, *, report, **kw):
        report.closed_external_ids.update(submitted["now"])
        report.grades.append(GradeRecord(course_id="101", course_name="Anatomy", title="Current total",
                                         score=82.5, grade="A-"))
        return [lab3, quiz]

    monkeypatch.setattr(collect_mod, "collect_canvas", canvas)
    monkeypatch.setattr(collect_mod, "collect_blackboard", lambda browser, **kw: [])
    _chrome(monkeypatch)
    collect_mod.collect_all(settings, DeadlineLLM(), now=NOW, live=True)
    c = connect(settings.db_path)
    try:
        active = {r["title"] for r in c.execute("SELECT title FROM item WHERE status = 'active'")}
        assert {"Lab Report 3", "Quiz 2 reflection"} <= active
    finally:
        c.close()

    submitted["now"] = {"canvas_assignment_5002"}  # the student submitted the reflection on Canvas
    stats = collect_mod.collect_all(settings, DeadlineLLM(), now=NOW, live=True)
    c = connect(settings.db_path)
    try:
        status = {r["title"]: r["status"] for r in c.execute("SELECT title, status FROM item")}
        assert status["Quiz 2 reflection"] == "done" and status["Lab Report 3"] == "active"
        assert stats["sites"][0]["closed_items"] == 1 and stats["sites"][0]["submitted"] == 1
        assert [dict(r)["score"] for r in repo.list_grades(c)] == [82.5]
        assert "submitted_closed" in [r["event"] for r in c.execute("SELECT event FROM audit")]
    finally:
        c.close()


def test_close_submitted_items_only_touches_that_kind_and_external_id(conn):
    from secretary.domain import ItemRow
    ids = {}
    for kind, ext in (("canvas", "canvas_assignment_1"), ("blackboard", "canvas_assignment_1"),
                      ("canvas", "canvas_assignment_2")):
        src = repo.upsert_source(conn, kind, f"{kind}:X")
        raw, _ = repo.insert_raw_item(conn, source_id=src, external_id=ext, title="t", body_text="b", url=None,
                                      fetched_at=NOW, label="simulated")
        ids[(kind, ext)] = repo.insert_item(conn, raw, ItemRow(type="deadline", title=f"{kind} {ext}",
                                                               evidence_quote="b"), now=NOW)
    closed = repo.close_submitted_items(conn, kind="canvas", external_ids={"canvas_assignment_1"}, now=NOW)
    assert closed == [ids[("canvas", "canvas_assignment_1")]]
    assert repo.close_submitted_items(conn, kind="canvas", external_ids=set(), now=NOW) == []


def test_moodle_reader_takes_the_site_base_url_and_reports_sign_in_by_password_field():
    from secretary.collectors.moodle import collect_moodle

    class Page:
        url = ""

        def goto(self, url, **kw):
            self.url = url

        def title(self):
            return "Dashboard"

        def content(self):
            return '<form><input type="password" name="password"></form>'

        def close(self):
            pass

    ctx = SimpleNamespace(new_page=Page)
    with pytest.raises(SessionExpired):
        collect_moodle(SimpleNamespace(contexts=[ctx]), now=NOW, base_url="https://moodle.hku.hk",
                       site_hosts=("moodle.hku.hk",))


# ---- dashboard Sites ------------------------------------------------------------------------------------

def _client(tmp_path, **kw):
    settings = _settings(tmp_path)
    return TestClient(create_dashboard_app(settings.db_path, settings=settings, now_fn=lambda: NOW, **kw)), settings


def test_dashboard_lists_seeded_sites_and_presets(tmp_path):
    client, _ = _client(tmp_path)
    d = client.get("/api/sites").json()
    assert [s["name"] for s in d["sites"]] == ["Canvas", "Blackboard"]
    assert "PolyU-Canvas" in [p["code"] for p in d["presets"]] and "generic" in d["kinds"]


def test_dashboard_adds_a_site_by_url_or_preset_without_an_approval_card(tmp_path):
    client, settings = _client(tmp_path)
    r = client.post("/api/sites", json={"name": "eStudent", "start_url": "https://www.polyu.edu.hk/estudent"},
                    headers=HDR)
    assert r.status_code == 200 and r.json()["site"]["kind"] == "generic"
    r = client.post("/api/sites", json={"preset": "HKUST"}, headers=HDR)
    assert r.status_code == 200
    assert r.json()["site"]["start_url"] == "https://canvas.ust.hk" and r.json()["site"]["kind"] == "canvas"
    names = [s["name"] for s in client.get("/api/sites").json()["sites"]]
    assert names == ["Canvas", "Blackboard", "eStudent", "HKUST Canvas"]
    c = connect(settings.db_path)
    try:
        assert c.execute("SELECT COUNT(*) FROM audit WHERE event = 'site_add'").fetchone()[0] == 2
        assert c.execute("SELECT COUNT(*) FROM action").fetchone()[0] == 0  # no approval card
    finally:
        c.close()


def test_dashboard_site_add_can_be_undone(tmp_path):
    client, settings = _client(tmp_path)
    r = client.post("/api/sites", json={"name": "eStudent", "start_url": "https://www.polyu.edu.hk/estudent"},
                    headers=HDR)
    uid = r.json()["undo_id"]
    assert uid
    assert client.post(f"/api/timeline/undo/{uid}", json={"confirm": True}, headers=HDR).status_code == 200
    assert [s["name"] for s in client.get("/api/sites").json()["sites"]] == ["Canvas", "Blackboard"]


@pytest.mark.raw_client
def test_dashboard_refuses_bad_sites_and_cross_site_posts(tmp_path):
    client, _ = _client(tmp_path)
    assert client.post("/api/sites", json={"name": "X", "start_url": "http://x.example.edu"}, headers=HDR).status_code == 400
    assert client.post("/api/sites", json={"name": "X", "start_url": "https://192.168.0.1"}, headers=HDR).status_code == 400
    assert client.post("/api/sites", json={"preset": "nope"}, headers=HDR).status_code == 400
    assert client.post("/api/sites", json={"name": "Canvas", "start_url": "https://canvas.ust.hk"},
                       headers=HDR).status_code == 400  # name taken
    assert client.post("/api/sites", json={"name": "X", "start_url": "https://canvas.ust.hk", "evil": 1},
                       headers=HDR).status_code == 422
    good = {"name": "Y", "start_url": "https://canvas.ust.hk"}
    assert client.post("/api/sites", json=good).status_code == 403  # no X-Secretary-Request
    assert client.post("/api/sites", json=good, headers={**HDR, "Origin": "https://evil.example"}).status_code == 403


@pytest.mark.raw_client
def test_dashboard_turns_a_site_off_and_on(tmp_path):
    client, settings = _client(tmp_path)
    sid = client.get("/api/sites").json()["sites"][1]["id"]
    r = client.post(f"/api/sites/{sid}/enabled", json={"enabled": False}, headers=HDR)
    assert r.status_code == 200 and r.json()["changed"] is True and r.json()["site"]["enabled"] is False
    assert client.post(f"/api/sites/{sid}/enabled", json={"enabled": False}, headers=HDR).json()["changed"] is False
    assert client.post(f"/api/sites/{sid}/enabled", json={"enabled": True}, headers=HDR).json()["site"]["enabled"]
    assert client.post("/api/sites/999/enabled", json={"enabled": True}, headers=HDR).status_code == 404
    assert client.post(f"/api/sites/{sid}/enabled", json={"enabled": False}).status_code == 403


def test_dashboard_sites_are_off_in_the_public_sandbox(tmp_path):
    client, _ = _client(tmp_path, sandbox_public=True)
    assert client.get("/api/sites").status_code == 403
    assert client.post("/api/sites", json={"preset": "HKU"}, headers=HDR).status_code == 403
    assert client.post("/api/sites/1/enabled", json={"enabled": False}, headers=HDR).status_code == 403


def test_dashboard_page_has_the_sites_section():
    from secretary.dashboard.app import STATIC_DIR
    html = page_html()
    assert "function loadSites(host)" in html and "['Sites', loadSites]" in html
    assert "'/api/sites'" in html


# ---- Discord /sites and doctor ---------------------------------------------------------------------------

def test_cmd_sites_lists_and_toggles_by_name(tmp_path):
    settings = _settings(tmp_path)
    c = connect(settings.db_path)
    try:
        text = commands.cmd_sites(c, settings, now=NOW)
        assert "Canvas (canvas, canvas.polyu.edu.hk): on; last run not run yet" in text
        assert "Blackboard" in text
        assert commands.cmd_sites(c, settings, now=NOW, action="off", name="blackboard") == \
            "Blackboard is off. It is skipped from the next collect."
        assert commands.cmd_sites(c, settings, now=NOW, action="off", name="Blackboard") == "Blackboard was already off."
        assert "Blackboard (blackboard, learn.polyu.edu.hk): off" in commands.cmd_sites(c, settings, now=NOW)
        assert commands.cmd_sites(c, settings, now=NOW, action="on", name="Blackboard") == "Blackboard is on."
        assert commands.cmd_sites(c, settings, now=NOW, action="on", name="Nope").startswith("Not changed: no site")
        assert commands.cmd_sites(c, settings, now=NOW, action="delete", name="Canvas").startswith("Not changed")
        assert c.execute("SELECT COUNT(*) FROM audit WHERE event = 'site_enabled'").fetchone()[0] == 2
    finally:
        c.close()


def test_sites_is_a_discord_command():
    from secretary.bot.discord_bot import COMMAND_NAMES
    assert "sites" in COMMAND_NAMES


def test_doctor_reports_each_site(tmp_path):
    settings = _settings(tmp_path)
    gi = tmp_path / ".gitignore"
    gi.write_text(".env\n", encoding="utf-8")
    common = dict(gpu_probe=lambda: {"available": False, "detail": "none"}, env_path=tmp_path / ".env",
                  gitignore_path=gi)
    rep = cli.run_doctor(settings, tcp_probe=lambda h, p: False, **common)
    assert [(s["name"], s["state"], s["stored"]) for s in rep["sites"]] == [
        ("Canvas", "Chrome not open", False), ("Blackboard", "Chrome not open", False)]
    c = connect(settings.db_path)
    repo.ensure_default_sites(c, now=NOW)
    cv, bb = repo.list_sites(c)
    repo.mark_site_run(c, cv.id, status="ok", stats={}, when=NOW)
    repo.mark_site_run(c, bb.id, status="signed_out", stats={}, when=NOW)
    repo.add_site(c, new_site(name="Off one", start_url="https://moodle.hku.hk", enabled=False), now=NOW)
    c.close()
    rep = cli.run_doctor(settings, tcp_probe=lambda h, p: True, **common)
    states = {s["name"]: s["state"] for s in rep["sites"]}
    assert states == {"Canvas": "reachable and signed in (last collect)", "Blackboard": "signed out", "Off one": "off"}
    text = cli.format_doctor_report(rep)
    assert "Site Blackboard (blackboard, learn.polyu.edu.hk): signed out" in text
    probed = cli.run_doctor(settings, tcp_probe=lambda h, p: True, site_probe=lambda s: "probed", **common)
    assert {s["state"] for s in probed["sites"] if s["name"] != "Off one"} == {"probed"}
