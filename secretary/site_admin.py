"""Sites by chat and by the dashboard edit form (docs/PORTAL_READER_SPEC.md section 3).

The reader stays read-only whatever is changed here: a site only says which pages may be opened (GET),
never what to type or submit. What needs what:

- list, show, turn on/off: no card (local config, T1; turning off only narrows what is read).
- add a site by chat when the owner typed the exact https address in their own message, and the site's only
  allowed host is that address's host: added at once, no card (the owner chose this "middle way", 13 Dec 2026).
- add a site from a preset or any other address the code worked out, or any change that adds a host the reader
  may open (start URL on a new host, an allowed host, a sign-in host): a signed approval card that names the
  site, its kind, its start URL and every host.
- add a site from the dashboard form: saved at once (the owner typed it there).
- both no-card adds are undoable for 7 days ("undo that", or Undo in What I did), while the site is unchanged.
- text the bot read (mail, pages, files, pasted text) never adds a site at all (chat/admin_intents.py).
- other edits (page budget, time limit, name, kind) from chat: a confirm card naming the old and new value.
  From the dashboard form they are saved at once (the owner typed them there).
- remove a site: a confirm card; its stored grades go with it. Items already collected stay.

Every value is checked by collectors/sites.py (https only, public host names only: IP addresses, localhost
and private names are refused, the existing SSRF block).
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from secretary import requestlog
from secretary.collectors import sites as site_profiles
from secretary.collectors.sites import Site, SiteError
from secretary.store import repo

FIELDS = ("name", "start_url", "kind", "allowed_hosts", "signin_hosts", "page_budget", "time_limit_s", "enabled")
_NOT_READ_YET = {"brightspace"}  # adapters not built yet: the site is stored but not read


def snapshot(site: Site) -> dict[str, Any]:
    return {"name": site.name, "start_url": site.start_url, "kind": site.kind,
            "allowed_hosts": list(site.allowed_hosts), "signin_hosts": list(site.signin_hosts),
            "page_budget": site.page_budget, "time_limit_s": site.time_limit_s, "enabled": bool(site.enabled)}


def find_site(conn: sqlite3.Connection, name: str) -> Site | None:
    """By exact name (case-insensitive), else the one site whose name or host contains the words."""
    text = " ".join((name or "").split()).strip(" .!?\"'")
    if not text:
        return None
    exact = repo.get_site_by_name(conn, text)
    if exact is not None:
        return exact
    low = text.casefold()
    hits = [s for s in repo.list_sites(conn) if low in s.name.casefold() or low == s.host or
            (len(low) >= 4 and low in s.host)]
    return hits[0] if len(hits) == 1 else None


def unknown_site_text(conn: sqlite3.Connection, name: str) -> str:
    names = ", ".join(s.name for s in repo.list_sites(conn)) or "(none)"
    return f"I can't find one site called \"{(name or '').strip()[:40]}\". Your sites: {names}."


def list_text(conn: sqlite3.Connection, tz: Any) -> str:
    from secretary.bot import commands

    return commands.build_sites_text(repo.list_sites(conn), tz=tz)


# ---------------------------------------------------------------- add

def plan_add(conn: sqlite3.Connection, *, name: str | None, url: str | None, preset_code: str | None,
             extra_hosts: list[str] | tuple[str, ...] = ()) -> Site:
    kind = None
    signin: tuple[str, ...] = ()
    if preset_code:
        p = site_profiles.preset(preset_code)
        if p is None:
            raise SiteError("I don't know that preset. Give the site's https address instead.")
        url, kind, name = url or p["start_url"], p["kind"], name or p["label"]
        signin = tuple(p.get("signin_hosts") or ())
        extra_hosts = (*extra_hosts, *(p.get("allowed_hosts") or ()))
    if not url:
        raise SiteError("Give the site's https address, for example \"add my eStudent https://...\".")
    clean_url = site_profiles.clean_start_url(url)
    if not name:
        name = site_profiles.host_of(clean_url).split(".")[0].capitalize() or "Site"
    site = site_profiles.new_site(name=name, start_url=clean_url, kind=kind, allowed_hosts=extra_hosts,
                                  signin_hosts=signin)
    if repo.get_site_by_name(conn, site.name) is not None:
        raise SiteError(f"A site called {site.name} already exists. Give the new one another name.")
    return site


def typed_add_ok(site: Site, typed_url: str, user_text: str) -> bool:
    """True when the owner's own message holds the exact address and the site opens only that address's host,
    so the card would show nothing the owner did not type."""
    url = (typed_url or "").strip()
    if not url or url not in (user_text or ""):
        return False
    host = site_profiles.host_of(site.start_url)
    return (tuple(site.allowed_hosts) == (host,) and not site.signin_hosts
            and host == site_profiles.host_of(site_profiles.clean_start_url(url)) and host in user_text.lower())


def add_typed(conn: sqlite3.Connection, *, name: str | None, url: str, now: datetime) -> str:
    """Add a site whose exact address the owner typed (no card). Only chat/service.py builds the intent that calls
    this, after typed_add_ok() checked the owner's own message. Checked again here: one host, the address's own."""
    try:
        repo.ensure_default_sites(conn, now=now)
        site = plan_add(conn, name=name, url=url, preset_code=None)
    except SiteError as exc:
        return str(exc)
    if not typed_add_ok(site, url, url):
        return "I add a site without a card only when your message has its exact https address. Nothing was added."
    try:
        site_id = repo.add_site(conn, site, now=now)
    except SiteError as exc:
        return str(exc)
    detail: dict[str, Any] = {"site_id": site_id, "kind": site.kind, "host": site.host,
                              "hosts": list(site.allowed_hosts), "via": "typed"}
    if (rid := requestlog.current()) is not None:
        detail["request_id"] = rid
    repo.audit(conn, "owner", "site_add", detail, now=now)
    from secretary import undo

    undo.record_site_add(conn, site_id, now=now)
    msg = (f"Added {site.name} ({site.kind}). It opens only {site.host}, reads pages and never types, signs in "
           f"or submits. It is read on the next collect. Say \"undo that\" to take it off.")
    if site.kind in _NOT_READ_YET:
        msg = (f"Added {site.name}. {site.kind.capitalize()} sites are not read yet; it is stored for later. "
               f"Say \"undo that\" to take it off.")
    return msg


def add_arguments(site: Site) -> dict[str, Any]:
    return {"site": snapshot(site)}


def add_target(site: Site) -> str:
    return f"new:{site.name}"


def describe_add(site: Site) -> str:
    lines = [f"Add the site \"{site.name}\" ({site.kind}) for the reader to open.",
             f"Start page: {site.start_url}",
             f"Hosts it may open: {', '.join(site.allowed_hosts)}"]
    if site.signin_hosts:
        lines.append(f"Sign-in pages it recognises (never fills): {', '.join(site.signin_hosts)}")
    lines.append(f"Up to {site.page_budget} requests and {site.time_limit_s} s per run. "
                 "The scheduled reader only reads pages: no typing, signing in or submitting. "
                 "Browsing it from chat asks your approval before any step that changes the site.")
    if site.kind in _NOT_READ_YET:
        lines.append(f"Note: {site.kind} sites are stored but not read yet (that reader is not built).")
    return "\n".join(lines)


def execute_add(conn: sqlite3.Connection, target: str, arguments: dict[str, Any], *, now: datetime) -> dict[str, Any]:
    data = arguments.get("site")
    if not isinstance(data, dict) or target != f"new:{data.get('name')}":
        return {"ok": False, "message": "The approval does not match this site. Nothing was added."}
    try:
        site = site_profiles.new_site(name=data["name"], start_url=data["start_url"], kind=data["kind"],
                                      allowed_hosts=data["allowed_hosts"], signin_hosts=data["signin_hosts"],
                                      page_budget=data["page_budget"], time_limit_s=data["time_limit_s"])
    except (SiteError, KeyError, TypeError, ValueError):
        return {"ok": False, "message": "The approved site is not valid any more. Nothing was added."}
    if snapshot(site) != data:  # every host the card showed, and no other
        return {"ok": False, "message": "The approval does not match this site. Nothing was added."}
    repo.ensure_default_sites(conn, now=now)
    try:
        site_id = repo.add_site(conn, site, now=now)
    except SiteError as exc:
        return {"ok": False, "message": str(exc)}
    detail: dict[str, Any] = {"site_id": site_id, "kind": site.kind, "host": site.host,
                              "hosts": list(site.allowed_hosts), "via": "approval"}
    if (rid := requestlog.current()) is not None:
        detail["request_id"] = rid
    repo.audit(conn, "owner", "site_add", detail, now=now)
    msg = f"Added {site.name}. It is read on the next collect."
    if site.kind in _NOT_READ_YET:
        msg = f"Added {site.name}. {site.kind.capitalize()} sites are not read yet; it is stored for later."
    return {"ok": True, "site_id": site_id, "message": msg}


# ---------------------------------------------------------------- edit

@dataclass(frozen=True)
class EditPlan:
    site_id: int
    before: dict[str, Any]
    after: dict[str, Any]
    new_hosts: tuple[str, ...]  # hosts the reader may open (or recognise) that it could not before

    @property
    def changed(self) -> list[str]:
        return [f for f in FIELDS if self.before[f] != self.after[f]]

    def arguments(self) -> dict[str, Any]:
        return {"site_id": self.site_id, "before": self.before, "after": self.after,
                "new_hosts": list(self.new_hosts)}


def _validated(after: dict[str, Any]) -> dict[str, Any]:
    site = site_profiles.new_site(
        name=after["name"], start_url=after["start_url"], kind=after["kind"],
        allowed_hosts=after["allowed_hosts"], signin_hosts=after["signin_hosts"],
        page_budget=int(after["page_budget"]), time_limit_s=int(after["time_limit_s"]),
        enabled=bool(after["enabled"]))
    return snapshot(site)


def plan_edit(conn: sqlite3.Connection, site: Site, changes: dict[str, Any]) -> EditPlan:
    """`changes`: field -> new value (lists for the host fields). Validated as a whole; raises SiteError."""
    bad = set(changes) - set(FIELDS)
    if bad:
        raise SiteError("Only name, start URL, kind, hosts, page budget, time limit and on/off can be changed.")
    before = snapshot(site)
    after = dict(before)
    after.update({k: (list(v) if k in ("allowed_hosts", "signin_hosts") else v) for k, v in changes.items()})
    try:
        after = _validated(after)
    except (TypeError, ValueError) as exc:
        if isinstance(exc, SiteError):
            raise
        raise SiteError("Page budget and time limit are whole numbers.") from None
    other = repo.get_site_by_name(conn, after["name"])
    if other is not None and other.id != site.id:
        raise SiteError(f"A site called {after['name']} already exists.")
    old_hosts = set(before["allowed_hosts"]) | set(before["signin_hosts"])
    new_hosts = tuple(h for h in [*after["allowed_hosts"], *after["signin_hosts"]] if h not in old_hosts)
    plan = EditPlan(int(site.id), before, after, tuple(dict.fromkeys(new_hosts)))
    if not plan.changed:
        raise SiteError(f"Nothing to change: {site.name} already has those values.")
    return plan


_FIELD_LABEL = {"name": "name", "start_url": "start page", "kind": "kind", "allowed_hosts": "hosts it may open",
                "signin_hosts": "sign-in pages", "page_budget": "page limit", "time_limit_s": "time limit",
                "enabled": "on/off"}


def _show(field: str, value: Any) -> str:
    if field in ("allowed_hosts", "signin_hosts"):
        return ", ".join(value) or "(none)"
    if field == "enabled":
        return "on" if value else "off"
    if field == "time_limit_s":
        return f"{value} s"
    if field == "page_budget":
        return f"{value} requests"
    return str(value)


def describe_edit(plan: EditPlan) -> str:
    name = plan.before["name"]
    lines = [f"Change site \"{name}\":"]
    for f in plan.changed:
        lines.append(f"- {_FIELD_LABEL[f]}: {_show(f, plan.before[f])} -> {_show(f, plan.after[f])}")
    if plan.new_hosts:
        lines.insert(0, "Safety: this lets the reader open more hosts.")
        lines.append(f"New hosts: {', '.join(plan.new_hosts)}. Hosts it may open after this: "
                     f"{', '.join(plan.after['allowed_hosts'])}.")
    lines.append("You can undo it from What I did for 7 days.")
    return "\n".join(lines)


def apply_edit(conn: sqlite3.Connection, plan_args: dict[str, Any], *, now: datetime, via: str) -> dict[str, Any]:
    """Write `after` if the site still equals `before` (the values the owner saw). Undoable."""
    from secretary import undo

    try:
        site_id = int(plan_args["site_id"])
        before, after = dict(plan_args["before"]), dict(plan_args["after"])
    except (KeyError, TypeError, ValueError):
        return {"ok": False, "message": "The approval does not match this site. Nothing changed."}
    site = repo.get_site(conn, site_id)
    if site is None:
        return {"ok": False, "message": "That site was removed. Nothing changed."}
    if snapshot(site) != before:
        return {"ok": False, "message": f"{site.name} changed since you saw it. Nothing changed; ask again."}
    try:
        if _validated(after) != after:
            raise SiteError("changed")
    except (SiteError, KeyError, TypeError, ValueError):
        return {"ok": False, "message": "The new values are not valid any more. Nothing changed."}
    other = repo.get_site_by_name(conn, after["name"])
    if other is not None and other.id != site_id:
        return {"ok": False, "message": f"A site called {after['name']} already exists. Nothing changed."}
    changed = {f: after[f] for f in FIELDS if before[f] != after[f]}
    tr = undo.begin(conn, "site_change", {"site_id": site_id})
    repo.update_site(conn, site_id, **changed)
    old_hosts = set(before["allowed_hosts"]) | set(before["signin_hosts"])
    detail: dict[str, Any] = {"site_id": site_id, "fields": sorted(changed), "via": via,
                              "new_hosts": [h for h in [*after["allowed_hosts"], *after["signin_hosts"]]
                                            if h not in old_hosts]}
    if (rid := requestlog.current()) is not None:
        detail["request_id"] = rid
    repo.audit(conn, "owner", "site_edit", detail, now=now)
    undo.finish(tr, conn, now=now)
    parts = ", ".join(f"{_FIELD_LABEL[f]} {_show(f, after[f])}" for f in changed)
    return {"ok": True, "site_id": site_id, "message": f"Saved {after['name']}: {parts}. Say \"undo that\" to put it back."}


def set_enabled(conn: sqlite3.Connection, site: Site, enabled: bool, *, now: datetime) -> str:
    """Turn one site on or off (T1, no card). Undoable."""
    from secretary import undo

    word = "on" if enabled else "off"
    tr = undo.begin(conn, "site_change", {"site_id": int(site.id)})
    if not repo.set_site_enabled(conn, int(site.id), enabled):
        return f"{site.name} was already {word}."
    detail: dict[str, Any] = {"site_id": site.id, "enabled": enabled}
    if (rid := requestlog.current()) is not None:
        detail["request_id"] = rid
    repo.audit(conn, "owner", "site_enabled", detail, now=now)
    undo.finish(tr, conn, now=now)
    return f"{site.name} is {word}." + ("" if enabled else " It is skipped from the next collect.")


# ---------------------------------------------------------------- remove

def remove_arguments(site: Site) -> dict[str, Any]:
    return {"site_id": int(site.id), "before": snapshot(site)}


def describe_remove(conn: sqlite3.Connection, site: Site) -> str:
    n = conn.execute("SELECT COUNT(*) FROM grade WHERE site_id = ?", (site.id,)).fetchone()[0]
    return (f"Remove the site \"{site.name}\" ({site.kind}, {site.host})? The reader stops opening it. "
            f"{n} stored grade{'s' if n != 1 else ''} from it {'are' if n != 1 else 'is'} deleted too. "
            "Deadlines already collected from it stay. This cannot be undone; you can add it again later.")


def execute_remove(conn: sqlite3.Connection, target: str, arguments: dict[str, Any], *, now: datetime) -> dict[str, Any]:
    try:
        site_id = int(arguments["site_id"])
    except (KeyError, TypeError, ValueError):
        return {"ok": False, "message": "The approval does not match this site. Nothing was removed."}
    if target != f"site:{site_id}":
        return {"ok": False, "message": "The approval does not match this site. Nothing was removed."}
    site = repo.get_site(conn, site_id)
    if site is None:
        return {"ok": False, "message": "That site is already gone."}
    if snapshot(site) != arguments.get("before"):
        return {"ok": False, "message": f"{site.name} changed since you saw it. Nothing was removed; ask again."}
    grades = conn.execute("DELETE FROM grade WHERE site_id = ?", (site_id,)).rowcount
    conn.execute("DELETE FROM site WHERE id = ?", (site_id,))
    detail: dict[str, Any] = {"site_id": site_id, "kind": site.kind, "host": site.host, "grades": int(grades)}
    if (rid := requestlog.current()) is not None:
        detail["request_id"] = rid
    repo.audit(conn, "owner", "site_remove", detail, now=now, commit=False)
    conn.commit()
    return {"ok": True, "message": f"Removed {site.name}" + (f" and its {grades} stored grades." if grades else ".")}


def hosts_line(stats: dict | None) -> str:
    hosts = (stats or {}).get("hosts") or []
    return ", ".join(str(h) for h in hosts) if hosts else "none"


def dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True)
