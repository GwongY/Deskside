"""Token estimates and chunking that work for English and Chinese text alike."""
from __future__ import annotations

import re

_CJK = re.compile(r"[⺀-鿿가-힯豈-﫿＀-￯]")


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
