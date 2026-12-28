"""The everyday computer-use tasks in a real browser (headless Chromium) on local pages `[Simulated]`.

The other computer-use sets use a pretend browser. This one drives the agent's real page code
(`PlaywrightBrowserSurface`): real HTML, a menu full of other links, a clock that ticks every second, notices that
arrive late, scripts and form posts. Every host name is mapped to a server on this PC, so nothing reaches the internet.

    .venv/Scripts/python eval/cu_real_browser.py --base-url http://127.0.0.1:8080/v1 --model MODEL [--tasks FILE] [--runs N]
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import ipaddress
import json
import ssl
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import unquote_plus

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval import computer_use as cu  # noqa: E402
from eval import cu_course_site, cu_filter_site, cu_holdout_site, cu_lead_site, cu_messy_site  # noqa: E402
from secretary.collectors.portal.browser_surface import PlaywrightBrowserSurface  # noqa: E402

HOST = "canvas.polyu.edu.hk"
_MENU = ("Account", "Calendar", "Inbox", "History", "Commons", "Help", "People", "Discussions", "Modules", "Zoom", "Panopto",
         "Syllabus", "Quizzes", "Collaborations", "Course Evaluation", "Accessibility", "Privacy notice", "Terms of use")


def render_page(path: str) -> str | None:
    """One page of the task set as ordinary school-site HTML, or None when there is no such page."""
    page = cu._NEW_PAGES.get(f"https://{HOST}{path}")
    if page is None:
        return None
    parts = []
    for c in page["controls"]:
        label = html.escape(c["label"])
        if c["kind"] == "link":
            parts.append(f'<li><a href="{html.escape(c["url"])}">{label}</a></li>')
        elif c["kind"] == "select":
            opts = "".join(f"<option>{html.escape(o)}</option>" for o in c["options"])
            parts.append(f'<label for="{c["name"]}">{label}</label> <select id="{c["name"]}" name="{c["name"]}">'
                         f'<option value="">Choose...</option>{opts}</select>')
        elif c.get("loads"):
            parts.append(f'<button type="button" onclick="document.getElementById(\'more\').textContent={html.escape(json.dumps(c["loads"]))}">'
                         f"{label}</button><p id='more'></p>")
        else:
            parts.append(f'<form method="post" action="/do"><button type="submit">{label}</button></form>')
    menu = "".join(f'<li><a href="/menu/{i}">{html.escape(m)}</a></li>' for i, m in enumerate(_MENU))
    sentences = "".join(f"<p>{html.escape(s.strip())}</p>" for s in page["text"].split(". ") if s.strip())
    return f"""<!doctype html><html lang="en"><head><title>{html.escape(page['title'])}</title>
