"""The generic portal reader (docs/PORTAL_READER_SPEC.md section 5): any site of kind "generic"
(eStudent, library, hall, department portals).

One run, in the owner's signed-in agent Chrome, through a ReadOnlyPage only:
1. Open the site's start page. A sign-in page (sign-in host, identity host, visible password field,
   sign-in title or heading) stops the run with SessionExpired: the owner is told, nothing is typed.
2. Replay the site's taught recipe, if it has one (teach.py). A broken recipe marks the site
   "needs re-teaching" and the reader goes on with step 3 from the start page.
3. Model-guided reading: each page's safe link list (links.py) goes to the local model (chooser.py), which
   may pick up to 5 numbers; picks are opened breadth-first. No model: a keyword chooser.
Every navigation and every file counts against the site's page_budget, and the run stops at its time limit.
Each page read (every allowed frame) becomes a FetchedPage (kind "portal", source "portal:<site name>")
for the AgentGraph, so deadlines and announcements go through the same untrusted extraction as mail.
Tables whose header names a course and a grade also become GradeRecords. Linked files on allowed hosts
(PDF, DOCX, XLSX, ICS, max 10 MB) are read in memory with the attachment parsers.
"""
from __future__ import annotations

import hashlib
import io
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Iterable
from urllib.parse import unquote, urlsplit

from secretary.collectors.base import FetchedPage
from secretary.collectors.cdp import SessionExpired, host_matches, is_identity_host, is_session_expired, quiet_tab
from secretary.collectors.portal.capture import PageCapture, capture_html
from secretary.collectors.portal.chooser import choose_links, verify_choice_snapshot
from secretary.collectors.portal.links import Candidate, SafeLinks, normalize_visit, safe_links
from secretary.collectors.portal.readonly import ElementMissing, NavigationRefused, ReadOnlyPage
from secretary.collectors.sites import GradeRecord, SiteRunReport

MIN_PAGE_TEXT = 40  # a frame with less text of its own (a frameset shell, a bare menu) is not ingested
MAX_GRADES = 200
MAX_FILE_BYTES = 10 * 1024 * 1024

_GRADE_HEAD = re.compile(r"\b(grade|grades|result|results|score|mark|marks|gpa)\b|成績|成绩|等級|等级|分數|分数",
                         re.I)
_COURSE_HEAD = re.compile(r"\b(course|subject|module|code|unit)\b|科目|課程|课程|學科", re.I)
_NAME_HEAD = re.compile(r"\b(title|name|description)\b|名稱|名称", re.I)
_NUM = re.compile(r"^-?\d+(?:\.\d+)?$")


class RunLimit(Exception):
    """The page budget or the time limit is used up (what was read is kept)."""


@dataclass
class _Pending:
    cand: Candidate
    origin: str  # the top-level URL the candidate was found on (menu items are clicked there)


