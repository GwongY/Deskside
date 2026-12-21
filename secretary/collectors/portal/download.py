"""One file from an approved site, fetched with the owner's own Agent Chrome session (agent loop `download`).

GET only. Redirects are not followed by the browser: each hop is checked against the site's allowed hosts here
before it is requested, so a link that moves off the site is refused before anything is fetched from elsewhere.
A web page (often a sign-in page) is refused, not saved as a file."""
from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import unquote, urljoin, urlsplit

from secretary.safety.allowlist import is_site_url_allowed

MAX_HOPS = 4
_FILENAME = re.compile(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", re.IGNORECASE)


class DownloadRefused(RuntimeError):
    """The file was not fetched; the message is safe to show the owner."""


def fetch_site_file(request, url: str, allowed_hosts: Iterable[str], *, max_bytes: int,  # noqa: ANN001
                    timeout_ms: int = 30_000) -> tuple[str, bytes]:
    """`request` is a Playwright APIRequestContext of the signed-in Agent Chrome. Returns (file name, bytes)."""
    allowed = tuple(allowed_hosts)
    for _hop in range(MAX_HOPS):
        if not is_site_url_allowed(url, allowed):
            raise DownloadRefused("The download moved outside the site's allowed hosts, so I stopped.")
        resp = request.get(url, max_redirects=0, timeout=timeout_ms)
        if resp.status in (301, 302, 303, 307, 308):
            url = urljoin(url, resp.headers.get("location") or "")
            continue
        break
    else:
        raise DownloadRefused("The download redirected too many times.")
    if resp.status != 200:
        raise DownloadRefused(f"The site answered {resp.status}. If it wants you to sign in, sign in in Agent "
                              "Chrome first, then ask again.")
    if "text/html" in (resp.headers.get("content-type") or "").lower():
        raise DownloadRefused("That link opened a web page, not a file (it may be a sign-in page).")
    try:
        size = int(resp.headers.get("content-length") or 0)
    except ValueError:
        size = 0
    if size > max_bytes:
        raise DownloadRefused("File exceeds the 20 MB download cap.")
    data = resp.body()
    m = _FILENAME.search(resp.headers.get("content-disposition") or "")
    name = unquote(m.group(1)) if m else unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    return name.strip(), data
