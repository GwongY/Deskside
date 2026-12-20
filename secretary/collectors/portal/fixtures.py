"""Real-page fixtures for the browser agent: capture, redact, check (weak spot #7 of the PR #14 review).

`secretary portal-capture --name gpa` saves the page that is open in Agent Chrome (main page, same-site
frames and the accessibility tree) to data/portal_pages/<name>/, after redaction. It only reads: no click,
no typing, no navigation. data/ is git-ignored, so the pages stay on this PC and never reach the repo.

`secretary portal-check` shows, for each saved page, what the agent would see: every control with its tier,
the GPA / credits / course sections it can read, and any redaction leftovers. tests/test_real_portal_pages.py
runs the same checks under pytest when saved pages exist (and skips otherwise).

Redaction (defence in depth: the pages never leave this PC anyway):
- scripts, styles, comments, <noscript>, <template> removed;
- every input/textarea/option value attribute blanked (CSRF tokens, view state, typed text);
- query strings and fragments dropped from every href/src/action (session ids live there);
- emails, HKID, student numbers (8 digits + optional letter), phone numbers and other long digit runs,
  and long token-like strings replaced in text and attributes;
- extra terms the owner names (--redact "Leung,Bosco") replaced wherever they appear;
- --scramble-numbers also maps every remaining digit 0-9 to another digit, keeping the format, so a GPA
  still reads as a GPA but is not the real one.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit, urlunsplit

PAGES_DIR = Path("data") / "portal_pages"

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_HKID = re.compile(r"\b[A-Z]{1,2}\d{6}\s*\(?[0-9A]\)?", re.I)
_STUDENT_ID = re.compile(r"\b\d{8}[A-Za-z]?\b")
# HK phone numbers: 8 digits starting 2-9, optional +852, optional one space. Years (19xx / 20xx, as in
# "2026 2027" or "2026-27") are left alone so academic terms still read.
_PHONE = re.compile(r"(?<![\d/-])(?:\+?852[\s-]?)?(?!19|20)[2-9]\d{3}\s?\d{4}(?![\d/-])")
_LONG_DIGITS = re.compile(r"(?<![\d.])\d{6,}(?![\d.])")
_TOKEN = re.compile(r"\b[A-Za-z0-9_\-+/=]{32,}\b")
_DROP_BLOCKS = re.compile(r"<(script|style|noscript|template)\b[^>]*>.*?</\1\s*>", re.I | re.S)
_COMMENTS = re.compile(r"<!--.*?-->", re.S)
_VALUE_ATTR = re.compile(r"""(<(?:input|textarea|option|button)\b[^>]*?\s)value\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)""", re.I)
_URL_ATTR = re.compile(r"""(\s(?:href|src|action|data-url|formaction)\s*=\s*)("[^"]*"|'[^']*')""", re.I)
_ON_ATTR = re.compile(r"""\son[a-z]+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)""", re.I)

_SCRAMBLE = str.maketrans("0123456789", "3719528640")


@dataclass
class Redaction:
    html: str
    counts: dict[str, int] = field(default_factory=dict)


def _strip_url(raw: str) -> str:
    q = raw[0] if raw[:1] in "\"'" else ""
    url = raw[1:-1] if q else raw
    if url.lower().startswith(("javascript:", "data:", "mailto:", "tel:")):
        return f"{q}#{q}"
    try:
        parts = urlsplit(url)
        url = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    except ValueError:
        url = "#"
    return f"{q}{url}{q}"


def redact_html(html: str, *, extra_terms: Iterable[str] = (), scramble_numbers: bool = False) -> Redaction:
    counts: dict[str, int] = {}

    def sub(name: str, pattern: re.Pattern[str], repl, text: str) -> str:  # noqa: ANN001
        out, n = pattern.subn(repl, text)
        if n:
            counts[name] = counts.get(name, 0) + n
        return out

    text = html or ""
    text = sub("blocks", _DROP_BLOCKS, "", text)
    text = sub("comments", _COMMENTS, "", text)
    text = sub("event_handlers", _ON_ATTR, "", text)
    text = sub("values", _VALUE_ATTR, lambda m: m.group(1) + 'value=""', text)
    text = sub("urls", _URL_ATTR, lambda m: m.group(1) + _strip_url(m.group(2)), text)
    for term in sorted({t.strip() for t in extra_terms if t and len(t.strip()) >= 2}, key=len, reverse=True):
        text = sub("named_terms", re.compile(re.escape(term), re.I), "[NAME]", text)
    text = sub("emails", _EMAIL, "user@example.edu", text)
    text = sub("hkid", _HKID, "[HKID]", text)
    text = sub("student_ids", _STUDENT_ID, "[ID]", text)
    text = sub("phones", _PHONE, "[PHONE]", text)
    text = sub("long_numbers", _LONG_DIGITS, "[NUMBER]", text)
    text = sub("tokens", _TOKEN, "[TOKEN]", text)
    if scramble_numbers:
        # digits inside tags stay as they are (widths, ids); only text between tags is scrambled
        text = re.sub(r">([^<]+)<", lambda m: ">" + m.group(1).translate(_SCRAMBLE) + "<", text)
        counts["scrambled"] = 1
    return Redaction(text, counts)


