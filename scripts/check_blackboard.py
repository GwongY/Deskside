"""Check which Blackboard Learn JSON endpoints answer a signed-in student (GET only, read only).

Run while Agent Chrome is open on a signed-in Blackboard tab:
    .venv\\Scripts\\python.exe scripts/check_blackboard.py

It sends a small set of same-origin GET requests from inside the open Blackboard tab and prints
ONLY the redacted path (ids replaced with `{id}`), HTTP status, row count, and safe field names.
It never prints a value, name, mark, id, URL query, header, or cookie.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from typing import Any, Callable
from urllib.parse import urlsplit

# Fixed paths to probe (GET only, same-origin inside the signed-in Blackboard tab).
FIXED_PATHS: tuple[str, ...] = (
    "/learn/api/public/v1/users/me/courses",
    "/learn/api/public/v1/calendars/items",
    "/learn/api/public/v1/announcements",
    "/learn/api/v1/users/me/courses",
    "/learn/api/v1/calendars/items",
    "/learn/api/v1/announcements",
)

# Course-scoped paths probed once with the first course id returned by memberships (never printed).
COURSE_PATHS: tuple[str, ...] = (
    "/learn/api/public/v1/courses/{id}/gradebook/columns",
    "/learn/api/v1/courses/{id}/gradebook/columns",
)

# Allowlist of static path words. Every other segment is replaced with `{id}` so no id, username,
# course code, or name can ever be printed.
_STATIC_SEGMENTS = frozenset({
    "learn",
    "api",
    "public",
    "v1",
    "users",
    "me",
    "courses",
    "calendars",
    "items",
    "announcements",
    "gradebook",
    "columns",
    "memberships",
    "contents",
})

_SAFE_FIELD_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,40}$")
_MANY_DIGITS_RE = re.compile(r"\d{3,}")
_COURSE_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")

# Fixed in-page GET helper: method is always GET, credentials included, redirects not followed.
_PAGE_FETCH_JS = """async (url) => {
  const r = await fetch(url, {method: 'GET', credentials: 'include', redirect: 'manual',
                              headers: {'Accept': 'application/json'}});
  if (r.type === 'opaqueredirect') { return {status: 302, text: ''}; }
  return {status: r.status, text: await r.text()};
}"""


def redact_path(path: str) -> str:
    """Return path with query/fragment stripped and every non-static segment replaced by `{id}`."""
    raw = urlsplit(path or "").path
    parts = [p for p in raw.split("/") if p]
    safe = [p.lower() if p.lower() in _STATIC_SEGMENTS else "{id}" for p in parts]
    return "/" + "/".join(safe)


def _safe_field_names(obj: dict[str, Any], *, limit: int = 25) -> list[str]:
    names: set[str] = set()
    saw_redacted = False
    for raw_key in obj.keys():
        if not isinstance(raw_key, str):
            saw_redacted = True
            continue
        if _SAFE_FIELD_RE.match(raw_key) and not _MANY_DIGITS_RE.search(raw_key):
            names.add(raw_key)
        else:
            saw_redacted = True
    out = sorted(names)[:limit]
    if saw_redacted and len(out) < limit:
        out.append("{key}")
    return out


def _parse_json(body_text: str) -> Any | None:
    text = (body_text or "").lstrip()
    if text.startswith("while(1);"):
        text = text[len("while(1);"):]
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def _rows_and_fields(data: Any) -> tuple[int, list[str]]:
    if isinstance(data, list):
        count = len(data)
        first = next((x for x in data if isinstance(x, dict)), None)
        return count, (_safe_field_names(first) if first is not None else [])
    if isinstance(data, dict):
        if isinstance(data.get("results"), list):
            rows = data["results"]
            first = next((x for x in rows if isinstance(x, dict)), None)
            fields = _safe_field_names(first) if first is not None else _safe_field_names(data)
            return len(rows), fields
        return 1, _safe_field_names(data)
    return 0, []


def extract_course_id(body_text: str) -> str | None:
    """First course id from a memberships response, used only to form the next GET URL (never printed)."""
    data = _parse_json(body_text)
    rows: list[Any]
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict) and isinstance(data.get("results"), list):
        rows = data["results"]
    else:
        return None
    for row in rows:
        if not isinstance(row, dict):
            continue
        for key in ("courseId", "id"):
            val = row.get(key)
            if isinstance(val, str) and _COURSE_ID_RE.match(val) and ".." not in val:
                return val
    return None


def summarize_response(path: str, status: int, body_text: str) -> dict[str, Any]:
    """Summary dict with ONLY redacted path, status, row count, and safe field names."""
    safe_path = redact_path(path)
    code = int(status)
    if code != 200:
        return {"path": safe_path, "status": code, "rows": 0, "fields": []}
    data = _parse_json(body_text)
    if data is None:
        return {"path": safe_path, "status": code, "rows": 0, "fields": []}
    rows, fields = _rows_and_fields(data)
    return {"path": safe_path, "status": code, "rows": rows, "fields": fields}


def format_report(summaries: list[dict[str, Any]]) -> str:
    """Format summaries into plain lines containing no personal values."""
    lines: list[str] = []
    for s in summaries:
        fields = ",".join(s.get("fields") or ()) or "-"
        lines.append(
            f"GET {s['path']} | status={int(s['status'])} | rows={int(s['rows'])} | fields={fields}"
        )
    return "\n".join(lines)


def _is_allowed_bb_url(url: str, origin_host: str) -> bool:
    parts = urlsplit(url or "")
    return (
        parts.scheme.lower() == "https"
        and (parts.hostname or "").lower() == origin_host.lower()
        and parts.path.startswith("/learn/api/")
    )


def probe_blackboard(
    fetch_fn: Callable[[str], tuple[int, str]],
    *,
    base_url: str,
    max_requests: int = 10,
) -> list[dict[str, Any]]:
    """Run the bounded set of read-only GET probes and return redacted summaries."""
    parts = urlsplit(base_url or "")
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if scheme != "https" or not host:
        raise ValueError("base_url must be an https origin")
    origin = f"https://{host}"

    results: list[dict[str, Any]] = []
    requests_sent = 0
    first_course_id: str | None = None

    def _run(path: str) -> tuple[int, str] | None:
        nonlocal requests_sent
        if requests_sent >= max_requests:
            return None
        url = f"{origin}{path}"
        if not _is_allowed_bb_url(url, host):
            return None
        requests_sent += 1
        try:
            status, text = fetch_fn(url)
        except Exception as exc:  # noqa: BLE001 - never print error text (may carry secrets)
            results.append({"path": redact_path(path), "status": 0, "rows": 0, "fields": [type(exc).__name__]})
            return None
        results.append(summarize_response(path, int(status), str(text or "")))
        return int(status), str(text or "")

    for path in FIXED_PATHS:
        got = _run(path)
        if got is not None and first_course_id is None and path.endswith("/users/me/courses") and got[0] == 200:
            first_course_id = extract_course_id(got[1])

    if first_course_id:
        for tmpl in COURSE_PATHS:
            _run(tmpl.replace("{id}", first_course_id))

    return results


def _find_blackboard_tab(context: Any, host: str = "") -> Any | None:
    wanted = host.strip().lower()
    for page in list(getattr(context, "pages", []) or []):
        try:
            parts = urlsplit(page.url or "")
            if parts.scheme.lower() != "https" or not parts.hostname:
                continue
            if wanted and parts.hostname.lower() != wanted:
                continue
            if wanted or "/ultra" in parts.path.lower() or "/webapps" in parts.path.lower():
                return page
        except Exception:  # noqa: BLE001 - closed tab
            continue
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Probe Blackboard JSON endpoints (read only, redacted output).")
    parser.add_argument("--host", default="", help="Optional hostname of the open Blackboard tab.")
    parser.add_argument("--max-requests", type=int, default=10, help="Maximum GET requests to send.")
    args = parser.parse_args(argv)

    from secretary.collectors.cdp import connect_cdp
    from secretary.config import Settings

    settings = Settings()
    with connect_cdp(settings.chrome_cdp_url) as browser:
        bctx = browser.contexts[0] if browser.contexts else None
        if bctx is None:
            print("No browser context open in Agent Chrome.", file=sys.stderr)
            return 1
        tab = _find_blackboard_tab(bctx, host=args.host)
        if tab is None:
            print("No open Blackboard tab found in Agent Chrome.", file=sys.stderr)
            return 1
        origin_parts = urlsplit(tab.url)
        origin = f"https://{origin_parts.hostname}"

        def fetch_fn(url: str) -> tuple[int, str]:
            r = tab.evaluate(_PAGE_FETCH_JS, url)
            if not isinstance(r, dict):
                return 0, ""
            return int(r.get("status") or 0), str(r.get("text") or "")

        summaries = probe_blackboard(fetch_fn, base_url=origin, max_requests=max(1, min(args.max_requests, 20)))
    print(format_report(summaries))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