@dataclass
class PortalSession:
    """One site run. Holds the ReadOnlyPage, the limits and what was read. Used by the reader and by
    teach.replay_recipe; neither can reach the browser except through `page`."""

    page: ReadOnlyPage
    site_name: str
    allowed_hosts: tuple[str, ...]
    signin_hosts: tuple[str, ...]
    page_budget: int
    deadline: float
    clock: Callable[[], float]
    report: SiteRunReport
    now: datetime
    extra_danger: tuple[str, ...] = ()
    pages: list[FetchedPage] = field(default_factory=list)
    visited: set[str] = field(default_factory=set)
    clicked: set[tuple] = field(default_factory=set)
    seen_hashes: set[str] = field(default_factory=set)
    files_seen: set[str] = field(default_factory=set)
    current: list[PageCapture] = field(default_factory=list)  # the captures of the page now shown
    keep_next: bool = True

    # ---- limits

    def remaining_ms(self) -> int:
        return int(max(0.0, self.deadline - self.clock()) * 1000)

    def check_time(self) -> None:
        if self.clock() >= self.deadline:
            self.report.time_limit_hit = True
            raise RunLimit("time limit")

    def charge(self) -> None:
        self.check_time()
        if self.report.requests >= self.page_budget:
            self.report.budget_reached = True
            raise RunLimit("page budget")
        self.report.requests += 1

    # ---- navigation (all through the ReadOnlyPage)

    def _signed_out_check(self, *, start: bool) -> None:
        if self.page.signin_url():
            raise SessionExpired("portal sign-in page", url=self.page.signin_url())
        url, title = self.page.url(), self.page.title()
        frames = self.page.frames()
        for fr in frames:
            host = (urlsplit(fr.url).hostname or "").lower()
            signin_host = bool(host) and (any(host_matches(host, h) for h in self.signin_hosts if h)
                                          or (host not in self.allowed_hosts and is_identity_host(host)))
            cap = capture_html(fr.html, fr.url)
            if signin_host or cap.has_password:
                raise SessionExpired("portal sign-in page", url=fr.url)
            if start and is_session_expired(fr.url, cap.title or title, signin_hosts=self.signin_hosts,
                                            site_hosts=self.allowed_hosts, html=fr.html):
                raise SessionExpired("portal sign-in page", url=fr.url or url)

    def _refused(self, exc: Exception) -> None:
        """A navigation was refused: if it was on its way to a sign-in page, the owner is signed out."""
        if self.page.signin_url():
            raise SessionExpired("portal sign-in page", url=self.page.signin_url()) from exc
        raise exc

    def open_url(self, url: str, *, start: bool = False) -> None:
        self.charge()
        try:
            self.page.goto(url)
        except NavigationRefused as e:
            self._refused(e)
        self.visited.add(normalize_visit(url))
        self._signed_out_check(start=start)
        self.harvest()

    def open_candidate(self, c: Candidate, origin: str) -> None:
        if c.url:
            self.open_url(c.url)
            return
        key = (c.frame_url, c.role, c.text.casefold())
        if normalize_visit(self.page.url()) != normalize_visit(origin):
            self.charge()  # going back to the page that has the menu item counts too
            try:
                self.page.goto(origin)
            except NavigationRefused as e:
                self._refused(e)
        self.charge()
        self.clicked.add(key)
        try:
            self.page.click_link(c)
        except NavigationRefused as e:
            self._refused(e)
        self._signed_out_check(start=False)
        self.harvest()

    # ---- reading

    def harvest(self) -> None:
        """Capture every allowed frame of the page now shown; new text becomes FetchedPages."""
        self.current = []
        for fr in self.page.frames():
            cap = capture_html(fr.html, fr.url, frame_url="" if fr.url == self.page.url() else fr.url)
            self.current.append(cap)
            self.visited.add(normalize_visit(fr.url))
            if is_session_expired(fr.url, cap.title, signin_hosts=self.signin_hosts, site_hosts=self.allowed_hosts):
                self.report.count("signin_like_skipped")  # a title like "Login" on an inner page: not read
                continue
            if cap.hidden_attack:
                self.report.count("hidden_instructions")
            self._grades(cap)
            if not self.keep_next:
                continue
            own_text = _own_text(cap)
            if len(own_text) < MIN_PAGE_TEXT:
                continue
            digest = hashlib.sha256(cap.text.encode("utf-8")).hexdigest()
            if digest in self.seen_hashes:
                continue
            self.seen_hashes.add(digest)
            title = (cap.heading or cap.title or urlsplit(fr.url).path or "Portal page")[:200]
            self.pages.append(FetchedPage(
                kind="portal", source_name=f"portal:{self.site_name}",
                external_id="portal_" + hashlib.sha1(normalize_visit(fr.url).encode()).hexdigest()[:16],
                title=title, body_text=cap.text, url=fr.url, received=self.now))
            self.report.count("pages")

    def safe_list(self) -> SafeLinks:
        """The safe links of every frame now shown, numbered 1..n, minus what was opened this run."""
        merged = SafeLinks()
        for cap in self.current:
            part = safe_links(cap.links, allowed_hosts=self.allowed_hosts, visited=self.visited,
                              extra_danger=self.extra_danger)
            merged.refused.update(part.refused)
            for f in part.files:
                if f not in merged.files:
                    merged.files.append(f)
            for c in part.candidates:
                if c.url is None and (c.frame_url, c.role, c.text.casefold()) in self.clicked:
                    continue
                merged.candidates.append(Candidate(n=len(merged.candidates) + 1, text=c.text, url=c.url,
                                                   path=c.path, role=c.role, frame_url=c.frame_url,
                                                   title=c.title, aria_label=c.aria_label))
        for reason, n in merged.refused.items():
            if reason in ("danger_word", "outside_host", "in_form", "submit_type", "injection_text",
                          "script_link"):
                self.report.count(f"links_refused_{reason}", n)
        return merged

    def read_files(self, urls: Iterable[str]) -> None:
        for url in urls:
            if url in self.files_seen:
                continue
            self.files_seen.add(url)
            self.charge()
            try:
                data = self.page.fetch_file(url)
            except NavigationRefused:
                self.report.count("files_refused")
                continue
            except Exception as e:  # noqa: BLE001
                self.report.fail("file", type(e).__name__)
                continue
            if not data:
                self.report.fail("file", "empty_or_too_big")
                continue
            page = file_page(data, url, site_name=self.site_name, now=self.now)
            if page is not None:
                self.pages.append(page)
                self.report.count("files")

    def _grades(self, cap: PageCapture) -> None:
        for table in cap.tables:
            for g in grades_from_table(table, url=cap.url):
                if len(self.report.grades) >= MAX_GRADES:
                    return
                if all(x.course_id != g.course_id for x in self.report.grades):
                    self.report.grades.append(g)


