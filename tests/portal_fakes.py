"""A fake browser for the portal reader tests: serves tests/fixtures/portal/<site>/ like a Playwright page.

It models what the reader relies on: page.route (every request goes through the reader's guard first),
goto, frames (framesets and iframes load their own documents through the route too), get_by_role(...).click()
on menu items that navigate a frame through `data-go` / `data-target`, context.request.get for files,
HTTP redirects that the route does not see (as in Playwright), and new tabs. Every call is logged.
Methods the reader must never use (fill, type, press, evaluate, set_input_files, ...) exist here on purpose:
they log a FORBIDDEN entry, and the tests assert the log has none.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlsplit

FIXTURES = Path(__file__).parent / "fixtures" / "portal"
HOST = "estudent.example.edu"
BASE = f"https://{HOST}/"

_FRAME_RE = re.compile(r"<(?:frame|iframe)\b[^>]*>", re.I)
_FRAME_SRC_RE = re.compile(r"\bsrc\s*=\s*\"([^\"]+)\"", re.I)
_FRAME_NAME_RE = re.compile(r"\bname\s*=\s*\"([^\"]*)\"", re.I)


def pdf_bytes(text: str) -> bytes:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    data = doc.tobytes()
    doc.close()
    return data


@dataclass
class FakeSite:
    """URL -> HTML (or bytes for files). `redirects`: URL -> URL, followed without the route seeing it."""

    pages: dict[str, str] = field(default_factory=dict)
    files: dict[str, bytes] = field(default_factory=dict)
    redirects: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dir(cls, name: str = "estudent", base: str = BASE) -> "FakeSite":
        site = cls()
        root = FIXTURES / name
        for p in sorted(root.rglob("*")):
            if p.is_dir():
                continue
            rel = p.relative_to(root).as_posix()
            if p.suffix == ".html":
                site.pages[base + rel] = p.read_text(encoding="utf-8")
            else:
                site.files[base + rel] = p.read_bytes()
        site.files[base + "files/exam-rules.pdf"] = pdf_bytes(
            "Examination rules: bring your student card. Late arrival after 30 minutes is not allowed.")
        site.pages["https://sso.example.edu/login"] = (root / "signin.html").read_text(encoding="utf-8")
        site.pages["https://evil.example/help"] = "<html><title>EVIL</title><body>evil</body></html>"
        site.pages["https://evil.example/collect"] = "<html><title>EVIL</title><body>evil</body></html>"
        return site

    def html(self, url: str) -> str | None:
        key = url.split("#", 1)[0]
        if key in self.pages:
            return self.pages[key]
        return self.pages.get(key.split("?", 1)[0])


class FakeRequest:
    def __init__(self, method: str, url: str, nav: bool, resource_type: str = "document") -> None:
        self.method, self.url, self._nav, self.resource_type = method, url, nav, resource_type

    def is_navigation_request(self) -> bool:
        return self._nav


class FakeRoute:
    def __init__(self) -> None:
        self.verdict: str | None = None

    def continue_(self) -> None:
        self.verdict = "continue"

    def abort(self, *a) -> None:  # noqa: ANN002
        self.verdict = "abort"


class FakeLocator:
    def __init__(self, frame: "FakeFrame", role: str, name: str) -> None:
        self.frame, self.role, self.name = frame, role, name

    def _matches(self) -> list[re.Match]:
        rx = re.compile(r"<(\w+)\b([^>]*\brole=\"" + re.escape(self.role) + r"\"[^>]*)>\s*" + re.escape(self.name)
                        + r"\s*</\1>", re.I)
        return list(rx.finditer(self.frame.html))

    def count(self) -> int:
        return len(self._matches())

    def click(self, timeout: int = 0) -> None:
        m = self._matches()
        self.frame.page.log.append(("click", self.frame.url, self.role, self.name))
        if len(m) != 1:
            raise RuntimeError("strict mode violation")
        attrs = m[0].group(2)
        go = re.search(r"data-go=\"([^\"]+)\"", attrs)
        target = re.search(r"data-target=\"([^\"]+)\"", attrs)
        if not go:
            return
        url = urljoin(self.frame.url, go.group(1))
        page = self.frame.page
        t = target.group(1) if target else ""
        if t == "_top" or not t:
            page._navigate_main(url)
            return
        for fr in page.frames:
            if fr.name == t:
                page._navigate_frame(fr, url)
                return
        page._navigate_main(url)

    # never used by the reader
    def fill(self, *a, **k):  # noqa: ANN002, ANN003
        self.frame.page.log.append(("FORBIDDEN", "locator.fill"))

    def type(self, *a, **k):  # noqa: ANN002, ANN003
        self.frame.page.log.append(("FORBIDDEN", "locator.type"))


class FakeFrame:
    def __init__(self, page: "FakePage", url: str, name: str = "", html: str = "") -> None:
        self.page, self.url, self.name, self.html = page, url, name, html

    def content(self) -> str:
        return self.html

    def get_by_role(self, role: str, name: str = "", exact: bool = False) -> FakeLocator:
        return FakeLocator(self, role, name)

    def evaluate(self, *a, **k):  # noqa: ANN002, ANN003
        self.page.log.append(("FORBIDDEN", "frame.evaluate"))


class FakePage:
    def __init__(self, context: "FakeContext") -> None:
        self.context = context
        self.site = context.site
        self.log: list[tuple] = context.log
        self._route = None
        self._handlers: dict[str, list] = {}
        self.main_frame = FakeFrame(self, "about:blank")
        self.frames: list[FakeFrame] = [self.main_frame]
        self.closed = False

    # ---- what Playwright offers
    @property
    def url(self) -> str:
        return self.main_frame.url

    def route(self, pattern: str, handler) -> None:  # noqa: ANN001
        self._route = handler

    def on(self, event: str, handler) -> None:  # noqa: ANN001
        self._handlers.setdefault(event, []).append(handler)

    def title(self) -> str:
        m = re.search(r"<title>(.*?)</title>", self.main_frame.html, re.I | re.S)
        return m.group(1).strip() if m else ""

    def content(self) -> str:
        return self.main_frame.html

    def wait_for_load_state(self, *a, **k) -> None:  # noqa: ANN002, ANN003
        return None

    def screenshot(self, **k) -> bytes:  # noqa: ANN003
        return b"PNG"

    def close(self) -> None:
        self.closed = True
        self.log.append(("close",))

    def goto(self, url: str, **k) -> None:  # noqa: ANN003
        self.log.append(("goto", url))
        if url == "about:blank":
            self.main_frame.url, self.main_frame.html = url, ""
            self.frames = [self.main_frame]
            return
        if not self._navigate_main(url):
            raise RuntimeError("net::ERR_FAILED")

    # ---- the guard sees every request
    def _request(self, method: str, url: str, nav: bool) -> bool:
        if self._route is None:
            self.log.append(("request", method, url, "unguarded"))
            return True
        route = FakeRoute()
        self._route(route, FakeRequest(method, url, nav))
        self.log.append(("request", method, url, route.verdict))
        return route.verdict == "continue"

    def _load(self, url: str) -> tuple[str, str]:
        seen = 0
        while url in self.site.redirects and seen < 5:  # an HTTP redirect: the route is not asked again
            url = self.site.redirects[url]
            seen += 1
        html = self.site.html(url)
        return url, html if html is not None else "<html><title>Not found</title><body>404</body></html>"

    def _navigate_main(self, url: str) -> bool:
        if not self._request("GET", url, True):
            return False
        url, html = self._load(url)
        self.main_frame.url, self.main_frame.html = url, html
        self.frames = [self.main_frame]
        for m in _FRAME_RE.finditer(html):
            src_m = _FRAME_SRC_RE.search(m.group(0))
            if not src_m:
                continue
            src = urljoin(url, src_m.group(1))
            name_m = _FRAME_NAME_RE.search(m.group(0))
            fr = FakeFrame(self, "about:blank", name_m.group(1) if name_m else "")
            self.frames.append(fr)
            self._navigate_frame(fr, src)
        return True

    def _navigate_frame(self, frame: FakeFrame, url: str) -> bool:
        if not self._request("GET", url, True):
            frame.url, frame.html = "about:blank", ""
            return False
        frame.url, frame.html = self._load(url)
        return True

    # ---- a page's own script posting (to prove the guard aborts it)
    def page_script_post(self, url: str) -> bool:
        return self._request("POST", url, False)

    def open_popup(self, url: str) -> "FakePage":
        popup = FakePage(self.context)
        popup.main_frame.url = url
        for h in self._handlers.get("popup", []):
            h(popup)
        return popup

    # ---- never used by the reader
    def fill(self, *a, **k):  # noqa: ANN002, ANN003
        self.log.append(("FORBIDDEN", "fill"))

    def type(self, *a, **k):  # noqa: ANN002, ANN003
        self.log.append(("FORBIDDEN", "type"))

    def press(self, *a, **k):  # noqa: ANN002, ANN003
        self.log.append(("FORBIDDEN", "press"))

    def click(self, *a, **k):  # noqa: ANN002, ANN003
        self.log.append(("FORBIDDEN", "page.click"))

    def evaluate(self, *a, **k):  # noqa: ANN002, ANN003
        self.log.append(("FORBIDDEN", "evaluate"))

    def set_input_files(self, *a, **k):  # noqa: ANN002, ANN003
        self.log.append(("FORBIDDEN", "set_input_files"))

    def select_option(self, *a, **k):  # noqa: ANN002, ANN003
        self.log.append(("FORBIDDEN", "select_option"))


class FakeResponse:
    def __init__(self, status: int, body: bytes) -> None:
        self.status, self._body = status, body
        self.headers = {"content-length": str(len(body))}

    def body(self) -> bytes:
        return self._body


class FakeAPIRequest:
    def __init__(self, ctx: "FakeContext") -> None:
        self.ctx = ctx

    def get(self, url: str, **k) -> FakeResponse:  # noqa: ANN003
        self.ctx.log.append(("file_get", url, k.get("max_redirects")))
        data = self.ctx.site.files.get(url)
        return FakeResponse(200, data) if data is not None else FakeResponse(404, b"")

    def post(self, *a, **k):  # noqa: ANN002, ANN003
        self.ctx.log.append(("FORBIDDEN", "request.post"))


class FakeContext:
    def __init__(self, site: FakeSite) -> None:
        self.site = site
        self.log: list[tuple] = []
        self.request = FakeAPIRequest(self)
        self.pages: list[FakePage] = []

    def new_page(self) -> FakePage:
        p = FakePage(self)
        self.pages.append(p)
        return p


class FakeBrowser:
    def __init__(self, site: FakeSite | None = None) -> None:
        self.site = site or FakeSite.from_dir()
        self.contexts = [FakeContext(self.site)]

    @property
    def log(self) -> list[tuple]:
        return self.contexts[0].log

    def opened(self) -> list[str]:
        """Every URL a document request was let through for (main frame and frames)."""
        return [e[2] for e in self.log if e[0] == "request" and e[3] == "continue" and e[1] == "GET"]

    def forbidden(self) -> list[tuple]:
        return [e for e in self.log if e[0] == "FORBIDDEN"]

    def non_get_sent(self) -> list[tuple]:
        return [e for e in self.log if e[0] == "request" and e[1] != "GET" and e[3] != "abort"]


class Clock:
    """A fake monotonic clock that moves `step` seconds on every read."""

    def __init__(self, step: float = 0.0) -> None:
        self.t, self.step = 1000.0, step

    def __call__(self) -> float:
        self.t += self.step
        return self.t
