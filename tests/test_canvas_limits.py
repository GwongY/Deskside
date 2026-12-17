"""PR #8 leftovers: page budget, time limit before each request, the cookie fallback (in-page GET), and
source names that keep two Canvas sites apart. Offline: fakes only, no Chrome, no network."""
from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from helpers import NOW
from secretary.collectors import canvas as canvas_mod
from secretary.collectors.base import FetchedPage
from secretary.collectors.canvas_api import (
    _PAGE_FETCH_JS,
    CanvasApiReader,
    FetchResponse,
    find_site_tab,
    page_fetcher,
)
from secretary.collectors.cdp import SessionExpired
from secretary.collectors.sites import SiteRunReport
from secretary.pipeline import collect as collect_mod
from secretary.store import repo
from secretary.store.db import connect
from test_canvas_api import BASE, FakeCanvas, FakeHtml, _read

SIGNIN = "https://lms.polyu.edu.hk/login"


# ================================================================== page budget

def test_page_budget_stops_cleanly_and_keeps_what_was_read():
    fake = FakeCanvas()
    pages, report = _read(fake, page_budget=4)
    assert len(fake.urls) == 4 and report.requests == 4
    assert report.budget_reached is True and report.summary()["budget_reached"] is True
    assert report.counts["pages"] == len(pages)  # stopped through read(), not crashed


def test_budget_counts_the_html_fallback_too():
    fake = FakeCanvas(denied={"announcements"})
    html = FakeHtml()
    report = SiteRunReport(site_name="Canvas")
    reader = CanvasApiReader(fake, base_url=BASE, now=NOW, report=report, html_fallback=html, page_budget=50)
    opened = []

    def html_open(url):  # what collect_canvas wires: every HTML page open is charged like a request
        opened.append(url)
        reader.charge(url)

    real = html.announcements

    def announcements(course):
        html_open(f"{BASE}/courses/{course['id']}/announcements")
        return real(course)

    html.announcements = announcements
    reader.read()
    assert opened and report.requests == len(fake.urls) + len(opened)


def test_html_reader_open_is_charged_and_a_limit_is_not_swallowed():
    report = SiteRunReport(site_name="Canvas")
    reader = CanvasApiReader(lambda u: None, base_url=BASE, now=NOW, report=report, page_budget=0)
    html = canvas_mod.CanvasHtmlReader(SimpleNamespace(new_page=lambda: pytest.fail("no page may open")),
                                       base_url=BASE, now=NOW)
    html.before_open = reader.charge
    from secretary.collectors.canvas_api import RunLimit
    with pytest.raises(RunLimit):
        html.announcements({"id": "1", "name": "A"})
    assert report.budget_reached is True


def test_time_limit_is_checked_before_each_request():
    t = {"now": 0.0}
    calls = []

    def fetch(url):
        calls.append(url)
        t["now"] += 10  # each request takes 10 s
        return FakeCanvas()(url)

    pages, report = _read(fetch, deadline=25, clock=lambda: t["now"])
    assert report.time_limit_hit is True
    assert len(calls) == 3  # 0, 10, 20 started; at 30 the next one is not sent
    assert report.counts["pages"] == len(pages)


def test_collect_site_passes_the_budget_and_marks_partial(tmp_path, monkeypatch):
    seen = {}

    def fake_canvas(browser, *, now, base_url, report, page_budget, deadline, **kw):
        seen["budget"] = page_budget
        report.budget_reached = True
        return []

    conn = connect(tmp_path / "s.db")
    repo.ensure_default_sites(conn, now=NOW)
    site = repo.get_site_by_name(conn, "Canvas")
    repo.update_site(conn, site.id, page_budget=7)
    site = repo.get_site(conn, site.id)
    reg = collect_mod.site_registry()
    reg.register("canvas", fake_canvas)
    from secretary.config import Settings
    report = SiteRunReport(site_name="Canvas")
    pages, status = collect_mod._collect_site(conn, None, site, Settings(_env_file=None, db_path=tmp_path / "s.db"),
                                              reg, now=NOW, report=report)
    assert seen["budget"] == 7 and status == "partial"
    collect_mod._after_ingest(conn, [(site, report, status, 0)], now=NOW)
    detail = json.loads(conn.execute("SELECT detail FROM audit WHERE event = 'site_run'").fetchone()["detail"])
    assert detail["budget_reached"] is True
    from secretary import logs_view
    from secretary.config import Settings as S
    text = logs_view.logs_text(conn, S(_env_file=None, db_path=tmp_path / "s.db"), "site_run", now=NOW, site="Canvas")
    assert "page limit" in text.lower() or "budget" in text.lower()
    conn.close()


# ================================================================== cookie fallback

