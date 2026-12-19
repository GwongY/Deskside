"""Cross-site guard for mutating HTTP routes (docs/HARDENING_BATCH2_SPEC.md D1).

A web page open in the same browser can reach 127.0.0.1. Every POST/PUT/PATCH/DELETE therefore needs
(a) an Origin header, if sent, that is this app's own origin (or the Tauri window) and (b) the custom header
X-Secretary-Request: 1, which a page on another origin cannot send without a CORS preflight the app never
answers. Kept free of heavy imports so the playground sandbox can use it.
"""
from __future__ import annotations

import re
from typing import Any

from fastapi import HTTPException, Request

TAURI_ORIGIN_HOSTS = frozenset({"tauri.localhost"})
ORIGIN_RE = re.compile(r"^[a-z][a-z0-9+.-]*://(?:\[([0-9a-f:.]+)\]|([^/:?#@\s]+))(?::\d+)?/?$", re.I)

def own_origin(origin: str, host: str, *, allow_tauri: bool) -> bool:
    """True when an Origin header names this dashboard itself: the same host and port as the Host header
    (or, with the loopback guard on, the Tauri window). Another loopback page (localhost:3000) is not."""
    o = (origin or "").strip()
    m = ORIGIN_RE.match(o)
    if not m:  # "null", a path, or anything odd
        return False
    name = (m.group(1) or m.group(2) or "").lower()
    if o.split("://", 1)[1].rstrip("/").lower() == (host or "").strip().lower():
        return True
    return allow_tauri and name in TAURI_ORIGIN_HOSTS


GUARD_ATTR = "secretary_mutation_guard"
GUARD_HEADER = "x-secretary-request"


def check_cross_site(request: Request, *, allow_tauri: bool) -> None:
    """The two checks every mutating endpoint shares (HTTP 403 on failure): an Origin header, if sent, must be
    this dashboard's own origin; and the custom header X-Secretary-Request: 1 must be present (a page on
    another origin cannot send it without a CORS preflight, which this app never answers)."""
    origin = request.headers.get("origin")
    if origin is not None and not own_origin(origin, request.headers.get("host", ""), allow_tauri=allow_tauri):
        raise HTTPException(status_code=403, detail="Cross-site request refused.")
    if request.headers.get(GUARD_HEADER) != "1":
        raise HTTPException(status_code=403, detail="Missing X-Secretary-Request header.")


def _content_type(request: Request) -> str:
    return request.headers.get("content-type", "").split(";")[0].strip().lower()


def _marked(fn: Any) -> Any:
    setattr(fn, GUARD_ATTR, True)  # tests/test_mutation_guard_routes.py looks for this on every mutating route
    return fn


def make_guards(*, allow_tauri: bool) -> dict[str, Any]:
    """FastAPI dependencies for mutating routes. guard_mutation: JSON body. guard_action: JSON body, or no body
    at all (a button with nothing to send still needs the header and Origin). guard_upload: the restore file.
    guard_file: a raw file body (.ics, PDF); header and Origin only."""

    def guard_mutation(request: Request) -> None:
        check_cross_site(request, allow_tauri=allow_tauri)
        if _content_type(request) != "application/json":
            raise HTTPException(status_code=415, detail="Send a JSON body.")

    def guard_action(request: Request) -> None:
        check_cross_site(request, allow_tauri=allow_tauri)
        if _content_type(request) != "application/json":
            length = request.headers.get("content-length", "0")
            if length != "0" or request.headers.get("transfer-encoding"):
                raise HTTPException(status_code=415, detail="Send a JSON body.")

    def guard_upload(request: Request) -> None:
        check_cross_site(request, allow_tauri=allow_tauri)
        if _content_type(request) != "application/octet-stream":
            raise HTTPException(status_code=415, detail="Send the file as application/octet-stream.")

    def guard_file(request: Request) -> None:
        check_cross_site(request, allow_tauri=allow_tauri)  # the page names the type (text/calendar, application/pdf)

    return {"mutation": _marked(guard_mutation), "action": _marked(guard_action),
            "upload": _marked(guard_upload), "file": _marked(guard_file)}
