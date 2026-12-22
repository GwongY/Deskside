"""A second pretend school site for `cu_real_browser.py`: courses that look alike, a long syllabus, tables, an inbox
and a search box. Everything in it is made up `[Simulated]`.
"""
from __future__ import annotations

import html

_NAV = ("Home", "Announcements", "Modules", "Assignments", "Syllabus", "People", "Timetable")
_COURSES = {
    "41": ("COMP1011 Introduction to Programming", "10%", "Wednesday 15:00-16:00 in PQ712", "45%"),
    "52": ("ABCT2326 Human Anatomy", "5%", "Friday 11:00-12:00 in Y412", "60%"),
    "63": ("ELC1012 English for University Studies", "one grade", "Monday 10:00-11:00 in AG204", "30%"),
}
_STAFF = {"41": "Dr Peter Yau", "52": "Prof Helen Mak", "63": "Dr Maria Fong"}
_GROUPS = {"41": ("Tuesday 09:30", "PQ604A", "Friday 16:30", "PQ604B"), "52": ("Monday 13:30", "Y811", "Thursday 14:30", "Y815"),
           "63": ("Tuesday 12:30", "AG206", "Wednesday 08:30", "AG209")}


def _p(*lines: str) -> str:
    return "".join(f"<p>{html.escape(x)}</p>" for x in lines)


def _links(items: list[tuple[str, str]]) -> str:
    return "<ul>" + "".join(f'<li><a href="{u}">{html.escape(t)}</a></li>' for u, t in items) + "</ul>"


def _table(rows: list[tuple[str, ...]]) -> str:
    return "<table>" + "".join("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in r) + "</tr>" for r in rows) + "</table>"


def _syllabus(cid: str) -> str:
    name, late, office, exam = _COURSES[cid]
    lines = [f"Section {i}. Students are expected to read the notes for part {i} before class and to keep their own records."
             for i in range(1, 60)]
    lines.insert(17, f"Final exam: {exam} of the course mark. Coursework makes up the rest.")
    lines.insert(34, f"Late work: {late} is taken off for each day late, up to five days.")
    lines.insert(51, f"Teaching assistant office hours: {office}.")
    return _p(*lines)


def _course(cid: str, rest: str) -> tuple[str, str] | None:
    name = _COURSES[cid][0]
    code = name.split()[0]
    a_day, a_room, b_day, b_room = _GROUPS[cid]
    if rest == "":
        return name, _p(f"Welcome to {name}.", "Use the course menu to find what you need.")
    if rest == "/announcements":
        return "Announcements", _p("There are no announcements.")
    if rest == "/syllabus":
        return "Course syllabus", _syllabus(cid)
    if rest == "/people":
        return "People", _table([("Name", "Role"), (_STAFF[cid], "Lecturer"), ("Chan Ka Yan", "Teaching assistant")])
    if rest == "/timetable":
        return "Timetable", _table([("Group", "Day and time", "Room"), ("Lab group A", a_day, a_room), ("Lab group B", b_day, b_room)])
    if rest == "/modules":
        return "Modules", _links([(f"/courses/{cid}/modules/{w}", f"Week {w}") for w in range(1, 14)])
    if rest.startswith("/modules/") and rest[9:].isdigit():
        w = int(rest[9:])
        extra = f"Quiz this week. It covers chapters {w - 3} to {w - 1}." if w in (4, 7, 10) else "No quiz this week."
        return f"{code} Week {w}", _p(f"Topic {w} slides and reading.", extra)
    if rest == "/assignments":
        return "Assignments", _links([(f"/courses/{cid}/assignments/1", "Lab 1 report"), (f"/courses/{cid}/assignments/2", "Lab 2 report")])
    if rest == "/assignments/2":
        return f"{code} Lab 2 report", _p("Due 15 Jan 2027 23:59.", "Upload one .zip file with your code and a short report.",
                                          "Points: 20") + '<form method="post" action="/do"><button type="submit">Submit assignment</button></form>'
    if rest == "/assignments/1":
        return f"{code} Lab 1 report", _p("Closed on 18 Dec 2026.", "Points: 20")
    return None


_MESSAGES = {
    "1": ("Library: a book you asked for is ready", "Your book is ready at the counter until 30 Dec."),
    "2": ("ABCT2326 lecture room change", "From 18 Jan 2027 the ABCT2326 lecture moves from Y301 to N003. The time stays the same."),
    "3": ("Sports day helpers", "We need helpers on 6 Mar 2027."),
}


def render(path: str, query: str = "") -> str | None:
    """One page as HTML, or None when there is no such page."""
    nav = ""
    if path == "/":
        page = ("Dashboard", _links([(f"/courses/{c}", v[0]) for c, v in _COURSES.items()]))
    elif path == "/calendar":
        page = ("Academic calendar", _table([("Event", "Date"), ("Semester 2 starts", "11 Jan 2027"), ("Lunar New Year break", "5 to 11 Feb 2027"),
                                            ("Reading week", "8 to 12 Mar 2027"), ("Last day of teaching", "17 Apr 2027")]))
    elif path == "/inbox":
        page = ("Inbox", _links([(f"/inbox/{i}", t) for i, (t, _) in _MESSAGES.items()]))
    elif path.startswith("/inbox/") and path[7:] in _MESSAGES:
        page = (_MESSAGES[path[7:]][0], _p(_MESSAGES[path[7:]][1]))
    elif path == "/search":
        hit = "radiation" in query.lower() or "safety" in query.lower()
        page = ("Search results", _links([("/news/88", "Radiation safety briefing")]) if hit else _p("No results."))
    elif path == "/news/88":
        page = ("Radiation safety briefing", _p("For all Year 1 Radiography students.", "Date: 14 Jan 2027, 09:30, Room Y409."))
    elif path.startswith("/courses/") and path.split("/")[2] in _COURSES:
        cid = path.split("/")[2]
        found = _course(cid, path[len(f"/courses/{cid}"):])
        if found is None:
            return None
        page = found
        nav = "<nav aria-label='Course menu'>" + _links([(f"/courses/{cid}" + ("" if n == "Home" else "/" + n.lower()), n) for n in _NAV]) + "</nav>"
    else:
        return None
    side = _links([("/", "Dashboard"), ("/calendar", "Calendar"), ("/inbox", "Inbox"), ("/help", "Help")])
    return (f"<!doctype html><html lang='en'><head><title>{html.escape(page[0])}</title></head><body><header>"
            "<form action='/search' method='get'><input type='search' name='q' aria-label='Search'><button type='submit'>Search</button></form>"
            f"<span id='clock'></span></header><nav aria-label='Menu'>{side}</nav>{nav}<main><h1>{html.escape(page[0])}</h1>{page[1]}</main>"
            "<script>setInterval(()=>{document.getElementById('clock').textContent=new Date().toLocaleTimeString()},1000)</script></body></html>")
