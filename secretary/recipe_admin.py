"""Teach mode controls (docs/PORTAL_READER_SPEC.md section 6), shared by chat and the dashboard.

What needs what (the same tiers as sites, secretary/site_admin.py):
- start / cancel teaching, show a recipe, replay a recipe: no card (T1 / T0). Teaching opens the site's start
  page in a new tab of the agent Chrome and only records the owner's own clicks; a replay only reads.
- save a recipe: by chat always a signed card (T2) that lists every step kept, every step refused and why.
  On the dashboard it is saved at once, unless it adds a host the reader may open: then the same signed
  approval card as adding hosts to a site.
- delete a recipe: by chat a confirm card; on the dashboard the Delete button (with a confirm) deletes it.

A recipe never holds anything typed: steps that typed, submitted, selected or uploaded are refused when it is
built (collectors/portal/teach.py), and the stored recipe is checked again before every run.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable

from secretary import requestlog
from secretary.collectors import sites as site_profiles
from secretary.collectors.cdp import SessionExpired, connect_cdp
from secretary.collectors.portal import teach
from secretary.collectors.portal.links import url_path
from secretary.collectors.sites import Site, SiteError, SiteRunReport
from secretary.site_admin import snapshot
from secretary.store import repo

_ROLE_WORD = {"link": "link", "tab": "tab", "menuitem": "menu item", "treeitem": "tree item"}


def _path(url: str) -> str:
    return url_path(url)


def recipe_hash(raw: Any) -> str:
    """A short fingerprint of a stored recipe (dict as loaded, or JSON text), so a card can check it is unchanged."""
    if raw is None or raw == "":
        return ""
    text = raw if isinstance(raw, str) else json.dumps(raw, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _check_generic(site: Site) -> None:
    if site.kind != "generic":
        raise SiteError(f"{site.name} is a {site.kind} site: its reader already knows the way. "
                        "Teaching is for portals (generic sites).")


def step_lines(steps: Iterable[dict[str, Any]], *, start_url: str = "") -> list[str]:
    out = []
    if start_url:
        out.append(f"Start: {start_url}")
    for i, s in enumerate(steps, start=1):
        where = f" -> {_path(s.get('url_after', ''))}" if s.get("url_after") else ""
        keep = "" if s.get("keep", True) else " (opened, not read)"
        if s.get("role"):
            out.append(f"{i}. Click {_ROLE_WORD.get(s['role'], s['role'])} \"{s.get('text', '')}\"{where}{keep}")
        else:
            out.append(f"{i}. Go to {_path(s.get('url_after', ''))}{keep}")
    return out


# ---------------------------------------------------------------- start / cancel / show

def teach_start(conn: sqlite3.Connection, site: Site, *, db_key: str, cdp_url: str, now: datetime) -> str:
    _check_generic(site)
    try:
        teach.start_teaching(db_key, site, cdp_url=cdp_url)
    except Exception as exc:  # noqa: BLE001 - Chrome closed, CDP refused: say so, change nothing
        return (f"I could not open {site.name} in the agent Chrome ({type(exc).__name__}). Start the agent Chrome "
                "(port 9333), sign in there yourself, then ask again.")
    detail: dict[str, Any] = {"site_id": site.id}
    if (rid := requestlog.current()) is not None:
        detail["request_id"] = rid
    repo.audit(conn, "owner", "teach_start", detail, now=now)
    return (f"Teaching {site.name}: I opened its start page in a new tab of the agent Chrome. Click through to the "
            f"pages you want me to read (timetable, exam schedule, notices). Don't type anything there; forms are "
            f"blocked while I record. Then say \"done teaching {site.name}\" (or \"done teaching {site.name} keep 1 3\" "
            "to read only some of the steps), or \"cancel teaching\".")


def teach_cancel(conn: sqlite3.Connection, site: Site, *, db_key: str, now: datetime) -> str:
    events = teach.stop_teaching(db_key, int(site.id))
    teach.drop_finished(db_key, int(site.id))
    if events is None:
        return f"I was not recording {site.name}."
    repo.audit(conn, "owner", "teach_cancel", {"site_id": site.id}, now=now)
    return f"Stopped teaching {site.name}. Nothing was saved."


def describe_recipe(site: Site) -> str:
    if not site.recipe:
        hint = " Say \"teach " + site.name + "\" to show me the way." if site.kind == "generic" else ""
        return f"{site.name} has no taught steps.{hint}"
    try:
        recipe = teach.parse_recipe(site.recipe, allowed_hosts=site.allowed_hosts)
    except teach.RecipeError:
        return f"{site.name}'s taught steps are no longer valid; they are not run. Teach it again or delete them."
    lines = [f"Taught steps for {site.name} (replayed first on each run, read only):",
             *step_lines(recipe["steps"], start_url=site.start_url)]
    return "\n".join(lines)


# ---------------------------------------------------------------- save

@dataclass(frozen=True)
class SavePlan:
    site_id: int
    before: dict[str, Any]
    recipe: dict[str, Any]
    refused: list[dict[str, Any]]
    new_hosts: tuple[str, ...]

    def arguments(self) -> dict[str, Any]:
        return {"site_id": self.site_id, "before": self.before, "recipe": self.recipe,
                "refused": self.refused, "new_hosts": list(self.new_hosts)}

    @property
    def target(self) -> str:
        return f"site:{self.site_id}"


def plan_save(conn: sqlite3.Connection, site: Site, *, db_key: str, keep: Iterable[int] | None,
              now: datetime, extra_danger: Iterable[str] = ()) -> SavePlan:
    """The recipe from the owner's recorded clicks (recording stops here). Raises SiteError."""
    _check_generic(site)
    events = teach.finish_teaching(db_key, int(site.id))
    if events is None:
        raise SiteError(f"I am not teaching {site.name} right now. Say \"teach {site.name}\" first.")
    keep_list = sorted({int(k) for k in keep}) if keep else None
    draft = teach.build_recipe(events, start_url=site.start_url, allowed_hosts=site.allowed_hosts,
                               signin_hosts=site.signin_hosts, extra_danger=extra_danger, keep=keep_list)
    if not draft.steps:
        why = "; ".join(f"step {r['step']}: {r['reason']}" for r in draft.refused[:5])
        raise SiteError(f"No step I could keep was recorded for {site.name}." + (f" Refused: {why}." if why else
                        " Click the links or menu items that lead to the pages you want, then say done."))
    if draft.new_hosts:
        after_hosts = [*site.allowed_hosts, *draft.new_hosts]
        try:
            site_profiles.clean_hosts(after_hosts)
            site_profiles.new_site(name=site.name, start_url=site.start_url, kind=site.kind,
                                   allowed_hosts=after_hosts, signin_hosts=site.signin_hosts)
        except SiteError as exc:
            raise SiteError(f"A step went to a host I can't add: {exc}") from None
    recipe = draft.recipe(now=now)
    return SavePlan(int(site.id), snapshot(site) | {"recipe_hash": recipe_hash(site.recipe)}, recipe,
                    draft.refused, tuple(draft.new_hosts))