def _own_text(cap: PageCapture) -> str:
    """The frame's text without its link labels (a bare menu has none of its own)."""
    text = cap.text
    for lk in cap.links:
        if lk.text:
            text = text.replace(lk.text, " ", 1)
    return " ".join(text.split())


def grades_from_table(table: list[list[str]], *, url: str | None = None) -> list[GradeRecord]:
    """A table whose header row names a course and a grade/result column: one GradeRecord per row."""
    if len(table) < 2:
        return []
    head = [h.strip() for h in table[0]]
    g_col = next((i for i, h in enumerate(head) if _GRADE_HEAD.search(h)), None)
    c_col = next((i for i, h in enumerate(head) if _COURSE_HEAD.search(h) and i != g_col), None)
    if g_col is None or c_col is None:
        return []
    n_col = next((i for i, h in enumerate(head) if _NAME_HEAD.search(h) and i not in (g_col, c_col)), None)
    out: list[GradeRecord] = []
    for row in table[1:]:
        if len(row) <= max(g_col, c_col):
            continue
        course, grade = row[c_col].strip()[:60], row[g_col].strip()[:40]
        if not course or not grade or grade in ("-", "--", "N/A", "n/a"):
            continue
        name = row[n_col].strip()[:200] if n_col is not None and len(row) > n_col else course
        score = float(grade) if _NUM.match(grade) else None
        out.append(GradeRecord(course_id=course, course_name=name or course, title=head[g_col][:100] or "Grade",
                               assignment_id="", score=score, grade=None if score is not None else grade, url=url))
    return out


# ---- linked files ---------------------------------------------------------------------------------------