def leftovers(text: str) -> list[str]:
    """Kinds of personal data still visible after redaction (should be empty)."""
    found = []
    for name, pat in (("email", _EMAIL), ("hkid", _HKID), ("student_id", _STUDENT_ID), ("token", _TOKEN)):
        hits = [h for h in pat.findall(text) if "example.edu" not in str(h)]
        if hits:
            found.append(name)
    return found


def safe_name(name: str) -> str:
    clean = re.sub(r"[^a-z0-9_-]+", "-", (name or "").lower()).strip("-")[:40]
    if not clean:
        raise ValueError("give the page a short name, e.g. --name gpa")
    return clean


def save_capture(out_dir: Path, *, url: str, html: str, frames: Iterable[tuple[str, str]], aria: str | None,
                 extra_terms: Iterable[str] = (), scramble_numbers: bool = False,
                 now: datetime | None = None) -> dict[str, Any]:
    """Write one redacted page set. Returns the meta that was saved (no query strings, no values)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    terms = tuple(extra_terms)
    main = redact_html(html, extra_terms=terms, scramble_numbers=scramble_numbers)
    (out_dir / "page.html").write_text(main.html, encoding="utf-8")
    frame_meta = []
    for i, (furl, fhtml) in enumerate(list(frames)[:6], 1):
        red = redact_html(fhtml, extra_terms=terms, scramble_numbers=scramble_numbers)
        (out_dir / f"frame_{i}.html").write_text(red.html, encoding="utf-8")
        frame_meta.append({"file": f"frame_{i}.html", "url": _strip_url(f'"{furl}"').strip('"')})
    if aria:
        (out_dir / "aria.yaml").write_text(redact_html(aria, extra_terms=terms,
                                                       scramble_numbers=scramble_numbers).html, encoding="utf-8")
    meta = {
        "url": _strip_url(f'"{url}"').strip('"'),
        "frames": frame_meta,
        "captured_at": (now or datetime.now()).isoformat(timespec="seconds"),
        "redactions": main.counts,
        "scrambled_numbers": bool(scramble_numbers),
    }
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def load_capture(page_dir: Path) -> dict[str, Any]:
    meta = json.loads((page_dir / "meta.json").read_text(encoding="utf-8"))
    frames = [(f["url"], (page_dir / f["file"]).read_text(encoding="utf-8")) for f in meta.get("frames", [])
              if (page_dir / f["file"]).exists()]
    aria_path = page_dir / "aria.yaml"
    return {"meta": meta, "html": (page_dir / "page.html").read_text(encoding="utf-8"), "frames": frames,
            "aria": aria_path.read_text(encoding="utf-8") if aria_path.exists() else None}


def check_capture(page_dir: Path) -> dict[str, Any]:
    """What the agent would see on a saved page, plus problems a test should catch."""
    from secretary.collectors.portal.agent_actions import _T2_FORCE_RE, observe_parts
    from secretary.collectors.portal.agent_loop import _collect_extracted

    cap = load_capture(page_dir)
    obs = observe_parts(cap["meta"]["url"], cap["html"], frames=cap["frames"], aria=cap["aria"])
    problems = []
    for c in obs.controls:
        if c.tier == "T0" and _T2_FORCE_RE.search(c.label):
            problems.append(f"control [{c.n}] '{c.label}' would run without approval")
    texts = [cap["html"], *(h for _u, h in cap["frames"]), cap["aria"] or ""]
    for kind in sorted({k for t in texts for k in leftovers(t)}):
        problems.append(f"possible {kind} left after redaction")
    return {
        "name": page_dir.name,
        "url": cap["meta"]["url"],
        "controls": [(c.n, c.kind, c.tier, c.label, c.occurrence, c.frame_url, c.source) for c in obs.controls],
        "extracted": _collect_extracted("gpa credits timetable", obs),
        "text_chars": len(obs.text),
        "has_password": obs.has_password,
        "problems": problems,
    }


def saved_pages(root: Path | None = None) -> list[Path]:
    root = root or PAGES_DIR
    if not root.exists():
        return []
    return sorted(p for p in root.iterdir() if (p / "meta.json").exists() and (p / "page.html").exists())


class CaptureError(RuntimeError):
    """Nothing was saved; the message says why, in words for the owner."""


def capture_open_tab(settings, *, name: str, redact: str | None = None, scramble_numbers: bool = False,  # noqa: ANN001
                     root: Path | None = None) -> dict[str, Any]:
    """Save the Agent Chrome tab that is on one of the owner's sites, redacted. Read only: it never clicks,
    types or navigates. Returns the saved meta and the check report."""
    from secretary.collectors.cdp import connect_cdp
    from secretary.safety.allowlist import is_site_url_allowed
    from secretary.store import repo
    from secretary.store.db import connect

    try:
        folder = (root or PAGES_DIR) / safe_name(name)
    except ValueError as exc:
        raise CaptureError(str(exc)) from None
    conn = connect(settings.db_path)
    try:
        repo.ensure_default_sites(conn, now=datetime.now(settings.tz))
        hosts = tuple(h for s in repo.list_sites(conn) if s.enabled for h in s.allowed_hosts if h)
    finally:
        conn.close()
    try:
        with connect_cdp(settings.chrome_cdp_url) as browser:
            pages = [p for ctx in browser.contexts for p in ctx.pages if is_site_url_allowed(str(p.url), hosts)]
            if not pages:
                raise CaptureError("No Agent Chrome tab is open on one of your sites. Open the page you want to "
                                   "save, then try again.")
            page = pages[-1]
            frames = [(str(fr.url), fr.content()) for fr in page.frames
                      if fr is not page.main_frame and is_site_url_allowed(str(fr.url), hosts)]
            try:
                aria = page.locator("body").aria_snapshot(timeout=3_000)
            except Exception:  # noqa: BLE001
                aria = None
            meta = save_capture(folder, url=str(page.url), html=page.content(), frames=frames, aria=aria,
                                extra_terms=[t for t in (redact or "").split(",") if t.strip()],
                                scramble_numbers=scramble_numbers)
    except CaptureError:
        raise
    except Exception as exc:  # noqa: BLE001 - Chrome closed / CDP refused
        raise CaptureError(f"Could not reach Agent Chrome ({type(exc).__name__}). Start it in Settings -> Agent Chrome and try "
                           "again.") from None
    return {"name": folder.name, "folder": str(folder), "meta": meta, "report": check_capture(folder)}


def delete_capture(name: str, root: Path | None = None) -> bool:
    folder = (root or PAGES_DIR) / safe_name(name)
    if not (folder / "meta.json").exists():
        return False
    for f in folder.iterdir():
        if f.is_file():
            f.unlink()
    folder.rmdir()
    return True


def run_capture(settings, *, name: str, redact: str | None, scramble_numbers: bool,  # noqa: ANN001
                root: Path | None = None) -> int:
    """CLI: save the Agent Chrome tab that is on an allowed host. Read only."""
    try:
        out = capture_open_tab(settings, name=name, redact=redact, scramble_numbers=scramble_numbers, root=root)
    except CaptureError as exc:
        print(str(exc))
        return 1
    print(f"Saved {out['meta']['url']} to {out['folder']} (redacted: {out['meta']['redactions']}).")
    for p in out["report"]["problems"]:
        print(f"CHECK: {p}")
    print("Open page.html in a browser and look it over before you share it with anyone. data/ is git-ignored.")
    return 0


def run_check(root: Path | None = None) -> int:
    root = root or PAGES_DIR
    pages = saved_pages(root)
    if not pages:
        print(f"No saved pages in {root}. Run `secretary portal-capture --name <name>` first.")
        return 1
    bad = 0
    for page_dir in pages:
        rep = check_capture(page_dir)
        print(f"\n== {rep['name']}  {rep['url']}  ({rep['text_chars']} chars of text)")
        for n, kind, tier, label, occ, frame, source in rep["controls"][:80]:
            extra = (f" copy {occ + 1}" if occ else "") + (" (frame)" if frame else "") + \
                    (" (a11y)" if source == "aria" else "")
            print(f"  [{n}] {tier} {kind}: {label}{extra}")
        if rep["extracted"]:
            print("  reads: " + ", ".join(sorted(rep["extracted"])))
        for p in rep["problems"]:
            print(f"  PROBLEM: {p}")
        bad += bool(rep["problems"])
    return 1 if bad else 0
