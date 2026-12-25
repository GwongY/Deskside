"""Saved items a task found more than once, and whether their dates agree. Code only: no model compares dates.

Used when the owner asks whether repeated notices agree and the planner's reply does not say which ones it means."""
from __future__ import annotations

import re
from dataclasses import dataclass

from secretary.agent_loop.facts import _days, period
from secretary.agent_loop.schemas import TaskLedger

_ASKS_AGREE_RE = re.compile(
    r"\b(?:dis)?agree(?:s|d|ing|ment)?\b|\bconsistent\b|\bconflict(?:s|ing)?\b|\bcontradict(?:s|ory|ion|ions)?\b"
    r"|\bsame\s+dates?\b|\bdates?\s+(?:match|differ)\b|\u4e00\u81f4|\u77db\u76fe|\u885d\u7a81", re.I)
_REPEATED_RE = re.compile(
    r"\b(?:more\s+than\s+once|twice|repeat(?:s|ed|edly)?|duplicates?|duplicated|several\s+times|multiple\s+times|again)\b"
    r"|\u91cd\u8907|\u591a\u904e\u4e00\u6b21|\u591a\u65bc\u4e00\u6b21", re.I)
_SAYS_AGREE_RE = re.compile(r"\bagree(?:s|d|ment)?\b|\bconsistent\b|\bno\s+(?:contradictions?|conflicts?|conflicting)\b|\u4e00\u81f4", re.I)
_SAYS_NOT_RE = re.compile(r"\b(?:not|never|nor)\b|n['\u2019]t\b|\u5514|\u4e0d", re.I)
_COMPARED = "Saved items that appear more than once, compared by date:"
_SAVED_RE = re.compile(  # one line of the search tool
    r"- #(?P<id>\d+) \((?P<type>\w+)\)(?: \[(?P<course>[^\]\n]{1,40})\])? (?P<title>(?:(?! - #\d)[^\n]){1,200}?) \u2014 "
    r"(?P<day>\d{4}-\d{2}-\d{2})(?: (?P<time>\d{2}:\d{2}))?")
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_COMMON = frozenset(  # words that many unrelated notices share
    "a an and at by for from in of on or the to with your complete course day days deadline due event notice opportunity period "
    "registration registrations register reminder sem semester session student students subject submission submit year "
    "one two three".split())
_SAYS_NOTHING = frozenset("a an and at by for from in of on or the to with your deadline due event notice reminder one two three".split())
MAX_GROUPS = 6


@dataclass(frozen=True)
class SavedLine:
    id: int
    type: str
    course: str
    title: str
    day: str
    time: str
    quote: str = ""  # the words of the notice the item was taken from

    @property
    def when(self) -> str:
        return f"{self.day} {self.time}".strip()


def asks_if_they_agree(text: str) -> bool:
    return _ASKS_AGREE_RE.search(text or "") is not None


def asks_about_repeats(text: str) -> bool:
    """Whether things that turn up more than once agree: a question about the saved items as a whole."""
    return asks_if_they_agree(text) and _REPEATED_RE.search(text or "") is not None


def _all_dated(answer: str, ledger: TaskLedger, also: str) -> bool:
    """True when every item in an agreeing repeat group appears in some clause together with its own day and month."""
    clauses = re.split(r"(?<=[.!?;])\s+|\n+", answer or "")
    clause_info = [
        (c, {(d, mo) for d, mo, _ in _days(c)})
        for c in clauses
        if "#" in c
    ]
    groups = repeat_groups(saved_lines(ledger, also))
    for g in groups[:MAX_GROUPS]:
        for part in _like_with_like(g):
            for x in part:
                want = (int(x.day[8:10]), int(x.day[5:7]))
                pat = re.compile(rf"#{x.id}(?!\d)")
                if not any(pat.search(c) and want in days for c, days in clause_info):
                    return False
    return True


def with_comparison(answer: str, ledger: TaskLedger, also: str = "") -> str:
    """The reply with the comparison made by code first. A reply that says things agree where dates differ is dropped, and
    one that names every repeated item with its date, all of them agreeing, stays as it is. `also`: further saved lines to compare."""
    compared = compare_repeats(ledger, also)
    if not compared.startswith(_COMPARED):
        return answer
    differ = "**Dates differ:**" in compared
    if differ and any(_SAYS_AGREE_RE.search(s) and not _SAYS_NOT_RE.search(s) for s in re.split(r"(?<=[.!?;])\s+|\n+", answer or "")):
        return compared
    if not differ and all(n in (answer or "") for n in re.findall(r"#\d+", compared)) and _all_dated(answer, ledger, also):
        return answer
    return f"{compared}\n\n{answer}".strip()


def saved_lines(ledger: TaskLedger, also: str = "") -> list[SavedLine]:
    """Each dated saved item the searches of this task listed, once, in id order."""
    found: dict[int, SavedLine] = {}
    for text in [*(e.observation or "" for e in ledger.entries if e.tool == "search" and e.status == "ok"), also]:
        lines = list(_SAVED_RE.finditer(text))
        for m, after in zip(lines, [*lines[1:], None]):
            rest = text[m.end():after.start() if after else len(text)]
            quote = rest.split('says: "', 1)[1].strip().rstrip('"') if 'says: "' in rest else ""
            found.setdefault(int(m["id"]), SavedLine(int(m["id"]), m["type"], (m["course"] or "").strip(),
                                                     " ".join(m["title"].split()), m["day"], m["time"] or "", quote))
    return [found[k] for k in sorted(found)]