def describe_save(site: Site, plan: SavePlan) -> str:
    lines = [f"Save the steps you showed me for \"{site.name}\":", *step_lines(plan.recipe["steps"])]
    if plan.refused:
        lines.append("Not saved:")
        lines += [f"- step {r['step']} \"{r['label']}\": {r['reason']}" for r in plan.refused[:10]]
    if plan.new_hosts:
        lines.insert(0, "Safety: this lets the reader open more hosts.")
        lines.append(f"New hosts: {', '.join(plan.new_hosts)}. Hosts it may open after this: "
                     f"{', '.join([*site.allowed_hosts, *plan.new_hosts])}.")
    if site.recipe:
        lines.append("This replaces the steps saved before.")
    lines.append("Each run replays these clicks (read only: no typing, no submitting), then reads the site as usual.")
    return "\n".join(lines)


def apply_save(conn: sqlite3.Connection, arguments: dict[str, Any], *, now: datetime, via: str) -> dict[str, Any]:
    """Store the signed recipe if the site is still what the owner saw. New hosts are added with it."""
    try:
        site_id = int(arguments["site_id"])
        before, recipe = dict(arguments["before"]), dict(arguments["recipe"])
        new_hosts = [str(h) for h in arguments.get("new_hosts") or []]
    except (KeyError, TypeError, ValueError):
        return {"ok": False, "message": "The approval does not match this site. Nothing was saved."}
    site = repo.get_site(conn, site_id)
    if site is None:
        return {"ok": False, "message": "That site was removed. Nothing was saved."}
    if snapshot(site) | {"recipe_hash": recipe_hash(site.recipe)} != before:
        return {"ok": False, "message": f"{site.name} changed since you saw it. Nothing was saved; teach it again."}
    hosts = list(dict.fromkeys([*site.allowed_hosts, *new_hosts]))
    try:
        if new_hosts:
            checked = site_profiles.new_site(name=site.name, start_url=site.start_url, kind=site.kind,
                                             allowed_hosts=hosts, signin_hosts=site.signin_hosts)
            hosts = list(checked.allowed_hosts)
        parsed = teach.parse_recipe(recipe, allowed_hosts=hosts)
    except (SiteError, teach.RecipeError):
        return {"ok": False, "message": "These steps are not valid any more. Nothing was saved."}
    if parsed is None:
        return {"ok": False, "message": "There are no steps to save."}
    fields: dict[str, Any] = {"recipe": parsed}
    if new_hosts:
        fields["allowed_hosts"] = hosts
    repo.update_site(conn, site_id, **fields)
    conn.execute("DELETE FROM setting WHERE key = ?", (f"reteach:{site_id}",))  # a new re-teach DM may follow
    conn.commit()
    detail: dict[str, Any] = {"site_id": site_id, "steps": len(parsed["steps"]),
                              "refused": len(arguments.get("refused") or []), "new_hosts": new_hosts, "via": via}
    if (rid := requestlog.current()) is not None:
        detail["request_id"] = rid
    repo.audit(conn, "owner", "recipe_save", detail, now=now)
    n = len(parsed["steps"])
    return {"ok": True, "site_id": site_id,
            "message": f"Saved {n} step{'s' if n != 1 else ''} for {site.name}. They run on the next collect."}