class FakePage:
    """A tab of the site in the agent Chrome; `evaluate` answers like the in-page fetch would."""

    def __init__(self, url=BASE + "/courses", answer=None):
        self.url = url
        self.calls = []
        self.answer = answer or (lambda u: FakeCanvas()(u))

    def evaluate(self, script, url):
        assert script == _PAGE_FETCH_JS
        self.calls.append(url)
        r = self.answer(url)
        if isinstance(r, dict):
            return r
        return {"status": r.status, "opaque": False, "text": r.text, "headers": r.headers, "url": r.url}


def signed_out(url):
    return FetchResponse(302, "", {"location": SIGNIN}, url)


def unauthorized(url):
    return FetchResponse(401, '{"errors":[{"message":"user authorization required"}]}',
                         {"content-type": "application/json"}, url)


@pytest.mark.parametrize("context_answer", [signed_out, unauthorized])
def test_fallback_reads_through_the_open_tab_when_every_request_is_refused(context_answer):
    calls = []

    def ctx(url):
        calls.append(url)
        return context_answer(url)

    tab = FakePage()
    pages, report = _read(ctx, fallback_fetch=page_fetcher(tab))
    assert len(calls) == 1  # the first refusal switches; the context is not asked again
    assert tab.calls and tab.calls[0] == calls[0]  # the same GET, retried in the tab
    assert "in_page_fetch" in report.fallbacks
    assert any(p.external_id == "canvas_assignment_5001" for p in pages)
    assert all(urlsplit(u).hostname == "canvas.polyu.edu.hk" for u in tab.calls)


def test_no_fallback_when_the_context_works():
    tab = FakePage()
    pages, report = _read(FakeCanvas(), fallback_fetch=page_fetcher(tab))
    assert tab.calls == [] and "in_page_fetch" not in report.fallbacks and pages


def test_no_switch_after_a_read_succeeded():
    n = {"i": 0}

    def ctx(url):
        n["i"] += 1
        return FakeCanvas()(url) if n["i"] == 1 else unauthorized(url)

    tab = FakePage()
    _read(ctx, fallback_fetch=page_fetcher(tab))
    assert tab.calls == []


def test_signed_out_tab_still_means_sign_in():
    tab = FakePage(answer=lambda u: {"status": 0, "opaque": True, "text": "", "headers": {}, "url": u})
    with pytest.raises(SessionExpired):
        _read(signed_out, fallback_fetch=page_fetcher(tab))


def test_without_a_tab_the_old_sign_in_flow_runs():
    with pytest.raises(SessionExpired):
        _read(signed_out)


def test_page_fetcher_is_same_origin_and_get_only():
    tab = FakePage()
    fetch = page_fetcher(tab)
    for bad in ("https://evil.example/api/v1/x", "http://canvas.polyu.edu.hk/api/v1/x",
                "https://lms.polyu.edu.hk/api/v1/x"):
        with pytest.raises(PermissionError):
            fetch(bad)
    assert tab.calls == []
    assert "method: 'GET'" in _PAGE_FETCH_JS and "credentials: 'include'" in _PAGE_FETCH_JS
    assert "redirect: 'manual'" in _PAGE_FETCH_JS
    for word in ("POST", "PUT", "DELETE", "body:", ".submit", ".click", "value ="):
        assert word not in _PAGE_FETCH_JS
    tab.url = "https://lms.polyu.edu.hk/login"  # the tab moved away: nothing is read through it
    with pytest.raises(PermissionError):
        fetch(BASE + "/api/v1/users/self/courses")


def test_fallback_keeps_the_host_checks():
    def ctx(url):
        return unauthorized(url)

    def answer(url):
        if "/users/self/courses" in url:
            return FetchResponse(200, json.dumps([{"id": 1, "name": "A"}]),
                                 {"link": '<https://evil.example/api/v1/users/self/courses?page=2>; rel="next"'}, url)
        return FetchResponse(200, "[]", {}, url)

    tab = FakePage(answer=answer)
    _read(ctx, fallback_fetch=page_fetcher(tab))
    assert tab.calls and all(urlsplit(u).hostname == "canvas.polyu.edu.hk" for u in tab.calls)


def test_find_site_tab_only_picks_an_open_https_tab_of_that_host():
    ctx = SimpleNamespace(pages=[SimpleNamespace(url="https://evil.example/"),
                                 SimpleNamespace(url="http://canvas.polyu.edu.hk/"),
                                 SimpleNamespace(url=BASE + "/courses/1")])
    assert find_site_tab(ctx, "canvas.polyu.edu.hk") is ctx.pages[2]
    assert find_site_tab(SimpleNamespace(pages=[]), "canvas.polyu.edu.hk") is None


