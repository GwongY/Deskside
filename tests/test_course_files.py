"""Offline tests for Piece 1: course file finder and Canvas GET-only downloader."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pytest

from secretary.agent_loop.tools import MAX_DOWNLOAD_BYTES
from secretary.bot import natural
from secretary.chat.intents import GetCourseFileIntent
from secretary.chat.service import UnifiedChatService
from secretary.collectors.canvas_api import FetchResponse
from secretary.config import Settings
from secretary.pipeline import course_files as cf
from secretary.pipeline.course_files import CourseFileEntry, CourseFileQuery
from secretary.store import repo
from secretary.store.db import connect

TZ = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 25, 10, 0, tzinfo=TZ)
BASE = "https://canvas.example.edu"
HOST = "canvas.example.edu"


class _FakeFileResp:
    def __init__(self, status: int, body: bytes = b"", headers: dict[str, str] | None = None) -> None:
        self.status = status
        self._body = body
        self.headers = headers or {}

    def body(self) -> bytes:
        return self._body


def _entry(
    fid: str,
    name: str,
    *,
    module: str = "",
    folder: str = "",
    locked: bool = False,
    url: str | None = None,
    size: int | None = 1234,
) -> CourseFileEntry:
    return CourseFileEntry(
        file_id=fid,
        name=name,
        course_id="101",
        course_name="BIO101 Intro Biology",
        course_code="BIO101",
        module=module,
        folder=folder,
        url=None if locked else (url or f"{BASE}/files/{fid}/download"),
        size=size,
        locked=locked,
        ext=Path(name).suffix.lower(),
    )


# ---------------------------------------------------------------------------
# 1. Request parsing & week/kind extraction
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text,course,week,kind",
    [
        ("Get the week 3 slides for BIO101", "BIO101", 3, "slides"),
        ("download wk03 notes for CS 202", "CS202", 3, "notes"),
        ("grab W3 tutorial for MATH-105", "MATH105", 3, "tutorial"),
        ("fetch lecture 3 lab for CHEM110", "CHEM110", 3, "lab"),
        ("save the week 13 slides for BIO101", "BIO101", 13, "slides"),
        ("下載 BIO101 第三週 投影片", "BIO101", 3, "slides"),
        ("幫我搵 ECON201 第13周 筆記", "ECON201", 13, "notes"),
    ],
)
def test_parse_request(text, course, week, kind):
    q = cf.parse_request(text)
    assert q is not None
    assert q.course == course
    assert q.week == week
    assert q.kind == kind


@pytest.mark.parametrize(
    "text",
    [
        "Download https://canvas.example.edu/files/99/download for BIO101",
        "When is the week 3 lab due for BIO101?",
        "What does my BIO101 week 3 notes say?",
        "Open Canvas",
        "Show my deadlines",
        "Get coffee",
    ],
)
def test_parse_request_ignores_non_course_file_requests(text):
    assert cf.parse_request(text) is None


@pytest.mark.parametrize(
    "text,expected",
    [
        ("week 3", {3}),
        ("Week 03", {3}),
        ("wk03", {3}),
        ("W3", {3}),
        ("BIO101_W3_slides.pdf", {3}),
        ("lecture 3", {3}),
        ("lec03_notes.pdf", {3}),
        ("第三週", {3}),
        ("第3周", {3}),
        ("Week 13", {13}),
        ("wk13", {13}),
        ("W13", {13}),
        ("lecture 13", {13}),
        ("第十三週", {13}),
        ("第二十週", {20}),
        ("Week 30", {30}),
        ("W3C standards", set()),
        ("w3schools guide", set()),
        ("HW3", set()),
        ("BIO101", set()),
        ("Lab 3", set()),
    ],
)
def test_extract_weeks_strict_boundaries(text, expected):
    assert cf.extract_weeks(text) == expected


# ---------------------------------------------------------------------------
# 2. 26 made-up module/file lists (exceeds the >= 20 requirement)
# ---------------------------------------------------------------------------

MODULE_LIST_CASES = [
    # 1. Standard Week 3 module
    ("std_week3", [_entry("1", "Slides.pdf", module="Week 3")], 3, "slides", "one", ["1"]),
    # 2. Two-digit Week 13 must not match week 3
    ("week13_not_3", [_entry("1", "Week 13 slides.pdf", module="Week 13")], 3, "slides", "none", []),
    # 3. Out-of-order modules: position 3 is Week 1, position 1 is Week 3
    ("out_of_order_wk03", [
        _entry("1", "wk10_slides.pdf", module="Week 10"),
        _entry("2", "wk03_slides.pdf", module="Module A"),
        _entry("3", "wk01_slides.pdf", module="Week 1"),
    ], 3, "slides", "one", ["2"]),
    # 4. Short W3 with underscore
    ("short_w3_underscore", [_entry("4", "BIO101_W3_slides.pdf")], 3, "slides", "one", ["4"]),
    # 5. Short W13 must not match week 3
    ("short_w13_not_3", [_entry("5", "BIO101_W13_slides.pdf")], 3, "slides", "none", []),
    # 6. Lecture 3 in module name
    ("lecture_3_module", [_entry("6", "handout_slides.pdf", module="Lecture 3: Cells")], 3, "slides", "one", ["6"]),
    # 7. Lecture 13 must not match week 3
    ("lecture_13_not_3", [_entry("7", "Lecture 13 slides.pdf")], 3, "slides", "none", []),
    # 8. Chinese numeral 第三週
    ("zh_week3", [_entry("8", "slides.pdf", module="第三週")], 3, "slides", "one", ["8"]),
    # 9. Chinese numeral 第十三週 must not match week 3
    ("zh_week13_not_3", [_entry("9", "slides.pdf", module="第十三週")], 3, "slides", "none", []),
    # 10. Chinese mixed 第3周
    ("zh_digit_week3", [_entry("10", "第3周_投影片.pdf")], 3, "slides", "one", ["10"]),
    # 11. Chinese two-digit 第二十週
    ("zh_week20", [_entry("11", "notes.pdf", module="第二十週")], 20, "notes", "one", ["11"]),
    # 12. Two files for one week (same kind) -> many
    ("two_files_same_week", [
        _entry("12a", "Week 3 slides part 1.pdf"),
        _entry("12b", "Week 3 slides part 2.pdf"),
    ], 3, "slides", "many", ["12a", "12b"]),
    # 13. Six files for one week -> many (reply lists max 5)
    ("six_files_same_week", [
        _entry(f"13_{i}", f"Week 3 slides part {i}.pdf") for i in range(1, 7)
    ], 3, "slides", "many", [f"13_{i}" for i in range(1, 7)]),
    # 14. Two files for one week, different kinds
    ("two_kinds_same_week", [
        _entry("14a", "Week 3 slides.pdf"),
        _entry("14b", "Week 3 lab sheet.pdf"),
    ], 3, "slides", "one", ["14a"]),
    # 15. No week in any name; 3rd item MUST NOT count as week 3
    ("no_week_order_not_week", [
        _entry("15a", "Syllabus.pdf", module="Start Here"),
        _entry("15b", "Reading List.pdf", module="Resources"),
        _entry("15c", "Slides Overview.pdf", module="General Slides"),
    ], 3, "slides", "none", []),
    # 16. Nearest weeks exist (2 and 4), never pick nearest
    ("never_pick_nearest", [
        _entry("16a", "Week 2 slides.pdf"),
        _entry("16b", "Week 4 slides.pdf"),
    ], 3, "slides", "none", []),
    # 17. Locked file only
    ("locked_only", [_entry("17", "Week 3 slides.pdf", locked=True)], 3, "slides", "locked", []),
    # 18. One locked + one unlocked -> returns only unlocked
    ("one_locked_one_unlocked", [
        _entry("18a", "Week 3 slides draft.pdf", locked=True),
        _entry("18b", "Week 3 slides final.pdf", locked=False),
    ], 3, "slides", "one", ["18b"]),
    # 19. Filename week overrides module week (week13 file inside Week 3 module)
    ("filename_overrides_module_week", [
        _entry("19", "week13_slides.pdf", module="Week 3"),
    ], 3, "slides", "none", []),
    # 20. PPTX extension implies slides
    ("pptx_implies_slides", [_entry("20", "Week 3 Deck.pptx")], 3, "slides", "one", ["20"]),
    # 21. Kind mismatch: lab exists for week 3, slides requested -> none
    ("kind_mismatch", [_entry("21", "Week 3 lab.pdf")], 3, "slides", "none", []),
    # 22. Folder name provides week number
    ("folder_provides_week", [_entry("22", "handout.pdf", folder="course files/Week 03")], 3, "notes", "one", ["22"]),
    # 23. Tutorial matching
    ("tutorial_match", [
        _entry("23a", "wk3_notes.pdf"),
        _entry("23b", "wk3_tut.pdf"),
    ], 3, "tutorial", "one", ["23b"]),
    # 24. Lab matching with Chinese name
    ("zh_lab_match", [_entry("24", "第三週_實驗手冊.pdf")], 3, "lab", "one", ["24"]),
    # 25. Week 30 must not match week 3
    ("week30_not_3", [_entry("25", "week30_slides.pdf")], 3, "slides", "none", []),
    # 26. Filename kind overrides module kind
    ("filename_kind_overrides_module", [
        _entry("26a", "notes.pdf", module="Week 3 Slides"),
        _entry("26b", "slides.pdf", module="Week 3 Slides"),
    ], 3, "notes", "one", ["26a"]),
]


@pytest.mark.parametrize("case_id,entries,week,kind,expected_status,expected_ids", MODULE_LIST_CASES)
def test_module_lists(case_id, entries, week, kind, expected_status, expected_ids):
    q = CourseFileQuery(course="BIO101", week=week, kind=kind)
    res = cf.match_course_files(entries, q)
    assert res.status == expected_status, case_id
    assert [e.file_id for e in res.matches] == expected_ids, case_id


# ---------------------------------------------------------------------------
# 3. Canvas JSON parsing: locked / hidden propagation
# ---------------------------------------------------------------------------

def test_locked_and_hidden_canvas_flags_propagate():
    course = {"id": "101", "name": "Intro Biology", "code": "BIO101"}
    modules = [
        {
            "id": 1,
            "name": "Week 3",
            "state": "locked",
            "items": [{"id": 11, "type": "File", "content_id": 501, "title": "Week 3 slides.pdf"}],
        },
        {
            "id": 2,
            "name": "Week 4",
            "published": True,
            "items": [
                {"id": 21, "type": "File", "content_id": 502, "title": "Week 4 slides.pdf", "published": False},
                {"id": 22, "type": "File", "content_id": 503, "title": "Week 4 notes.pdf",
                 "content_details": {"hidden": True}},
            ],
        },
    ]
    folders = [{"id": 9, "full_name": "course files/Week 5", "locked_for_user": True}]
    files = [
        # File endpoint omits lock flag, but module 1 is locked -> MUST stay locked
        {"id": 501, "display_name": "Week 3 slides.pdf", "url": f"{BASE}/files/501/download", "size": 100},
        {"id": 502, "display_name": "Week 4 slides.pdf", "url": f"{BASE}/files/502/download", "size": 100},
        {"id": 503, "display_name": "Week 4 notes.pdf", "url": f"{BASE}/files/503/download", "size": 100},
        {"id": 504, "display_name": "Week 5 lab.pdf", "folder_id": 9, "url": f"{BASE}/files/504/download", "size": 100},
        {"id": 505, "display_name": "Week 6 hidden.pdf", "hidden_for_user": True,
         "url": f"{BASE}/files/505/download", "size": 100},
    ]
    entries = {e.file_id: e for e in cf.parse_canvas_entries(course, modules, files, folders)}
    for fid in ("501", "502", "503", "504", "505"):
        assert entries[fid].locked is True, fid
        assert entries[fid].url is None, fid


# ---------------------------------------------------------------------------
# 4. End-to-end Canvas resolve & download (offline fakes)
# ---------------------------------------------------------------------------

def _canvas_fetch(courses, modules_by_cid=None, files_by_cid=None, folders_by_cid=None, extra=None):
    seen: list[str] = []
    modules_by_cid = modules_by_cid or {}
    files_by_cid = files_by_cid or {}
    folders_by_cid = folders_by_cid or {}
    extra = extra or {}

    def fetch(url: str) -> FetchResponse:
        seen.append(url)
        path = urlsplit(url).path.removeprefix("/api/v1")
        if path in extra:
            return extra[path](url)
        if path == "/users/self/courses":
            return FetchResponse(200, "while(1);" + json.dumps(courses),
                                 {"content-type": "application/json"}, url)
        parts = path.strip("/").split("/")
        if len(parts) == 3 and parts[0] == "courses":
            cid, kind = parts[1], parts[2]
            data = {"modules": modules_by_cid, "files": files_by_cid, "folders": folders_by_cid}[kind].get(cid, [])
            return FetchResponse(200, json.dumps(data), {"content-type": "application/json"}, url)
        return FetchResponse(404, "{}", {"content-type": "application/json"}, url)

    return fetch, seen


def test_course_not_enrolled_stops_without_guessing(conn, tmp_path):
    fetch, seen = _canvas_fetch([{"id": "101", "name": "Chemistry 101", "course_code": "CHEM101"}])
    out = cf.resolve_and_download_canvas(
        conn,
        notes_dir=tmp_path / "notes",
        site_name="My Canvas",
        base_url=BASE,
        allowed_hosts=(HOST,),
        signin_hosts=(),
        fetch=fetch,
        file_get=lambda _u: (_ for _ in ()).throw(AssertionError("should not download")),
        query=CourseFileQuery(course="BIO101", week=3, kind="slides"),
        now=NOW,
    )
    assert out.status == "course_not_found"
    assert out.fallback_to_agent_loop is True
    assert len(seen) == 1  # only listed active courses, never probed another course


def test_one_clear_match_downloads_and_discord_hides_path(conn, tmp_path):
    notes = tmp_path / "notes"
    pdf_bytes = b"%PDF-1.4 simulated slides"
    fetch, seen = _canvas_fetch(
        courses=[{"id": "101", "name": "Biology 101", "course_code": "BIO101"}],
        modules_by_cid={"101": [
            {"id": 1, "name": "Week 10", "items": [{"id": 10, "type": "File", "content_id": 1001, "title": "wk10.pdf"}]},
            {"id": 2, "name": "第三週", "items": [{"id": 20, "type": "File", "content_id": 1002, "title": "Slides.pdf"}]},
        ]},
        files_by_cid={"101": [
            {"id": 1001, "display_name": "wk10_slides.pdf", "url": f"{BASE}/files/1001/download", "size": len(pdf_bytes)},
            {"id": 1002, "display_name": "week3_slides.pdf", "url": f"{BASE}/files/1002/download", "size": len(pdf_bytes)},
        ]},
    )
    dl_urls: list[str] = []

    def file_get(url: str):
        dl_urls.append(url)
        return _FakeFileResp(200, pdf_bytes, {"content-type": "application/pdf"})

    out = cf.resolve_and_download_canvas(
        conn,
        notes_dir=notes,
        site_name="My Canvas",
        base_url=BASE,
        allowed_hosts=(HOST,),
        signin_hosts=(),
        fetch=fetch,
        file_get=file_get,
        query=CourseFileQuery(course="BIO101", week=3, kind="slides"),
        now=NOW,
    )
    assert out.status == "downloaded"
    assert out.file_name == "week3_slides.pdf"
    assert out.saved_rel == "BIO101/week3/week3_slides.pdf"
    assert (notes / out.saved_rel).read_bytes() == pdf_bytes
    assert dl_urls == [f"{BASE}/files/1002/download"]
    # Desktop reply names file, course, and saved location
    assert "week3_slides.pdf" in out.message
    assert "BIO101" in out.message
    assert "BIO101/week3/week3_slides.pdf" in out.message
    # Discord reply gives only the file name and says it is on the PC
    assert "week3_slides.pdf" in out.discord_message
    assert "PC" in out.discord_message
    assert "BIO101/week3/" not in out.discord_message
    assert str(notes) not in out.discord_message
    # Audit recorded
    audits = conn.execute("SELECT event FROM audit ORDER BY id DESC LIMIT 5").fetchall()
    assert any(a["event"] == "file_downloaded" for a in audits)


def test_many_matches_lists_at_most_five(conn, tmp_path):
    files = [
        {"id": 2000 + i, "display_name": f"Week 3 slides part {i}.pdf",
         "url": f"{BASE}/files/{2000 + i}/download", "size": 50}
        for i in range(1, 7)
    ]
    fetch, _ = _canvas_fetch(
        courses=[{"id": "101", "name": "Biology 101", "course_code": "BIO101"}],
        files_by_cid={"101": files},
    )
    out = cf.resolve_and_download_canvas(
        conn,
        notes_dir=tmp_path / "notes",
        site_name="My Canvas",
        base_url=BASE,
        allowed_hosts=(HOST,),
        signin_hosts=(),
        fetch=fetch,
        file_get=lambda _u: (_ for _ in ()).throw(AssertionError("should not download")),
        query=CourseFileQuery(course="BIO101", week=3, kind="slides"),
        now=NOW,
    )
    assert out.status == "many"
    assert len(out.matches) == 5
    assert "part 5.pdf" in out.message
    assert "part 6.pdf" not in out.message
    assert "1 more" in out.message


def test_no_match_reports_what_was_found(conn, tmp_path):
    fetch, _ = _canvas_fetch(
        courses=[{"id": "101", "name": "Biology 101", "course_code": "BIO101"}],
        files_by_cid={"101": [
            {"id": 3001, "display_name": "Week 2 slides.pdf", "url": f"{BASE}/files/3001/download", "size": 50},
            {"id": 3002, "display_name": "Week 4 slides.pdf", "url": f"{BASE}/files/3002/download", "size": 50},
        ]},
    )
    out = cf.resolve_and_download_canvas(
        conn,
        notes_dir=tmp_path / "notes",
        site_name="My Canvas",
        base_url=BASE,
        allowed_hosts=(HOST,),
        signin_hosts=(),
        fetch=fetch,
        file_get=lambda _u: (_ for _ in ()).throw(AssertionError("should not download")),
        query=CourseFileQuery(course="BIO101", week=3, kind="slides"),
        now=NOW,
    )
    assert out.status == "none"
    assert "Week 2 slides.pdf" in out.message
    assert "Week 4 slides.pdf" in out.message


def test_locked_file_is_never_fetched_another_way(conn, tmp_path):
    meta_called = []

    def file_meta(url: str) -> FetchResponse:
        meta_called.append(url)
        return FetchResponse(200, "{}", {"content-type": "application/json"}, url)

    fetch, _ = _canvas_fetch(
        courses=[{"id": "101", "name": "Biology 101", "course_code": "BIO101"}],
        modules_by_cid={"101": [{
            "id": 1,
            "name": "Week 3",
            "items": [{
                "id": 11,
                "type": "File",
                "content_id": 4001,
                "title": "Week 3 slides.pdf",
                "content_details": {"locked_for_user": True},
            }],
        }]},
        extra={"/courses/101/files/4001": file_meta},
    )
    out = cf.resolve_and_download_canvas(
        conn,
        notes_dir=tmp_path / "notes",
        site_name="My Canvas",
        base_url=BASE,
        allowed_hosts=(HOST,),
        signin_hosts=(),
        fetch=fetch,
        file_get=lambda _u: (_ for _ in ()).throw(AssertionError("should not download")),
        query=CourseFileQuery(course="BIO101", week=3, kind="slides"),
        now=NOW,
    )
    assert out.status == "locked"
    assert meta_called == []


def test_refuses_bad_ext_oversize_redirect_and_html(conn, tmp_path):
    # 1. Disallowed extension
    fetch, _ = _canvas_fetch(
        courses=[{"id": "101", "name": "Biology 101", "course_code": "BIO101"}],
        files_by_cid={"101": [
            {"id": 5001, "display_name": "Week 3 slides.exe", "url": f"{BASE}/files/5001/download", "size": 100},
        ]},
    )
    out = cf.resolve_and_download_canvas(
        conn, notes_dir=tmp_path / "notes", site_name="My Canvas", base_url=BASE,
        allowed_hosts=(HOST,), signin_hosts=(), fetch=fetch,
        file_get=lambda _u: (_ for _ in ()).throw(AssertionError("must not download exe")),
        query=CourseFileQuery(course="BIO101", week=3, kind="slides"), now=NOW,
    )
    assert out.status == "refused"

    # 2. Declared size over 20 MB
    fetch, _ = _canvas_fetch(
        courses=[{"id": "101", "name": "Biology 101", "course_code": "BIO101"}],
        files_by_cid={"101": [
            {"id": 5002, "display_name": "Week 3 slides.pdf",
             "url": f"{BASE}/files/5002/download", "size": MAX_DOWNLOAD_BYTES + 1},
        ]},
    )
    out = cf.resolve_and_download_canvas(
        conn, notes_dir=tmp_path / "notes", site_name="My Canvas", base_url=BASE,
        allowed_hosts=(HOST,), signin_hosts=(), fetch=fetch,
        file_get=lambda _u: (_ for _ in ()).throw(AssertionError("must not download oversize")),
        query=CourseFileQuery(course="BIO101", week=3, kind="slides"), now=NOW,
    )
    assert out.status == "refused"
    assert "20 MB" in out.message

    # 3. Redirect off allowed hosts
    fetch, _ = _canvas_fetch(
        courses=[{"id": "101", "name": "Biology 101", "course_code": "BIO101"}],
        files_by_cid={"101": [
            {"id": 5003, "display_name": "Week 3 slides.pdf", "url": f"{BASE}/files/5003/download", "size": 100},
        ]},
    )
    out = cf.resolve_and_download_canvas(
        conn, notes_dir=tmp_path / "notes", site_name="My Canvas", base_url=BASE,
        allowed_hosts=(HOST,), signin_hosts=(), fetch=fetch,
        file_get=lambda _u: _FakeFileResp(302, b"", {"location": "https://evil.example/file.pdf"}),
        query=CourseFileQuery(course="BIO101", week=3, kind="slides"), now=NOW,
    )
    assert out.status == "refused"
    assert "allowed hosts" in out.message

    # 4. HTML page returned instead of file
    out = cf.resolve_and_download_canvas(
        conn, notes_dir=tmp_path / "notes", site_name="My Canvas", base_url=BASE,
        allowed_hosts=(HOST,), signin_hosts=(), fetch=fetch,
        file_get=lambda _u: _FakeFileResp(200, b"<html>login</html>", {"content-type": "text/html"}),
        query=CourseFileQuery(course="BIO101", week=3, kind="slides"), now=NOW,
    )
    assert out.status == "refused"
    assert "web page" in out.message


def test_traversal_filename_stays_inside_notes_dir(conn, tmp_path):
    notes = tmp_path / "notes"
    dest, rel = cf.save_course_file(
        conn,
        notes_dir=notes,
        site_name="My Canvas",
        course="../../BIO101",
        week=3,
        raw_name="../../escape.pdf",
        data=b"%PDF-1.4 safe",
        now=NOW,
    )
    assert dest.resolve().is_relative_to(notes.resolve())
    assert ".." not in rel


def test_chat_routing_and_discord_reply(tmp_path):
    notes = tmp_path / "notes"
    settings = Settings(_env_file=None, db_path=tmp_path / "c.db", data_label="simulated", notes_dir=notes)
    connect(settings.db_path).close()
    from fake_router import SimRouterLLM
    svc = UnifiedChatService(settings.db_path, settings, llm=SimRouterLLM(), allow_network=False)
    env = asyncio.run(svc._route_intent("get the week 3 slides for BIO101"))
    assert isinstance(env.parsed, GetCourseFileIntent)
    assert env.parsed.course == "BIO101"
    assert env.parsed.week == 3
    assert env.parsed.kind == "slides"

    # Discord uses discord_message only (no local path)
    class _FakeChat:
        def note_chat_turn(self, *_a):
            pass

        async def parse_intent(self, _text, via="discord_dm"):
            return env

        def should_use_agent_loop(self, *_a):
            return False

        async def execute_safe_intent(self, _parsed):
            return SimpleNamespace(
                summary_text="Saved week3_slides.pdf for BIO101 to BIO101/week3/week3_slides.pdf (inside your notes folder).",
                card_tool_name="render_status_pill",
                card_payload={
                    "action": "course_file",
                    "discord_message": "Saved week3_slides.pdf on your PC.",
                },
                offer=None,
            )

    nc = natural.NaturalChat(settings, _FakeChat())
    reply = asyncio.run(nc.respond("get the week 3 slides for BIO101"))
    assert reply.text == "Saved week3_slides.pdf on your PC."
    assert "BIO101/week3/" not in reply.text