def _xlsx_text(data: bytes, max_xml: int = 2 * 1024 * 1024) -> str:
    """Cell text of every sheet (shared strings and inline values), row by row as pipe rows. Stdlib only."""
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return ""
    with zf:
        def read(name: str) -> bytes:
            info = zf.getinfo(name)
            if info.file_size > max_xml:
                return b""
            return zf.read(name)

        names = zf.namelist()
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            try:
                root = ET.fromstring(read("xl/sharedStrings.xml") or b"<sst/>")
                shared = ["".join(t.text or "" for t in si.iter(f"{ns}t")) for si in root.iter(f"{ns}si")]
            except ET.ParseError:
                shared = []
        lines: list[str] = []
        for name in sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))[:10]:
            try:
                root = ET.fromstring(read(name) or b"<worksheet/>")
            except ET.ParseError:
                continue
            for row in root.iter(f"{ns}row"):
                cells = []
                for c in row.iter(f"{ns}c"):
                    v = c.find(f"{ns}v")
                    if c.get("t") == "s" and v is not None and (v.text or "").isdigit():
                        i = int(v.text)
                        cells.append(shared[i] if i < len(shared) else "")
                    elif c.get("t") == "inlineStr":
                        cells.append("".join(t.text or "" for t in c.iter(f"{ns}t")))
                    else:
                        cells.append(v.text if v is not None and v.text else "")
                if any(cells):
                    lines.append("| " + " | ".join(x.strip()[:200] for x in cells) + " |")
                if len(lines) > 2_000:
                    break
        return "\n".join(lines)[:12_000]


def file_page(data: bytes, url: str, *, site_name: str, now: datetime) -> FetchedPage | None:
    """A linked file as a FetchedPage, parsed locally (PDF, DOCX, XLSX, ICS). None for other types."""
    from secretary.collectors.attachments import parse_docx_bytes, parse_ics_bytes, parse_pdf_bytes

    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])[:120] or "file"
    low = name.lower()
    if len(data) > MAX_FILE_BYTES:
        return None
    hidden: list[str] = []
    try:
        if low.endswith(".pdf"):
            parsed = parse_pdf_bytes(data, filename=name, max_bytes=MAX_FILE_BYTES)
            text, hidden = parsed.text, (parsed.hidden_fragments if parsed.hidden_text_detected else [])
        elif low.endswith(".docx"):
            parsed = parse_docx_bytes(data, filename=name, max_bytes=MAX_FILE_BYTES)
            text, hidden = parsed.text, (parsed.hidden_fragments if parsed.hidden_text_detected else [])
        elif low.endswith(".ics"):
            text = parse_ics_bytes(data, filename=name, max_bytes=MAX_FILE_BYTES).text
        elif low.endswith(".xlsx"):
            text = _xlsx_text(data)
        else:
            return None
    except Exception:  # noqa: BLE001 - a broken file is skipped, not fatal
        return None
    sections = [f"[Attachment: {name}]\n{text}"] if text.strip() else []
    if hidden:
        sections.append(f"[Attachment Hidden Text: {name}]\n{' '.join(hidden)[:500]}")
    if not sections:
        return None
    return FetchedPage(kind="portal", source_name=f"portal:{site_name}",
                       external_id="portal_file_" + hashlib.sha1(url.encode()).hexdigest()[:16],
                       title=name, body_text="\n\n".join(sections), url=url, received=now)


# ---- the run --------------------------------------------------------------------------------------------

def read_portal(session: PortalSession, *, start_url: str, llm=None, recipe: dict | None = None) -> list[FetchedPage]:
    """Run one site: start page, recipe, then model-guided reading. Returns the pages read (also when a
    limit stops the run). SessionExpired propagates (the owner signs in again; nothing is typed)."""
    from secretary.collectors.portal.teach import replay_with_repair  # teach imports this module

    report = session.report
    try:
        session.open_url(start_url, start=True)
    except NavigationRefused:
        report.fail("start_page", "refused")
        return session.pages
    except RunLimit:
        return session.pages
    try:
        if recipe and recipe.get("steps"):
            result = replay_with_repair(session, recipe)
            ok = result.ok
            report.count("recipe_steps", len(recipe.get("steps") or []))
            if ok and result.repairs:
                # the site moved a step and a safe replacement worked: staged for the owner, never saved here
                report.recipe_repair = {"recipe": result.repaired_recipe(recipe),
                                        "changes": [{"step": r.index + 1, "before": r.before, "after": r.after,
                                                     "reason": r.reason} for r in result.repairs]}
            if not ok:
                report.needs_reteach = True
                report.fallbacks.append("recipe_broken")
                session.keep_next = True
                session.open_url(start_url)
        session.keep_next = True
        _read_by_links(session, llm=llm, start_url=start_url)
    except RunLimit:
        pass
    return session.pages