def test_collect_canvas_wires_the_tab_and_the_budget(monkeypatch):
    built = {}

    class Reader:
        def __init__(self, fetch, **kw):
            built.update(kw)

        def charge(self, url):
            pass

        def read(self):
            return []

    monkeypatch.setattr(canvas_mod, "CanvasApiReader", Reader)
    tab = FakePage()
    context = SimpleNamespace(pages=[tab], request=object(), new_page=lambda: pytest.fail("no new page"))
    browser = SimpleNamespace(contexts=[context])
    canvas_mod.collect_canvas(browser, now=NOW, base_url=BASE, page_budget=12)
    assert built["page_budget"] == 12 and built["fallback_fetch"] is not None
    built.clear()
    context.pages = []
    canvas_mod.collect_canvas(browser, now=NOW, base_url=BASE)
    assert built["fallback_fetch"] is None


# ================================================================== two Canvas sites, two sources

def test_two_canvas_sites_with_the_same_course_name_get_different_sources():
    a, _ = _read(FakeCanvas())
    other = "https://canvas.cityu.edu.hk"

    fake = FakeCanvas()

    def cityu(url):  # the same fixtures, served from another Canvas host
        r = fake(url.replace(other, BASE))
        return FetchResponse(r.status, r.text.replace(BASE, other),
                             {k: v.replace(BASE, other) for k, v in r.headers.items()}, url)

    report = SiteRunReport(site_name="CityU")
    b = CanvasApiReader(cityu, base_url=other, now=NOW, report=report).read()
    names_a = {p.source_name for p in a if p.external_id == "canvas_assignment_5001"}
    names_b = {p.source_name for p in b if p.external_id == "canvas_assignment_5001"}
    assert names_a == {"canvas:canvas.polyu.edu.hk:Human Anatomy"}
    assert names_b == {"canvas:canvas.cityu.edu.hk:Human Anatomy"}
    assert report.source_prefix == "canvas:canvas.cityu.edu.hk:"


def test_html_fallback_pages_are_scoped_to_the_site_too():
    pages, _ = _read(FakeCanvas(denied={"announcements"}), html=FakeHtml())
    html_page = next(p for p in pages if p.external_id == "canvas_topic_7777")
    assert html_page.source_name == "canvas:canvas.polyu.edu.hk:Human Anatomy"


def test_submitted_closes_only_that_sites_items(tmp_path):
    conn = connect(tmp_path / "s.db")
    ids = {}
    for host in ("canvas.polyu.edu.hk", "canvas.cityu.edu.hk"):
        src = repo.upsert_source(conn, "canvas", f"canvas:{host}:Human Anatomy")
        raw, _ = repo.insert_raw_item(conn, source_id=src, external_id="canvas_assignment_5001", title="Lab",
                                      body_text="b", url=None, fetched_at=NOW, label="simulated")
        from secretary.domain import ItemRow
        ids[host] = repo.insert_item(conn, raw, ItemRow(type="deadline", title="Lab", course="X",
                                                        due_at=NOW + timedelta(days=2), time_known=True,
                                                        evidence_quote="due"), now=NOW)
    closed = repo.close_submitted_items(conn, kind="canvas", external_ids={"canvas_assignment_5001"}, now=NOW,
                                        source_prefix="canvas:canvas.cityu.edu.hk:")
    assert closed == [ids["canvas.cityu.edu.hk"]]
    conn.close()


def test_html_only_path_is_scoped(monkeypatch):
    class Html:
        def __init__(self, *a, **kw):
            pass

        def collect(self):
            return [FetchedPage(kind="canvas", source_name="canvas:Anatomy", external_id="t1", title="x",
                                body_text="y", url=None, received=NOW)]

        def close(self):
            pass

    monkeypatch.setattr(canvas_mod, "CanvasHtmlReader", Html)
    browser = SimpleNamespace(contexts=[SimpleNamespace(pages=[])])
    pages = canvas_mod.collect_canvas(browser, now=NOW, base_url=BASE, use_api=False)
    assert pages[0].source_name == "canvas:canvas.polyu.edu.hk:Anatomy"


# ================================================================== hosts opened, in the privacy report

def test_privacy_report_lists_hosts_per_site(tmp_path):
    from secretary.privacy_report import build_privacy_report, render_markdown
    from secretary.config import Settings
    settings = Settings(_env_file=None, db_path=tmp_path / "s.db", data_label="simulated")
    conn = connect(settings.db_path)
    repo.ensure_default_sites(conn, now=NOW)
    site = repo.get_site_by_name(conn, "Canvas")
    report = SiteRunReport(site_name="Canvas")
    report.requests, report.hosts = 9, {"canvas.polyu.edu.hk"}
    collect_mod._after_ingest(conn, [(site, report, "ok", 3)], now=NOW)
    rep = build_privacy_report(conn, settings, now=NOW + timedelta(hours=1), days=7)
    conn.close()
    canvas = next(s for s in rep["sites"] if s["name"] == "Canvas")
    assert canvas["hosts"] == ["canvas.polyu.edu.hk"] and canvas["requests"] == 9
    md = render_markdown(rep)
    assert "Sites the reader opened" in md and "canvas.polyu.edu.hk" in md