def _words(title: str) -> list[str]:
    return re.findall(r"[a-z]+|\d+|[\u4e00-\u9fff]{2}", title.lower())


def _numbered(words: list[str]) -> dict[str, str]:
    """"Quiz 2" -> {"quiz": "2"}: what tells two tasks with the same words apart."""
    return {a: b for a, b in zip(words, words[1:]) if b.isdigit() and not a.isdigit() and len(b) < 4 and a not in _COMMON}


def _apart(a: SavedLine, b: SavedLine) -> bool:
    """Certainly two things: another course, another number (Quiz 1, Quiz 2) or another month in the title."""
    if a.course and b.course and a.course.casefold() != b.course.casefold():
        return True
    wa, wb = _words(a.title), _words(b.title)
    na, nb = _numbered(wa), _numbered(wb)
    if any(na[k] != nb[k] for k in na.keys() & nb.keys()):
        return True
    ma, mb = ({w[:3] for w in ws if len(w) > 2 and w[:3] in _MONTHS and re.fullmatch(
        r"(?:jan|feb|mar|apr|may|jun|jul|aug|sept?|oct|nov|dec)|(?:january|february|march|april|june|july|august|september|"
        r"october|november|december)", w)} for ws in (wa, wb))
    return bool(ma and mb and ma != mb)


def same_notice(a: SavedLine, b: SavedLine) -> bool:
    """Two saved items about one thing: nearly the same title, or titles that fit and notices that give the same period.
    Sharing a course or a subject is not enough: choosing a subject and registering for it are two tasks."""
    if _apart(a, b):
        return False
    wa, wb = _words(a.title), _words(b.title)
    sa, sb = ({w for w in ws if w not in _COMMON and not w.isdigit() and len(w) > 1} for ws in (wa, wb))
    shared = len(sa & sb)
    if shared and (sa == sb or (shared >= 2 and shared / len(sa | sb) >= 0.65)):
        return True
    when = period(a.quote)
    return when is not None and when == period(b.quote) and bool((set(wa) & set(wb)) - _SAYS_NOTHING) and bool(
        shared or not sa or not sb)


def repeat_groups(items: list[SavedLine]) -> list[list[SavedLine]]:
    """Items that belong together, two or more in each group: each is about the same thing as another one in it, and
    none is certainly something else."""
    groups: list[list[SavedLine]] = []
    for it in items:
        near = [g for g in groups if any(same_notice(it, x) for x in g) and not any(_apart(it, x) for x in g)]
        if not near:
            groups.append([it])
            continue
        near[0].append(it)
        for g in near[1:]:  # the new item links two groups
            if not any(_apart(x, y) for x in near[0] for y in g):
                near[0].extend(g)
                groups.remove(g)
    return [sorted(g, key=lambda x: x.id) for g in groups if len(g) > 1]


def _more(part: list[SavedLine]) -> str:
    """For items whose dates differ: which of them do agree, and whether they are the two ends of one period."""
    by_day: dict[str, list[str]] = {}
    for x in part:
        by_day.setdefault(x.when, []).append(f"#{x.id}")
    said = [f"{', '.join(ids[:-1])} and {ids[-1]} agree on {day}." for day, ids in by_day.items() if len(ids) > 1]
    days = {(int(x.day[8:]), int(x.day[5:7])) for x in part}
    if len(days) == 2 and any(set(p) == days for x in part if (p := period(x.quote))):
        first, last = sorted({x.day for x in part})
        said.append(f"The notice gives a period: {first} is its first day and {last} its last.")
    return " " + " ".join(said) if said else ""


def _agree(a: SavedLine, b: SavedLine) -> bool:
    return a.day == b.day and (not a.time or not b.time or a.time == b.time)  # a day without a time has no clock to compare


def _like_with_like(group: list[SavedLine]) -> list[list[SavedLine]]:
    """Deadlines against deadlines, events against events; what is left over is compared together."""
    by_kind: dict[str, list[SavedLine]] = {}
    for x in group:
        by_kind.setdefault(x.type, []).append(x)
    single = [x for v in by_kind.values() if len(v) == 1 for x in v]
    return [v for v in by_kind.values() if len(v) > 1] + ([single] if len(single) > 1 else [])


def compare_repeats(ledger: TaskLedger, also: str = "") -> str:
    """One line per repeated notice with every item and date in it, or "" when no search listed a dated item."""
    items = saved_lines(ledger, also)
    if not items:
        return ""
    groups = repeat_groups(items)
    if not groups:
        return f"I compared the {len(items)} dated saved items I found. None of them is about the same thing as another, so there is nothing to compare."
    out: list[str] = []
    for g in groups[:MAX_GROUPS]:
        for part in _like_with_like(g):
            kinds = sorted({x.type for x in part})
            if all(_agree(a, b) for i, a in enumerate(part) for b in part[i + 1:]):
                verdict = "Dates agree"
            elif len(kinds) == 1:
                verdict = "Dates differ"
            else:
                verdict = f"Different dates, for different things ({' and '.join(kinds)})"
            out.append(f"- **{verdict}:** " + "; ".join(f"#{x.id} {x.title[:90]} ({x.type}, {x.when})" for x in part))
            if verdict == "Dates differ" and (more := _more(part)):
                out[-1] += "." + more
    more = len(groups) - MAX_GROUPS
    if more > 0:
        out.append(f"- and {more} more")
    return _COMPARED + "\n" + "\n".join(out)
