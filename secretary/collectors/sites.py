"""Site profiles: the private student sites the reader opens (docs/PORTAL_READER_SPEC.md section 3).

The student decides which sites are read. A site is local config (tier T1, no approval card): a name, a
start URL, a kind (which adapter reads it), the hosts the reader may open and the hosts that mean
"signed out". Rows live in the `site` table (store/repo.py has the SQL); this module holds the plain
data types, validation, presets and the PolyU defaults. Nothing here opens a page.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterable
from urllib.parse import urlsplit

from secretary.collectors.cdp import EXPIRED_HOSTS
from secretary.safety.allowlist import normalize_host

KINDS = ("canvas", "moodle", "blackboard", "brightspace", "generic")
DEFAULT_PAGE_BUDGET = 40
DEFAULT_TIME_LIMIT_S = 90
MAX_NAME_LEN = 40
MAX_HOSTS = 10

_ONE_LINE_NAME_RE = re.compile(r"^[^\x00-\x1f\x7f<>`@]{1,40}$")


class SiteError(ValueError):
    """A site profile was refused. The text is a fixed, owner-facing sentence."""


@dataclass(frozen=True)
class Site:
    id: int | None
    name: str
    start_url: str
    kind: str
    allowed_hosts: tuple[str, ...]
    signin_hosts: tuple[str, ...] = ()
    page_budget: int = DEFAULT_PAGE_BUDGET
    time_limit_s: int = DEFAULT_TIME_LIMIT_S
    enabled: bool = True
    recipe: Any = None
    last_run: str | None = None
    last_status: str | None = None
    last_stats: dict | None = None

    @property
    def host(self) -> str:
        return (urlsplit(self.start_url).hostname or "").lower()

    @property
    def base_url(self) -> str:
        """scheme://host of the start URL (what the platform adapters build their URLs from)."""
        parts = urlsplit(self.start_url)
        return f"{parts.scheme.lower()}://{self.host}"

    @property
    def login_key(self) -> str:
        """Key for the "please sign in" DM (stats["needs_login"]); "canvas" / "blackboard" for the defaults."""
        return self.name.casefold()

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "name": self.name, "start_url": self.start_url, "kind": self.kind,
            "host": self.host, "allowed_hosts": list(self.allowed_hosts), "signin_hosts": list(self.signin_hosts),
            "page_budget": self.page_budget, "time_limit_s": self.time_limit_s, "enabled": self.enabled,
            "has_recipe": self.recipe is not None, "last_run": self.last_run, "last_status": self.last_status,
            "last_stats": self.last_stats or {},
        }


def _json_list(text: str | None) -> tuple[str, ...]:
    try:
        data = json.loads(text or "[]")
    except (TypeError, ValueError):
        return ()
    return tuple(str(x) for x in data if isinstance(x, str)) if isinstance(data, list) else ()


def site_from_row(row: Any) -> Site:
    """A `site` table row (sqlite3.Row or dict) as a Site."""
    def get(k: str) -> Any:
        try:
            return row[k]
        except (KeyError, IndexError):
            return None
    recipe = get("recipe")
    try:
        recipe = json.loads(recipe) if recipe else None
    except ValueError:
        recipe = None
    try:
        stats = json.loads(get("last_stats") or "null")
    except ValueError:
        stats = None
    return Site(
        id=int(row["id"]), name=row["name"], start_url=row["start_url"], kind=row["kind"],
        allowed_hosts=_json_list(get("allowed_hosts")), signin_hosts=_json_list(get("signin_hosts")),
        page_budget=int(get("page_budget") or DEFAULT_PAGE_BUDGET),
        time_limit_s=int(get("time_limit_s") or DEFAULT_TIME_LIMIT_S),
        enabled=bool(get("enabled")), recipe=recipe, last_run=get("last_run"), last_status=get("last_status"),
        last_stats=stats if isinstance(stats, dict) else None,
    )


def host_of(url: str | None) -> str:
    """The lower-case host of a URL, or "" (kept here so the pipeline needs no URL parsing of its own)."""
    try:
        return (urlsplit(url or "").hostname or "").lower()
    except ValueError:
        return ""


# ---------- validation ----------

def clean_name(name: str) -> str:
    text = " ".join((name or "").split())
    if not text or not _ONE_LINE_NAME_RE.match(text):
        raise SiteError(f"Give the site a short name (1-{MAX_NAME_LEN} characters, one line).")
    return text


