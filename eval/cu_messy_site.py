"""A third pretend school site for `cu_real_browser.py`, written after the loop fixes to look for what still breaks: closed
sections, tabs drawn by script, many "Read more" links, a cookie banner, a frame, text that arrives late, a list over
several pages, picture-only buttons and Chinese-only pages. Everything in it is made up `[Simulated]`.
"""
from __future__ import annotations

import html
from urllib.parse import parse_qs

_NEWS = [("Career fair", "The career fair is on 3 Feb 2027 in the Jockey Club Auditorium."),
         ("Printing prices", "From 1 Jan 2027 black and white printing costs $0.40 a page."),
         ("Lost property", "Lost items are kept for 14 days at the Security Office, room AG001."),
         ("Pool closed", "The swimming pool is closed from 4 to 22 Jan 2027 for repairs."),
         ("Exchange talk", "The exchange talk for Year 1 students is on 20 Jan 2027 at 17:30 in Z209.")]
_ROOMS = [(f"GSR{n:02d}", f"{4 + n % 5} people", "Yes" if n in (7, 12) else "No") for n in range(1, 16)]


def _p(*lines: str) -> str:
    return "".join(f"<p>{html.escape(x)}</p>" for x in lines)


def _a(url: str, text: str) -> str:
    return f'<a href="{url}">{html.escape(text)}</a>'


def _table(rows: list[tuple[str, ...]]) -> str:
    return "<table>" + "".join("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in r) + "</tr>" for r in rows) + "</table>"


def _tabs(tabs: list[tuple[str, str]]) -> str:
    """Tabs as many portals build them: only the open one's text is on the page."""
    heads = "".join(f'<div role="tab" tabindex="0" onclick="pick({i})">{html.escape(t)}</div>' for i, (t, _) in enumerate(tabs))
    bodies = "".join(f'<div class="tb" style="display:{"block" if i == 0 else "none"}">{b}</div>' for i, (_, b) in enumerate(tabs))
    return (f'<div role="tablist">{heads}</div>{bodies}<script>function pick(n){{document.querySelectorAll(".tb")'
            '.forEach((e,i)=>e.style.display=i===n?"block":"none")}</script>')


def _pages(path: str, query: str) -> tuple[str, str] | None:
    if path == "/":
        cards = "".join(f"<section><h3>{html.escape(t)}</h3><p>News for students.</p>{_a(f'/n/{i}', 'Read more')}</section>"
                        for i, (t, _) in enumerate(_NEWS))
        return "Student portal", cards
    if path.startswith("/n/") and path[3:].isdigit() and int(path[3:]) < len(_NEWS):
        t, body = _NEWS[int(path[3:])]
        return t, _p(body)
    if path == "/fees":
        faq = [("How do I pay?", "Pay by PPS, bank transfer or at a 7-Eleven shop."),
               ("When is the Semester 2 tuition fee due?", "The Semester 2 tuition fee is due on 29 Jan 2027."),
               ("What if I pay late?", "A late charge of $350 is added.")]
        return "Fees and payment", "".join(f"<details><summary>{html.escape(q)}</summary>{_p(a)}</details>" for q, a in faq)
    if path == "/library":
        return "Library", _tabs([("Opening hours", _p("Monday to Friday 08:30 to 23:00.", "Saturday and Sunday 10:00 to 19:00.")),
                                 ("Borrowing", _p("Undergraduates can borrow 60 books for 30 days.", "The overdue fine is $1 a day for each book.")),
                                 ("Rooms", _p("See which group study rooms have a screen.") + _a("/library/rooms", "Group study rooms"))])
    if path == "/library/rooms":
        n = int((parse_qs(query).get("page") or ["1"])[0]) if (parse_qs(query).get("page") or ["1"])[0].isdigit() else 1
        rows = _ROOMS[(n - 1) * 5:n * 5]
        nxt = _a(f"/library/rooms?page={n + 1}", "Next") if n < 3 else ""
        return "Group study rooms", _table([("Room", "Size", "Has a screen"), *rows]) + f"<p>Page {n} of 3</p>" + nxt
    if path == "/results":
        return "My results", ("<p id='r'>Loading...</p><script>setTimeout(()=>{document.getElementById('r').innerHTML="
                              "'ABCT1301 Chemistry: B+<br>COMP1011 Programming: A-<br>GPA this semester: 3.52'},2500)</script>")
    if path == "/exams":
        return "Exam timetable", "<iframe src='/exams/frame' title='Exam list' width='600' height='300'></iframe>"
    if path == "/exams/frame":
        return "Exam list", _table([("Subject", "Date", "Place"), ("COMP1011", "6 May 2027 09:30", "Shaw Hall"),
                                    ("ABCT2326", "11 May 2027 14:00", "Main Gym"), ("ELC1012", "No exam", "-")])
    if path == "/hall":
        return "宿舍通知", _p("各位宿生：", "農曆新年期間（2027年2月4日至2月12日）宿舍照常開放。", "下學期宿費港幣7,850元，須於2027年1月15日或之前繳交。",
                            "訪客須於晚上11時前離開。")
    if path == "/clinic":
        return "Student clinic", _p("Bring your student card.", "A consultation costs $50 for students and $180 for visitors.") + \
            "<button type='button' onclick=\"document.getElementById('h').hidden=false\">Show opening hours</button>" \
            "<p id='h' hidden>Open Monday to Friday 09:00 to 17:15. Closed on Saturday.</p>"
    if path == "/me":
        return "My details", _table([("Student name", "Chan Tai Man"), ("Programme", "Radiography, Year 1"), ("Academic adviser", "Dr Susan Lai"),
                                     ("Adviser's office", "Y934")])
    return None


_MENU = (("/", "Home"), ("/library", "Library"), ("/fees", "Fees"), ("/results", "Results"), ("/exams", "Exams"), ("/hall", "宿舍"),
         ("/clinic", "Clinic"), ("/apply", "Apply"), ("/jobs", "Jobs"), ("/contact", "Contact"))


def render(path: str, query: str = "") -> str | None:
    """One page as HTML, or None when there is no such page."""
    page = _pages(path, query)
    if page is None:
        return None
    if path == "/exams/frame":
        return f"<!doctype html><html><head><title>{page[0]}</title></head><body>{page[1]}</body></html>"
    menu = "".join(f"<li>{_a(u, t)}</li>" for u, t in _MENU)
    banner = ("<div id='ck' role='dialog' aria-label='Cookies' style='position:fixed;bottom:0;left:0;right:0;background:#eee;padding:40px'>"
              "We use cookies to improve this site. <button type='button' onclick=\"document.getElementById('ck').remove()\">Accept all</button>"
              "<button type='button' onclick=\"document.getElementById('ck').remove()\">Only necessary</button></div>") if path == "/" else ""
    return (f"<!doctype html><html lang='en'><head><title>{html.escape(page[0])}</title></head><body><header><nav aria-label='Menu'><ul>{menu}</ul></nav>"
            "<a href='/me' aria-label='My details'><svg width='16' height='16'><circle cx='8' cy='8' r='7'/></svg></a></header>"
            f"<main><h1>{html.escape(page[0])}</h1>{page[1]}</main>{banner}</body></html>")