# ---------------------------------------------------------------- delete

def delete_arguments(site: Site) -> dict[str, Any]:
    return {"site_id": int(site.id), "recipe_hash": recipe_hash(site.recipe)}


def describe_delete(site: Site) -> str:
    n = 0
    try:
        parsed = teach.parse_recipe(site.recipe, allowed_hosts=site.allowed_hosts)
        n = len(parsed["steps"]) if parsed else 0
    except teach.RecipeError:
        pass
    return (f"Delete the taught steps for \"{site.name}\" ({n} step{'s' if n != 1 else ''})? The reader then reads "
            f"{site.name} from its start page. The site and its hosts stay.")


def apply_delete(conn: sqlite3.Connection, arguments: dict[str, Any], *, now: datetime, via: str) -> dict[str, Any]:
    try:
        site_id = int(arguments["site_id"])
    except (KeyError, TypeError, ValueError):
        return {"ok": False, "message": "The approval does not match this site. Nothing was deleted."}
    site = repo.get_site(conn, site_id)
    if site is None:
        return {"ok": False, "message": "That site was removed."}
    if not site.recipe:
        return {"ok": False, "message": f"{site.name} has no taught steps."}
    if recipe_hash(site.recipe) != arguments.get("recipe_hash"):
        return {"ok": False, "message": f"{site.name}'s steps changed since you saw them. Nothing was deleted."}
    repo.update_site(conn, site_id, recipe=None)
    conn.execute("DELETE FROM setting WHERE key = ?", (f"reteach:{site_id}",))
    conn.commit()
    detail: dict[str, Any] = {"site_id": site_id, "via": via}
    if (rid := requestlog.current()) is not None:
        detail["request_id"] = rid
    repo.audit(conn, "owner", "recipe_delete", detail, now=now)
    return {"ok": True, "message": f"Deleted the taught steps for {site.name}. It is read from its start page."}


# ---------------------------------------------------------------- replay (a read-only check, nothing stored)

def replay(conn: sqlite3.Connection, site: Site, *, cdp_url: str, now: datetime, extra_danger: Iterable[str] = (),
           clock=time.monotonic) -> dict[str, Any]:
    """Open the start page and replay the recipe in the agent Chrome, through the ReadOnlyPage, within the
    site's page budget and time limit. Reports which steps worked; stores nothing and asks no model."""
    from secretary.collectors.portal.readonly import NavigationRefused, ReadOnlyPage
    from secretary.collectors.portal.reader import PortalSession, RunLimit

    if not site.recipe:
        return {"ok": False, "message": f"{site.name} has no taught steps to replay."}
    try:
        recipe = teach.parse_recipe(site.recipe, allowed_hosts=site.allowed_hosts)
    except teach.RecipeError:
        return {"ok": False, "message": f"{site.name}'s taught steps are no longer valid. Teach it again."}
    report = SiteRunReport(site_name=site.name)
    try:
        with connect_cdp(cdp_url) as browser:
            ctx = browser.contexts[0] if browser.contexts else browser.new_context()
            holder: dict = {}
            page = ReadOnlyPage(ctx.new_page(), allowed_hosts=site.allowed_hosts, signin_hosts=site.signin_hosts,
                                extra_danger=tuple(extra_danger),
                                timeout_ms=lambda: holder["s"].remaining_ms() if "s" in holder else 30_000)
            session = PortalSession(page=page, site_name=site.name, allowed_hosts=site.allowed_hosts,
                                    signin_hosts=site.signin_hosts, page_budget=site.page_budget,
                                    deadline=clock() + site.time_limit_s, clock=clock, report=report, now=now,
                                    extra_danger=tuple(extra_danger))
            holder["s"] = session
            try:
                session.open_url(site.start_url, start=True)
                ok = teach.replay_recipe(session, recipe)
            except RunLimit:
                ok = False
            except NavigationRefused:
                ok = False
            finally:
                page.close()
    except SessionExpired:
        return {"ok": False, "message": f"{site.name} needs you to sign in again in the agent Chrome first."}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "message": f"I could not replay {site.name} ({type(exc).__name__}). Is the agent "
                                        "Chrome open?"}
    repo.audit(conn, "owner", "recipe_replay", {"site_id": site.id, "ok": ok, "requests": report.requests,
                                                "counts": dict(report.counts)}, now=now)
    titles = [p.title for p in session.pages][:8]
    read = "; ".join(titles) if titles else "no new page text"
    if ok:
        return {"ok": True, "message": f"Replayed {len(recipe['steps'])} steps for {site.name}. Read: {read}."}
    return {"ok": False, "message": f"The taught steps for {site.name} no longer work (read so far: {read}). "
                                    "Teach it again; until then the reader reads it from its start page."}