def clean_start_url(url: str) -> str:
    """An https start URL on a valid public host; no user:pass@, no odd port, no fragment."""
    text = (url or "").strip()
    if text and "://" not in text:
        text = "https://" + text
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise SiteError("That start URL is not a valid web address.") from None
    if parts.scheme.lower() != "https":
        raise SiteError("The start URL must begin with https://.")
    if parts.username or parts.password or port not in (None, 443):
        raise SiteError("The start URL must be a plain https address (no user name, password or port).")
    host = normalize_host(parts.hostname or "")
    if host is None or host.startswith("*."):
        raise SiteError("The start URL must name a public web site (not an IP address or localhost).")
    path = parts.path or ""
    query = f"?{parts.query}" if parts.query else ""
    return f"https://{host}{path}{query}"[:500]


def clean_hosts(hosts: Iterable[str]) -> tuple[str, ...]:
    out: list[str] = []
    for h in hosts or ():
        n = normalize_host(str(h))
        if n is None:
            raise SiteError(f"'{str(h)[:60]}' is not a valid host name.")
        if n not in out:
            out.append(n)
    if len(out) > MAX_HOSTS:
        raise SiteError(f"At most {MAX_HOSTS} hosts per site.")
    return tuple(out)


def detect_kind(start_url: str) -> str:
    """Best guess from the address; the student can override it."""
    host = (urlsplit(start_url).hostname or "").lower()
    path = (urlsplit(start_url).path or "").lower()
    labels = host.split(".")
    if "canvas" in host or "instructure.com" in host:
        return "canvas"
    if "moodle" in host or path.startswith("/moodle"):
        return "moodle"
    if "blackboard" in host or labels[0] == "learn" or path.startswith("/ultra") or path.startswith("/webapps"):
        return "blackboard"
    if "brightspace" in host or "d2l" in labels:
        return "brightspace"
    return "generic"


def new_site(*, name: str, start_url: str, kind: str | None = None, allowed_hosts: Iterable[str] = (),
             signin_hosts: Iterable[str] = (), page_budget: int = DEFAULT_PAGE_BUDGET,
             time_limit_s: int = DEFAULT_TIME_LIMIT_S, enabled: bool = True) -> Site:
    """A validated Site (not stored yet). allowed_hosts always includes the start URL's host."""
    url = clean_start_url(start_url)
    k = (kind or "").strip().lower() or detect_kind(url)
    if k not in KINDS:
        raise SiteError(f"Kind must be one of: {', '.join(KINDS)}.")
    host = (urlsplit(url).hostname or "").lower()
    allowed = clean_hosts([host, *allowed_hosts])
    if not 1 <= int(page_budget) <= 200:
        raise SiteError("Page budget must be between 1 and 200.")
    if not 10 <= int(time_limit_s) <= 600:
        raise SiteError("Time limit must be between 10 and 600 seconds.")
    return Site(id=None, name=clean_name(name), start_url=url, kind=k, allowed_hosts=allowed,
                signin_hosts=clean_hosts(signin_hosts), page_budget=int(page_budget),
                time_limit_s=int(time_limit_s), enabled=bool(enabled))


# ---------- presets and defaults ----------

def presets() -> list[dict[str, str]]:
    """Suggestions only: choosing one pre-fills kind and start URL. The student can add any URL.
    From collectors/registry.py HK_UGC_UNIVERSITIES, plus PolyU Canvas (PolyU runs both)."""
    from secretary.collectors.registry import HK_UGC_UNIVERSITIES  # here: registry imports the collectors

    out = [{"code": p.code, "label": f"{p.code} {p.lms_kind.capitalize()}", "university": p.name,
            "kind": p.lms_kind, "start_url": f"https://{p.lms_domain}"} for p in HK_UGC_UNIVERSITIES.values()]
    out.insert(0, {"code": "PolyU-Canvas", "label": "PolyU Canvas",
                   "university": HK_UGC_UNIVERSITIES["PolyU"].name, "kind": "canvas",
                   "start_url": "https://canvas.polyu.edu.hk"})
    return out


_POLYU_SIGNIN = tuple(sorted(EXPIRED_HOSTS))

