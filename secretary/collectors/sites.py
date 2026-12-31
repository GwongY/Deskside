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

KINDS = ("canvas", "moodle", "blackboard", "brightspace", "generic", "outlook", "whatsapp")
# Outlook on the web (any school or work account, and personal outlook.live.com): read by
# portal/outlook_web.py, which lets through only Outlook's own read requests.
OUTLOOK_HOSTS = ("outlook.office.com", "outlook.office365.com", "outlook.live.com", "outlook.cloud.microsoft")
OUTLOOK_SIGNIN = ("login.live.com", "login.microsoftonline.com")
GMAIL_HOSTS = ("mail.google.com",)
GMAIL_SIGNIN = ("accounts.google.com",)
WHATSAPP_HOSTS = ("web.whatsapp.com",)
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
    if host in OUTLOOK_HOSTS:
        return "outlook"
    if host in WHATSAPP_HOSTS:
        return "whatsapp"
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
    default_signin = GMAIL_SIGNIN if host in GMAIL_HOSTS else ()
    if not 1 <= int(page_budget) <= 200:
        raise SiteError("Page budget must be between 1 and 200.")
    if not 10 <= int(time_limit_s) <= 600:
        raise SiteError("Time limit must be between 10 and 600 seconds.")
    return Site(id=None, name=clean_name(name), start_url=url, kind=k, allowed_hosts=allowed,
                signin_hosts=clean_hosts(signin_hosts) or default_signin, page_budget=int(page_budget),
                time_limit_s=int(time_limit_s), enabled=bool(enabled))


# ---------- presets and defaults ----------

_POLYU_SIGNIN = tuple(sorted(EXPIRED_HOSTS))
# A school's single sign-on hosts, attached to its portals so "signed out" is recognised. Only schools whose
# hosts were checked by hand are listed; others get none until the student adds a sign-in host.
SIGNIN_BY_SCHOOL: dict[str, tuple[str, ...]] = {"PolyU": _POLYU_SIGNIN}

# Extra named portals beyond each school's main learning site (from registry.py). Written by hand and never
# looked up on the web; PolyU's were checked against the addresses on Bosco's PC (20 Dec 2026). A school is
# never assumed: "add my eStudent" works because only one school here has an eStudent, and "add my Canvas"
# asks which school when several run Canvas.
EXTRA_PORTALS: tuple[dict, ...] = (
    {"school": "PolyU", "code": "PolyU-eStudent", "label": "eStudent", "display": "eStudent", "kind": "generic",
     "start_url": "https://www38.polyu.edu.hk/eStudent/", "names": ("estudent", "e-student", "e student")},
    {"school": "PolyU", "code": "PolyU-Canvas", "label": "Canvas", "kind": "canvas",
     "start_url": "https://canvas.polyu.edu.hk", "names": ("canvas",)},
)
_LMS_NAMES = ("lms", "learning site", "e-learning", "elearning")
# Portals that belong to no one school: Outlook on the web serves every school and work account.
GENERAL_PORTALS: tuple[dict, ...] = (
    {"school": "", "university": "Microsoft", "code": "Outlook", "label": "Outlook", "display": "Outlook",
     "kind": "outlook", "start_url": "https://outlook.office.com/mail/",
     "names": ("outlook", "outlook web", "outlook on the web", "school email", "school mail", "email", "mail",
               "webmail", "owa")},
    {"school": "", "university": "Google", "code": "Gmail", "label": "Gmail", "display": "Gmail",
     "kind": "generic", "start_url": "https://mail.google.com/mail/u/0/",
     "names": ("gmail", "google mail")},
    {"school": "", "university": "WhatsApp", "code": "WhatsApp", "label": "WhatsApp", "display": "WhatsApp",
     "kind": "whatsapp", "start_url": "https://web.whatsapp.com/",
     "names": ("whatsapp", "whatsapp web", "wa")},
)


