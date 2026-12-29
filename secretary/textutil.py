"""Token estimates, canonical grounding normalization, and chunking for EN/TC text."""
from __future__ import annotations

import re
from urllib.parse import parse_qsl, unquote, urlencode, urlparse, urlunparse

SMALL_NUMBERS_EN = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}

_CJK = re.compile(r"[⺀-鿿가-힯豈-﫿＀-￯]")
_UNICODE_SPACES = re.compile(r"[\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000\t]+")
_SMART_SINGLE = re.compile(r"[\u2018\u2019\u201a\u201b]")
_SMART_DOUBLE = re.compile(r"[\u201c\u201d\u201e\u201f]")
_DASHES = re.compile(r"[\u2013\u2014\u2015\u2212]")
_URL_RE = re.compile(r"https?://[^\s<>\"'\]\)]+")
_LIST_BULLET_RE = re.compile(r"^(?:[-*•·]\s+|\d+[.)]\s+|\([0-9a-zA-Z]+\)\s+|[a-zA-Z]\)\s+)")
_GROUND_CRITICAL_RE = re.compile(r"[A-Z]{2,5}\d{3,4}[A-Z]?|\d+(?:[:./-]\d+)*")
_TRACKING_EXACT = frozenset({"mc_cid", "mc_eid", "fbclid", "gclid", "sdata", "reserved"})


def _clean_url(raw_url: str) -> str:
    """Unwrap Outlook SafeLinks and strip tracking query parameters."""
    trailing = ""
    url = raw_url
    while url and url[-1] in ".,;:!?)":
        trailing = url[-1] + trailing
        url = url[:-1]
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if host.endswith(".safelinks.protection.outlook.com") or host == "safelinks.protection.outlook.com":
            params = dict(parse_qsl(parsed.query, keep_blank_values=True))
            inner = params.get("url")
            if inner:
                url = unquote(inner)
                parsed = urlparse(url)
        kept_qs = [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=True)
            if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_EXACT
        ]
        cleaned = urlunparse(parsed._replace(query=urlencode(kept_qs)))
        return cleaned + trailing
    except ValueError:
        return raw_url


def normalize_for_grounding(text: str) -> str:
    """Canonicalize whitespace, smart quotes/dashes, SafeLinks, and hard line wraps."""
    if not text:
        return ""
    s = text.replace("\r\n", "\n").replace("\r", "\n")
    s = _UNICODE_SPACES.sub(" ", s)
    s = _SMART_SINGLE.sub("'", s)
    s = _SMART_DOUBLE.sub('"', s)
    s = _DASHES.sub("-", s)
    s = _URL_RE.sub(lambda m: _clean_url(m.group(0)), s)

    paragraphs = re.split(r"\n{2,}", s)
    out_paragraphs: list[str] = []
    for para in paragraphs:
        lines = [re.sub(r" {2,}", " ", ln).strip() for ln in para.splitlines()]
        lines = [ln for ln in lines if ln]
        if not lines:
            continue
        merged: list[str] = [lines[0]]
        for ln in lines[1:]:
            if _LIST_BULLET_RE.match(ln):
                merged.append("\n" + ln)
            else:
                merged.append(" " + ln)
        out_paragraphs.append("".join(merged))
    return "\n\n".join(out_paragraphs)


def verify_quote_tokens(quote: str, source_text: str) -> bool:
    """Verify quote appears in source_text preserving whitespace-normalized tokens and numbers/codes."""
    norm_q = normalize_for_grounding(quote).strip()
    if len(norm_q) < 3:
        return False
    tokens = norm_q.split()
    if not tokens:
        return False
    norm_src = normalize_for_grounding(source_text)
    if not norm_src:
        return False

    pattern_parts = [
        re.sub(r"([。！？：；，、])", r"\1\\s*", re.escape(tok))
        for tok in tokens
    ]
    pattern = r"\s+".join(pattern_parts)
    if tokens[0][0].isdigit():
        pattern = r"(?<!\d)" + pattern
    if tokens[-1][-1].isdigit():
        pattern = pattern + r"(?!\d)"

    expected_critical = _GROUND_CRITICAL_RE.findall(norm_q.upper())
    for match in re.finditer(pattern, norm_src, flags=re.IGNORECASE):
        span_critical = _GROUND_CRITICAL_RE.findall(match.group(0).upper())
        if span_critical == expected_critical:
            return True
    return False


def estimate_tokens(text: str) -> float:
    """Rough count: a CJK character is about one token, other text about four characters per token."""
    cjk = len(_CJK.findall(text))
    return cjk + (len(text) - cjk) / 4


def longest_prefix_within(text: str, budget: float) -> int:
    """Length of the longest prefix of `text` whose estimate is <= budget."""
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if estimate_tokens(text[:mid]) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return lo


def chunk_by_tokens(text: str, *, budget: int, overlap: int) -> list[str]:
    """Split text into pieces of at most ~budget tokens, cutting at a line break where possible,
    with ~overlap tokens repeated between pieces so an item on a boundary is seen whole."""
    if overlap >= budget:
        raise ValueError("overlap must be smaller than budget")
    if estimate_tokens(text) <= budget:
        return [text]
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = start + longest_prefix_within(text[start:], budget)
        if end < len(text):
            cut = text.rfind("\n", start + (end - start) // 2, end)  # prefer a line break in the back half
            if cut != -1:
                end = cut + 1
        end = max(end, start + 1)
        piece = text[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(text):
            break
        back = longest_prefix_within(text[start:end][::-1], overlap)  # step back ~overlap tokens
        start = max(end - back, start + 1)
    return chunks