# PolyU's own student portals, by the names students call them, so "add my PolyU eStudent" needs no address.
# Written here by hand (checked against the address on Bosco's PC, 20 Dec 2026); never looked up on the web.
POLYU_PORTALS: tuple[dict, ...] = (
    {"code": "PolyU-eStudent", "label": "eStudent", "kind": "generic", "university": "PolyU",
     "start_url": "https://www38.polyu.edu.hk/eStudent/", "names": ("estudent", "e-student", "e student")},
    {"code": "PolyU-Blackboard", "label": "Blackboard", "kind": "blackboard", "university": "PolyU",
     "start_url": "https://learn.polyu.edu.hk", "names": ("blackboard", "learn@polyu", "learn")},
    {"code": "PolyU-Canvas", "label": "PolyU Canvas", "kind": "canvas", "university": "PolyU",
     "start_url": "https://canvas.polyu.edu.hk", "names": ("canvas",)},
)


def polyu_portal(name: str) -> dict | None:
    """A PolyU portal by the name a student uses ("eStudent", "PolyU Blackboard"), or None."""
    key = " ".join((name or "").casefold().replace("polyu", " ").replace("my", " ").split())
    return next((p for p in POLYU_PORTALS if key in p["names"] or key == p["label"].casefold()), None)


def preset(code: str) -> dict[str, str] | None:
    key = (code or "").strip().casefold()
    found = next((p for p in presets() if p["code"].casefold() == key), None)
    if found is None:
        found = next((dict(p, signin_hosts=_POLYU_SIGNIN) for p in POLYU_PORTALS if p["code"].casefold() == key),
                     None)
    return found

# What the reader did before site profiles existed: PolyU Canvas, then PolyU Blackboard. Seeded when the
# `site` table is empty, so an existing install keeps working with no setup.
DEFAULT_SITES: tuple[Site, ...] = (
    Site(id=None, name="Canvas", start_url="https://canvas.polyu.edu.hk", kind="canvas",
         allowed_hosts=("canvas.polyu.edu.hk",), signin_hosts=_POLYU_SIGNIN),
    Site(id=None, name="Blackboard", start_url="https://learn.polyu.edu.hk", kind="blackboard",
         allowed_hosts=("learn.polyu.edu.hk",), signin_hosts=_POLYU_SIGNIN),
)


# ---------- what one run of one site found ----------

@dataclass
class GradeRecord:
    course_id: str
    course_name: str
    title: str
    assignment_id: str = ""  # "" = the course's current total
    score: float | None = None
    points_possible: float | None = None
    grade: str | None = None
    graded_at: str | None = None
    url: str | None = None


@dataclass
class SiteRunReport:
    """Filled by a collector while it reads one site; collect_all stores and audits it after ingest."""
    site_name: str
    requests: int = 0
    endpoint_failures: list[dict[str, Any]] = field(default_factory=list)
    fallbacks: list[str] = field(default_factory=list)
    grades: list[GradeRecord] = field(default_factory=list)
    closed_external_ids: set[str] = field(default_factory=set)
    counts: dict[str, int] = field(default_factory=dict)
    hosts: set[str] = field(default_factory=set)
    time_limit_hit: bool = False
    budget_reached: bool = False  # the site's page budget stopped the run (what was read is kept)
    source_prefix: str = ""  # the reader's source-name prefix (closes only this site's submitted items)
    needs_reteach: bool = False  # a taught recipe no longer replays (the owner is told once)
    # a taught recipe replayed only after code-found replacements for moved steps: the repaired recipe and
    # what changed, staged for the owner's approval after ingest (recipe_admin.stage_repair), never applied here
    recipe_repair: dict[str, Any] | None = None

    def fail(self, endpoint: str, status: int | str) -> None:
        """Record an endpoint that did not answer (HTTP status or error type); repeats are counted."""
        for f in self.endpoint_failures:
            if f["endpoint"] == endpoint and f["status"] == status:
                f["count"] += 1
                return
        self.endpoint_failures.append({"endpoint": endpoint, "status": status, "count": 1})

    def count(self, key: str, n: int = 1) -> None:
        self.counts[key] = self.counts.get(key, 0) + n

    def summary(self) -> dict[str, Any]:
        """Counts and endpoint names only: no titles, no course names, no URLs."""
        return {
            "requests": self.requests, "endpoint_failures": self.endpoint_failures[:20],
            "fallbacks": sorted(set(self.fallbacks)), "grades": len(self.grades),
            "submitted": len(self.closed_external_ids), "counts": dict(sorted(self.counts.items())),
            "hosts": sorted(self.hosts), "time_limit_hit": self.time_limit_hit,
            "budget_reached": self.budget_reached, "needs_reteach": self.needs_reteach,
            "recipe_repair_proposed": self.recipe_repair is not None,
        }
