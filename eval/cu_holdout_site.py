"""A fifth pretend site, for `agent_speed.py --tasks holdout`: written before the smart planner and never tuned on.

An everyday, non-school site (a housing estate's residents' page): two filter pages, two questions the site does not
answer, one Chinese-only page and one answer spread over two pages. Everything in it is made up `[Simulated]`.
"""
from __future__ import annotations

import html
import json

_MENU = (("/", "Home"), ("/ferry", "Ferry times"), ("/courts", "Sports courts"), ("/notices", "Notices"), ("/fees", "Management fee"),
         ("/shops", "Shops"), ("/water", "停水通知"), ("/clubhouse", "Clubhouse"), ("/contact", "Contact us"))


def _p(*lines: str) -> str:
    return "".join(f"<p>{html.escape(x)}</p>" for x in lines)


def _a(url: str, text: str) -> str:
    return f'<a href="{url}">{html.escape(text)}</a>'


def _filters(boxes: list[tuple[str, list[str]]], button: str, answers: dict[str, str], none: str) -> str:
    """Drop-down lists and one button; the answer shows only for the right choices, joined with |."""
    out = ""
    for i, (label, options) in enumerate(boxes):
        opts = "<option value=''>Choose...</option>" + "".join(f"<option>{html.escape(o)}</option>" for o in options)
        out += f"<label for='b{i}'>{html.escape(label)}</label><select id='b{i}' aria-label='{html.escape(label)}'>{opts}</select>"
    return (out + f"<button type='button' onclick='go()'>{html.escape(button)}</button><div id='out'></div><script>"
            f"const A={json.dumps(answers)};function go(){{const k=[...document.querySelectorAll('select')].map(e=>e.value).join('|');"
            f"document.getElementById('out').textContent=A[k]||{json.dumps(none)}}}</script>")


def _page(path: str) -> tuple[str, str] | None:
    if path == "/":
        return "Harbour Garden residents", _p("Welcome home. Choose a page from the menu.")
    if path == "/ferry":
        return "Ferry times", _p("Choose the pier and the day, then press Show sailings.") + _filters(
            [("Pier", ["Central", "Mui Wo"]), ("Day", ["Monday to Friday", "Saturday", "Sunday"])], "Show sailings",
            {"Mui Wo|Sunday": "Last ferry from Mui Wo on Sunday: 23:30. First ferry: 06:20.",
             "Mui Wo|Saturday": "Last ferry from Mui Wo on Saturday: 23:50. First ferry: 05:55.",
             "Central|Sunday": "Last ferry from Central on Sunday: 23:59. First ferry: 06:10."}, "No sailings for that choice.")
    if path == "/courts":
        return "Sports courts", _p("Choose the sport, the block and the time of day, then press Check.") + _filters(
            [("Sport", ["Badminton", "Table tennis"]), ("Block", ["Block A", "Block C"]), ("Time", ["Morning", "Evening"])], "Check",
            {"Badminton|Block C|Evening": "Free: Court 3, 19:00 to 20:00, $62 an hour.",
             "Badminton|Block A|Evening": "Fully booked.", "Table tennis|Block C|Evening": "Free: Table 1, 18:00."}, "Nothing found.")
    if path == "/notices":
        return "Notices", "<ul>" + "".join(f"<li>{_a(u, t)}</li>" for u, t in (
            ("/notices/lift", "Lift repair in Tower 2"), ("/notices/market", "Weekend market"), ("/notices/pest", "Pest control"))) + "</ul>"
    if path == "/notices/lift":
        return "Lift repair in Tower 2", _p("Lift B in Tower 2 is closed from 11 to 15 January 2027.", "Please use Lift A.")
    if path == "/notices/market":
        return "Weekend market", _p("The weekend market is on 23 January 2027 on the podium.") + _a("/notices/market/stalls", "Stall details")
    if path == "/notices/market/stalls":
        return "Stall details", _p("A stall costs $180 for the day.", "Tell the office by 16 January 2027. Office phone: 2555 0142.")
    if path == "/notices/pest":
        return "Pest control", _p("Pest control visits the gardens every second Tuesday.")
    if path == "/fees":
        return "Management fee", _p("The management fee is $1,940 a month.", "Pay before the 10th of each month at the office or by FPS.")
    if path == "/shops":
        return "Shops", _p("Bakery, ground floor: 07:00 to 20:00.", "Laundry, ground floor: 09:00 to 19:00.", "Supermarket, first floor: 08:00 to 22:30.")
    if path == "/water":
        return "停水通知", _p("第三座將於2027年1月14日（星期四）上午9時至下午4時暫停食水供應。", "請住戶預先儲水。查詢請致電管理處。")
    if path == "/clubhouse":
        return "Clubhouse", _p("The gym is open 06:30 to 22:00.", "Residents can bring two guests.", "The reading room closes at 21:00.")
    if path == "/contact":
        return "Contact us", _p("Management office: ground floor, Tower 1.", "Phone 2555 0142, every day 09:00 to 18:00.")
    return None


def render(path: str, query: str = "") -> str | None:
    """One page as HTML, or None when there is no such page."""
    page = _page(path)
    if page is None:
        return None
    menu = "".join(f"<li>{_a(u, t)}</li>" for u, t in _MENU)
    return (f"<!doctype html><html lang='en'><head><title>{html.escape(page[0])}</title></head><body><nav aria-label='Menu'><ul>{menu}</ul></nav>"
            f"<main><h1>{html.escape(page[0])}</h1>{page[1]}</main></body></html>")