def school_portals() -> list[dict]:
    """Every named portal, for any school: each Hong Kong university's main learning site, then the extras."""
    from secretary.collectors.registry import HK_UGC_UNIVERSITIES  # here: registry imports the collectors

    out = [{"school": p.code, "university": p.name, "code": p.code, "label": p.lms_kind.capitalize(),
            "kind": p.lms_kind, "start_url": f"https://{p.lms_domain}", "names": (p.lms_kind,) + _LMS_NAMES}
           for p in HK_UGC_UNIVERSITIES.values()]
    for x in EXTRA_PORTALS:
        out.append(dict(x, university=HK_UGC_UNIVERSITIES[x["school"]].name))
    return out + [dict(x) for x in GENERAL_PORTALS]


def school_domains() -> dict[str, str]:
    """School code -> its own domain (learn.polyu.edu.hk -> polyu.edu.hk), to tell a school from a site's host."""
    from secretary.collectors.registry import HK_UGC_UNIVERSITIES

    return {p.code: p.lms_domain.split(".", 1)[1] for p in HK_UGC_UNIVERSITIES.values()}


def schools_of_hosts(hosts: Iterable[str]) -> set[str]:
    """Which schools the student's own sites belong to (from their hosts), so a bare "add my Canvas" can pick."""
    found = set()
    for code, dom in school_domains().items():
        for h in hosts:
            h = (h or "").lower()
            if h == dom or h.endswith("." + dom):
                found.add(code)
    return found


def find_portal(name: str, *, hosts: Iterable[str] = ()) -> tuple[dict | None, list[dict]]:
    """A portal by the words a student uses ("CityU Canvas", "my eStudent", "HKU Moodle").

    Returns (portal, []) for one match, (None, options) when several schools fit and none was named (the
    caller asks which school), (None, []) when nothing fits. `hosts` are the student's own site hosts: a
    school is only inferred from them, never assumed."""
    words = (name or "").casefold().replace("@", " ").split()
    codes = {c.casefold(): c for c in school_domains()}
    school = next((codes[w] for w in words if w in codes), None)
    key = " ".join(w for w in words if w not in codes and w not in ("my", "the", "our", "school", "uni"))
    if not key:
        return None, []
    hits = [p for p in school_portals() if key in p["names"] or key == p["label"].casefold()]
    if school:
        hits = [p for p in hits if p["school"] in (school, "")]
    elif len(hits) > 1:
        mine = schools_of_hosts(hosts)
        narrowed = [p for p in hits if p["school"] in mine]
        if narrowed:
            hits = narrowed
    if len(hits) == 1:
        return hits[0], []
    return None, hits


def _display(p: dict) -> str:
    """The name a new site gets: "CityU Canvas", or a portal's own unique name ("eStudent")."""
    return p.get("display") or f"{p['school']} {p['label']}"


def presets() -> list[dict[str, str]]:
    """Suggestions only: choosing one pre-fills kind and start URL. The student can add any URL.
    Every school's portals, in the same order for everyone (no school comes first)."""
    return [{"code": p["code"], "label": _display(p), "university": p["university"],
             "kind": p["kind"], "start_url": p["start_url"]} for p in school_portals()]


def preset(code: str) -> dict[str, str] | None:
    key = (code or "").strip().casefold()
    p = next((x for x in school_portals() if x["code"].casefold() == key), None)
    if p is None:
        return None
    signin = OUTLOOK_SIGNIN if p["kind"] == "outlook" else SIGNIN_BY_SCHOOL.get(p["school"], ())
    # Outlook moves between its own hosts (outlook.office.com now redirects to outlook.cloud.microsoft, seen 21 Dec)
    extra = ("outlook.office365.com", "outlook.cloud.microsoft") if p["kind"] == "outlook" else ()
    return {"code": p["code"], "label": _display(p), "university": p["university"],
            "kind": p["kind"], "start_url": p["start_url"], "signin_hosts": signin, "allowed_hosts": extra}


# No site is added for a new student: which school they attend is theirs to say ("add my HKU Moodle", a
# preset in Settings, or "add this tab"). Installs from before site profiles already have their sites stored.
DEFAULT_SITES: tuple[Site, ...] = ()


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
