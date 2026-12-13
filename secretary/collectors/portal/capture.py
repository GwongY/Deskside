"""Page capture for the generic reader (docs/PORTAL_READER_SPEC.md section 5.1). Pure code: HTML in, text out.

For one frame's HTML:
- CSS-hidden elements, HTML comments, `hidden` and `aria-hidden="true"` elements are removed first
  (safety/untrusted.strip_hidden_content), so hidden text never becomes page text and a hidden link is never
  a candidate; a hidden instruction leaves its [STRIPPED_HIDDEN_HTML] mark in the text for the AgentGraph.
- Text keeps tables as tables: each row becomes "| cell | cell |", so a timetable or exam schedule keeps its
  columns. Tables are also returned as rows of cells (for the grades table reader).
- Links and menu items are collected as RawLinks with their visible text, title, aria-label, role, whether
  they sit inside a <form> and their type. links.py decides which of them are safe.
- <frame> and <iframe> sources are returned (resolved), so the reader can read every allowed frame.
Nothing here opens a page or runs a script.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urldefrag, urljoin

from secretary.collectors.cdp import has_visible_password_field
from secretary.safety.untrusted import strip_hidden_content

MAX_TEXT_CHARS = 30_000
MAX_LINKS = 400
MAX_CELL_CHARS = 200
LINK_ROLES = ("link", "tab", "menuitem", "treeitem")
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track",
         "wbr", "frame"}
_SKIP = {"script", "style", "noscript", "template", "svg", "select", "textarea", "option"}
_BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "blockquote", "section",
          "article", "header", "footer", "nav", "aside", "main", "dl", "dt", "dd", "pre", "form", "fieldset",
          "legend", "label", "caption", "hr", "address", "details", "summary", "figure", "figcaption"}
_WS = re.compile(r"[ \t\r\f\v\xa0]+")


@dataclass(frozen=True)
class RawLink:
    """One clickable thing on a page, as seen in its HTML. Not yet checked: see links.safe_links."""

    href: str | None  # absolute URL, or None for a menu item / tab with no href
    text: str
    title: str = ""
    aria_label: str = ""
    role: str = "link"  # "link" for <a href>, else the element's role attribute, or its tag for buttons
    tag: str = "a"
    in_form: bool = False
    type_attr: str = ""
    frame_url: str = ""  # the frame the link was found in ("" = the main frame)
    raw_href: str = ""  # the href as written (javascript:..., #...), for the javascript rule


@dataclass
class PageCapture:
    url: str
    title: str = ""
    heading: str = ""
    text: str = ""
    links: list[RawLink] = field(default_factory=list)
    frames: list[str] = field(default_factory=list)
    tables: list[list[list[str]]] = field(default_factory=list)
    has_password: bool = False
    hidden_attack: bool = False  # hidden HTML carried instruction-like text (it is marked in `text`)


def _clean(text: str) -> str:
    return _WS.sub(" ", unescape(text or "")).strip()


class _Parser(HTMLParser):
    def __init__(self, base_url: str, frame_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base = base_url
        self.frame_url = frame_url
        self.parts: list[str] = []
        self.title = ""
        self.heading = ""
        self.links: list[RawLink] = []
        self.frames: list[str] = []
        self.tables: list[list[list[str]]] = []
        self._skip: list[str] = []  # open tags whose content is not page text
        self._hidden: list[str] = []  # open tags that are hidden (hidden / aria-hidden)
        self._form = 0
        self._in_title = False
        self._h1: list[str] | None = None
        self._links: list[dict] = []  # open link-like elements (stack)
        self._tables: list[list[list[list[str]]]] = []  # stack of tables: rows of cells of text parts

    # ---- helpers

    def _emit(self, text: str) -> None:
        if self._tables and self._tables[-1] and self._tables[-1][-1]:
            self._tables[-1][-1][-1].append(text)
        else:
            self.parts.append(text)

    def _resolve(self, href: str) -> str | None:
        h = (href or "").strip()
        if not h or h.startswith("#") or h.lower().startswith(("javascript:", "mailto:", "tel:", "data:", "file:")):
            return None
        try:
            return urldefrag(urljoin(self.base, h))[0]
        except ValueError:
            return None

    # ---- parser callbacks

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        a = {k.lower(): (v or "") for k, v in attrs}
        void = tag in _VOID
        if self._hidden or self._skip:
            if not void:
                (self._hidden if self._hidden else self._skip).append(tag)
            return
        if "hidden" in a or a.get("aria-hidden", "").lower() == "true" or (tag == "input" and
                                                                             a.get("type", "").lower() == "hidden"):
            if not void:
                self._hidden.append(tag)
            return
        if tag in _SKIP:
            if not void:
                self._skip.append(tag)
            return
        if tag == "title":
            self._in_title = True
            return
        if tag in ("frame", "iframe"):
            src = self._resolve(a.get("src", ""))
            if src and src not in self.frames:
                self.frames.append(src)
            return
        if tag == "form":
            self._form += 1
        if tag == "h1" and self._h1 is None and not self.heading:
            self._h1 = []
        if tag == "table":
            self._tables.append([])
        elif tag == "tr" and self._tables:
            self._tables[-1].append([])
        elif tag in ("td", "th") and self._tables:
            if not self._tables[-1]:
                self._tables[-1].append([])
            self._tables[-1][-1].append([])
        elif tag in _BLOCK:
            self._emit("\n")
        role = a.get("role", "").lower().strip()
        is_button = tag == "button" or (tag == "input" and a.get("type", "").lower() in ("submit", "button", "image",
                                                                                           "reset"))
        if (tag == "a" and ("href" in a or role in LINK_ROLES)) or role in LINK_ROLES or is_button:
            if is_button and tag == "input":  # a void element: its label is its value
                self._add_link(tag, a, a.get("value", ""), is_button=True)
                return
            if not void:
                self._links.append({"tag": tag, "attrs": a, "depth": 0, "text": [], "button": is_button,
                                    "in_form": self._form > 0})
        for lk in self._links:
            if lk["tag"] == tag and not void:
                lk["depth"] += 1

    def handle_startendtag(self, tag: str, attrs) -> None:  # noqa: ANN001
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:  # "<div/>": opened and closed at once
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if self._hidden:
            if tag == self._hidden[-1]:
                self._hidden.pop()
            return
        if self._skip:
            if tag == self._skip[-1]:
                self._skip.pop()
            return
        if tag == "title":
            self._in_title = False
            return
        if tag == "form":
            self._form = max(0, self._form - 1)
        if tag == "h1" and self._h1 is not None:
            self.heading = _clean(" ".join(self._h1))[:200]
            self._h1 = None
        for lk in list(self._links):
            if lk["tag"] == tag:
                lk["depth"] -= 1
                if lk["depth"] <= 0:
                    self._links.remove(lk)
                    self._add_link(tag, lk["attrs"], " ".join(lk["text"]), is_button=lk["button"],
                                   in_form=lk["in_form"])
        if tag == "table" and self._tables:
            rows = self._tables.pop()
            table = [[_clean(" ".join(cell))[:MAX_CELL_CHARS] for cell in row] for row in rows]
            table = [r for r in table if any(c for c in r)]
            if table:
                self.tables.append(table)
                lines = "\n".join("| " + " | ".join(r) + " |" for r in table)
                self._emit("\n" + lines + "\n")
        elif tag in ("td", "th", "a", "span"):
            self._emit(" ")
        elif tag in _BLOCK:
            self._emit("\n")

    def handle_data(self, data: str) -> None:
        if self._hidden or self._skip:
            return
        if self._in_title:
            self.title += data
            return
        if self._h1 is not None:
            self._h1.append(data)
        for lk in self._links:
            lk["text"].append(data)
        self._emit(data)

    def _add_link(self, tag: str, a: dict, text: str, *, is_button: bool, in_form: bool | None = None) -> None:
        if len(self.links) >= MAX_LINKS:
            return
        role = a.get("role", "").lower().strip()
        if is_button:
            role = role if role in LINK_ROLES else "button"
        elif not role:
            role = "link"
        raw_href = a.get("href", "")
        self.links.append(RawLink(
            href=self._resolve(raw_href) if tag == "a" else None, text=_clean(text)[:200],
            title=_clean(a.get("title", ""))[:200], aria_label=_clean(a.get("aria-label", ""))[:200],
            role=role, tag=tag, in_form=self._form > 0 if in_form is None else in_form,
            type_attr=a.get("type", "").lower().strip(), frame_url=self.frame_url, raw_href=raw_href.strip()[:300]))


def _tidy(text: str) -> str:
    lines = [_WS.sub(" ", ln).strip() for ln in text.splitlines()]
    out: list[str] = []
    for ln in lines:
        if ln or (out and out[-1]):
            out.append(ln)
    return "\n".join(out).strip()


def capture_html(html: str, url: str, *, frame_url: str = "") -> PageCapture:
    """One frame's HTML as a PageCapture. `url` resolves relative links; `frame_url` labels the links' frame."""
    cleaned, _fragments, hits = strip_hidden_content(html or "")
    p = _Parser(url, frame_url)
    try:
        p.feed(cleaned)
        p.close()
    except Exception:  # noqa: BLE001 - malformed HTML: keep what was parsed
        pass
    for lk in list(p._links):  # unclosed link elements at the end of the page
        p._add_link(lk["tag"], lk["attrs"], " ".join(lk["text"]), is_button=lk["button"], in_form=lk["in_form"])
    text = _tidy("".join(p.parts))[:MAX_TEXT_CHARS]
    return PageCapture(url=url, title=_clean(p.title)[:300], heading=p.heading, text=text, links=p.links,
                       frames=p.frames, tables=p.tables, has_password=has_visible_password_field(cleaned),
                       hidden_attack=hits > 0)