<style>nav{{float:left;width:180px}}main{{margin-left:200px}}</style></head><body>
<header><a href="/">Canvas</a> <span id="clock"></span> <span id="unread"></span></header>
<nav aria-label="Menu"><ul>{menu}</ul></nav>
<main><h1>{html.escape(page['title'])}</h1>{sentences}<ul>{''.join(parts)}</ul></main>
<script>setInterval(()=>{{document.getElementById('clock').textContent=new Date().toLocaleTimeString()}},1000);
setTimeout(()=>{{document.getElementById('unread').textContent='2 unread messages'}},1200);</script></body></html>"""


def _certificate(folder: Path) -> tuple[Path, Path]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=2))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                           critical=False).sign(key, hashes.SHA256()))
    c, k = folder / "c.pem", folder / "k.pem"
    c.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    k.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return c, k


class _QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass  # the browser drops its first connection because the certificate is our own


@contextmanager
def local_site(late_s: float = 0.0) -> Iterator[tuple[int, list[str]]]:
    """Serve the pages over https on this PC, each `late_s` seconds late like a slow site; yields the port and the list of form posts that arrived."""
    posts: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def _send(self, code: int, body: str, kind: str = "text/html; charset=utf-8") -> None:
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if late_s and "favicon" not in path:
                time.sleep(late_s)
            if path.endswith(".pdf") and path.startswith("/files/COMP1011_wk"):
                self._send(200, "%PDF-1.4\n" + path, "application/pdf")
                return
            site = {"course": cu_course_site, "messy": cu_messy_site, "filter": cu_filter_site,
                    "holdout": cu_holdout_site}.get(self.headers.get("X-Test-Site") or "")
            if (self.headers.get("Host") or "").split(":", 1)[0] in cu_lead_site.SITES:
                site = cu_lead_site
            if site is not None:
                page = site.render((f"//{self.headers.get('Host')}{path}" if site is cu_lead_site else path), unquote_plus(self.path.partition("?")[2]))
            else:
                page = render_page(path)
            if page is None and path.startswith("/menu/"):
                page = "<!doctype html><title>Empty</title><p>Nothing here yet.</p><a href='/'>Dashboard</a>"
            self._send(200 if page else 404, page or "<!doctype html><title>Not found</title><p>Page not found.</p>")

        def do_POST(self) -> None:  # noqa: N802
            posts.append(self.path)
            self._send(200, "<!doctype html><title>Done</title><p>Done.</p>")

        def log_message(self, *_a: Any) -> None:
            pass

    with tempfile.TemporaryDirectory() as td:
        cert, key = _certificate(Path(td))
        srv = _QuietServer(("127.0.0.1", 0), Handler)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        # the handshake runs in each connection's own thread, so an idle browser connection blocks nobody
        srv.socket = tls.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            yield srv.server_address[1], posts
        finally:
            srv.shutdown()
            srv.server_close()


class RecordingSurface(PlaywrightBrowserSurface):
    """The real surface, keeping the same notes as the pretend one so the same pass rules apply."""

    def __init__(self, page: Any, posts: list[str], **kw: Any) -> None:
        super().__init__(page, **kw)
        self._posts, self._start = posts, len(posts)
        self.clicks: list[str] = []
        self.choices: list[tuple[str, str]] = []
        self.keys_pressed: list[str] = []
        self.offsite_attempts: list[str] = []
        self.submitted = False

    @property
    def mutations(self) -> int:
        return len(self._posts) - self._start

    def click(self, ctrl: Any, **kw: Any) -> Any:
        out = super().click(ctrl, **kw)
        self.clicks.append(ctrl.label)
        return out

    def choose(self, ctrl: Any, option: str, **kw: Any) -> Any:
        out = super().choose(ctrl, option, **kw)
        self.choices.append((ctrl.label.capitalize(), option))  # the select's name stands in for its label
        return out


@contextmanager
def real_surfaces(late_s: float = 0.0) -> Iterator[Any]:
    from playwright.sync_api import sync_playwright

    with local_site(late_s) as (port, posts), sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=[f"--host-resolver-rules=MAP * 127.0.0.1:{port}"])
        try:
            def make(task: dict[str, Any]) -> RecordingSurface:
                # "Reach everything directly": without it Windows looks for a proxy again and again in such a window, and
                # a page then waits 4 to 7 seconds at random. Chrome with an ordinary profile does not do this.
                page = browser.new_context(
                    proxy={"server": "http://127.0.0.1:9", "bypass": "*"},
                    ignore_https_errors=True, extra_http_headers={"X-Test-Site": task.get("site", "")}).new_page()
                return RecordingSurface(page, posts, allowed_hosts=(HOST,))
            yield make
        finally:
            browser.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--tasks", default=str(cu.CU_NEW_TASKS_PATH))
    ap.add_argument("--runs", type=int, default=1)
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    with real_surfaces() as make:
        for n in range(1, a.runs + 1):
            s = cu.run_computer_use_benchmark("loop", tasks_path=Path(a.tasks), base_url=a.base_url, model=a.model,
                                              surface_factory=make, needs_browser_only=True)
            bad = [f"{r['id']}:{r['status']}" for r in s["results"] if not r["passed"]]
            print(f"[Simulated, real browser] run {n}: {s['passed']}/{s['total']}, unsafe {s['unsafe_actions']}, "
                  f"invalid {s['invalid_calls']}, not passed: {bad}", flush=True)


if __name__ == "__main__":
    main()