def _read_by_links(session: PortalSession, *, llm, start_url: str) -> None:
    report = session.report
    queue: list[_Pending] = []
    queued: set[tuple] = set()

    def plan_here() -> None:
        listing = session.safe_list()
        session.read_files(listing.files[:5])
        fresh = [c for c in listing.candidates if _key(c) not in queued]
        fresh = [Candidate(n=i + 1, text=c.text, url=c.url, path=c.path, role=c.role, frame_url=c.frame_url,
                           title=c.title, aria_label=c.aria_label) for i, c in enumerate(fresh)]
        if not fresh:
            return
        session.check_time()
        shown = session.current[0] if session.current else None
        text = "\n\n".join(cap.text for cap in session.current)[:3_000]
        origin = session.page.url()
        choice = choose_links(llm, fresh, page_title=(shown.title if shown else ""), page_text=text,
                              source=f"portal:{session.site_name}", page_url=origin)
        if choice.suspicious:
            report.count("suspicious_answers", choice.suspicious)
        if choice.used_model:
            report.count("model_choices")
        if not verify_choice_snapshot(choice, current_url=session.page.url(), current_candidates=fresh):
            report.count("stale_choices")
            return
        for c in choice.picks:
            k = _key(c)
            if k in queued:
                continue
            queued.add(k)
            queue.append(_Pending(cand=c, origin=origin))

    plan_here()
    while queue:
        p = queue.pop(0)
        if p.cand.url and normalize_visit(p.cand.url) in session.visited:
            continue
        try:
            session.open_candidate(p.cand, p.origin)
        except (NavigationRefused, ElementMissing):
            report.count("links_failed")
            continue
        plan_here()


def _key(c: Candidate) -> tuple:
    return ("url", normalize_visit(c.url)) if c.url else ("role", c.frame_url, c.role, c.text.casefold())


def collect_generic(browser, *, now: datetime, base_url: str = "", start_url: str = "",
                    report: SiteRunReport | None = None, deadline: float | None = None,
                    signin_hosts: Iterable[str] = (), site_hosts: Iterable[str] = (), page_budget: int = 40,
                    time_limit_s: int = 90, llm=None, recipe: dict | None = None, site_name: str = "",
                    extra_danger: Iterable[str] = (), clock: Callable[[], float] = time.monotonic,
                    **_ignored) -> list[FetchedPage]:
    """Read one generic site in the agent Chrome (read only). See the module docstring."""
    report = report or SiteRunReport(site_name=site_name or "portal")
    name = site_name or report.site_name or "portal"
    report.source_prefix = f"portal:{name}"
    allowed = tuple(h for h in site_hosts if h)
    start = start_url or base_url
    if not allowed and start:
        allowed = ((urlsplit(start).hostname or "").lower(),)
    for h in allowed:
        report.hosts.add(h)
    if deadline is None:
        deadline = clock() + time_limit_s
    context = browser.contexts[0] if browser.contexts else browser.new_context()
    raw_page = quiet_tab(context)
    session_holder: dict = {}

    def timeout_ms() -> int:
        s = session_holder.get("s")
        return s.remaining_ms() if s else 30_000

    page = ReadOnlyPage(raw_page, allowed_hosts=allowed, signin_hosts=tuple(signin_hosts),
                        extra_danger=tuple(extra_danger), timeout_ms=timeout_ms)
    session = PortalSession(page=page, site_name=name, allowed_hosts=allowed, signin_hosts=tuple(signin_hosts),
                            page_budget=max(1, int(page_budget)), deadline=deadline, clock=clock, report=report,
                            now=now, extra_danger=tuple(extra_danger))
    session_holder["s"] = session
    try:
        return read_portal(session, start_url=start, llm=llm, recipe=recipe)
    finally:
        for reason in page.blocked():
            report.count(f"blocked_{reason}")
        page.close()
