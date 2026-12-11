"""Deterministic "did you mean" suggestions for the chat when no model can route the message.

The keyword router (`service._heuristic_route`) only understands a fixed set of phrasings. When a
message lands on `general_help` (typo, odd wording, a language mix), this module scores it against
a fixed list of example prompts that the keyword router is known to route correctly
(`tests/test_chat_suggest.py` checks every prompt against the router) and returns the 2-3 nearest.

- English: token overlap with typo tolerance (`difflib` ratio per word, against the prompt's words
  and a few alias words), blended with a whole-string ratio.
- Chinese / Cantonese: overlap of character bigrams, since there are no spaces to split on.
- No model, no data, no network. The returned strings always come from the fixed list below, never
  from the student's text, so nothing the student (or a pasted email) wrote can come back out.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Literal, NamedTuple

MAX_SUGGESTIONS = 3
MIN_SCORE = 0.5     # below this, nothing is "close"
WORD_MATCH = 0.75   # a typo'd word counts when its difflib ratio is at least this

_CJK = re.compile(r"[一-鿿]")
_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset("""
a an the my me i we you is are was do does did have has any some to of for on in at by and or it
this that these those what whats which when where how can could would please pls show tell give
about with next
""".split())
# ZH filler that carries no topic ("有冇", "幫我", "咩", ...)
_ZH_FILLER = frozenset("嘅啦喎咩呀嘢呢吖㗎既的了嗎吗我你佢")


class Candidate(NamedTuple):
    prompt: str
    lang: Literal["en", "zh-HK"]
    aliases: str  # extra words that also describe the prompt (never shown)


# Every prompt here must be routed to the matching intent by `_heuristic_route` (test-enforced).
CANDIDATES: tuple[Candidate, ...] = (
    Candidate("What's due this week?", "en", "deadlines deadline due homework assignments assignment submit week weekly"),
    Candidate("What's due today?", "en", "deadlines deadline due today homework assignments tonight"),
    Candidate("Any deadlines next week?", "en", "deadlines deadline due next week coming upcoming"),
    Candidate("Which deadlines moved?", "en", "deadlines deadline moved changed postponed extended rescheduled"),
    Candidate("Plan my study week", "en", "plan study schedule timetable revise revision crunch exam"),
    Candidate("Any hackathons or competitions coming up?", "en",
              "opportunities opportunity hackathon hackathons competition competitions contest events"),
    Candidate("Any scholarships or internships?", "en",
              "opportunities scholarship scholarships internship internships exchange jobs"),
    Candidate("Show my finance summary", "en", "finance vault bank spending money balance"),
    Candidate("Any bills due?", "en", "bills bill finance payments payment rent fees"),
    Candidate("Draft a question to my lecturer about the lab report", "en",
              "draft email write lecturer professor question ask message letter"),
    Candidate("Add the lab report to my calendar", "en", "calendar ics export event reminder"),
    Candidate("Done with the lab report", "en", "done finished completed complete tick"),
    Candidate("Snooze the lab report for a day", "en", "snooze remind later postpone reminder"),
    Candidate("Run a privacy compliance report", "en", "pcpd pdpo compliance audit privacy data protection"),
    Candidate("今個禮拜有咩要交？", "zh-HK", "功課 死線 交 到期 星期 週 周 作業"),
    Candidate("今日有咩要交？", "zh-HK", "功課 死線 交 到期 今天 今日 聽日"),
    Candidate("下星期有咩死線？", "zh-HK", "功課 死線 交 到期 下週 下周 下個星期"),
    Candidate("幫我排溫書時間表", "zh-HK", "溫書 時間表 計劃 讀書 復習 考試"),
    Candidate("有冇比賽或者實習？", "zh-HK", "比賽 實習 機會 獎學金 黑客松"),
    Candidate("有冇獎學金？", "zh-HK", "獎學金 機會 比賽 實習"),
    Candidate("今個月使費幾多？", "zh-HK", "使費 開支 銀行 賬單 帳單 錢"),
    Candidate("幫我擬封信問lecturer", "zh-HK", "擬 寫信 草稿 教授 老師 問"),
    Candidate("加入日曆", "zh-HK", "日曆 行事曆 日历 提醒"),
)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").casefold().replace("'", "").replace("’", "")).strip()


def _words(text: str) -> list[str]:
    return [w for w in _WORD.findall(_norm(text)) if w not in _STOP and len(w) > 1]


def _bigrams(text: str) -> set[str]:
    chars = [c for c in text if _CJK.match(c) and c not in _ZH_FILLER]
    return {a + b for a, b in zip(chars, chars[1:])}


def _en_score(query: str, cand: Candidate) -> float:
    q_words = _words(query)
    if not q_words:
        return 0.0
    c_words = set(_words(cand.prompt + " " + cand.aliases))
    total = 0.0
    for w in q_words:
        best = 0.0
        for cw in c_words:
            if w == cw:
                best = 1.0
                break
            r = SequenceMatcher(None, w, cw).ratio()
            if r > best:
                best = r
        if best >= WORD_MATCH:
            total += best
    token_score = total / len(q_words)
    whole = SequenceMatcher(None, _norm(query), _norm(cand.prompt)).ratio()
    return 0.8 * token_score + 0.2 * whole if token_score else 0.0


def _zh_score(query: str, cand: Candidate) -> float:
    q = _bigrams(query)
    if not q:
        return 0.0
    c = _bigrams(cand.prompt)
    both = _bigrams(cand.prompt + cand.aliases.replace(" ", ""))
    prompt_dice = 2 * len(q & c) / (len(q) + len(c)) if c else 0.0
    # share of the student's own bigrams that fall anywhere in the prompt or its alias words
    cover = len(q & both) / len(q)
    return max(prompt_dice, 0.8 * cover if len(q & both) >= 2 else 0.0)


def suggest_prompts(text: str, lang: Literal["en", "zh-HK"] | None = None,
                    limit: int = MAX_SUGGESTIONS) -> list[str]:
    """Up to `limit` fixed example prompts nearest to `text`, best first; empty when none is close."""
    text = (text or "")[:300]
    has_zh = bool(_CJK.search(text))
    want = lang or ("zh-HK" if has_zh else "en")
    scored: list[tuple[float, int, str]] = []
    for idx, cand in enumerate(CANDIDATES):
        if cand.lang != want:
            continue
        score = _zh_score(text, cand) if want == "zh-HK" else _en_score(text, cand)
        if score >= MIN_SCORE:
            scored.append((score, idx, cand.prompt))
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [p for _s, _i, p in scored[:max(0, min(limit, MAX_SUGGESTIONS))]]


def did_you_mean(suggestions: list[str], lang: Literal["en", "zh-HK"]) -> str:
    """The help-card text for a non-empty suggestion list."""
    lead = "你係咪想問：" if lang == "zh-HK" else "Did you mean: "
    return lead + " / ".join(f"「{s}」" if lang == "zh-HK" else f'"{s}"' for s in suggestions)
