"""Pages -> raw_item -> evidence-checked items. Failures stay pending and are retried next run."""
from __future__ import annotations

import inspect
import json
import logging
import sqlite3
import time
from datetime import datetime
from uuid import uuid4

from secretary.agents.graph import GraphPausedError
from secretary.agents.nodes import COURSE_CODE_RE, AgentDependencies, build_campus_agent_graph
from secretary.agents.ports import (
    AllowlistAdapter,
    PipelineCommitPort,
    PipelineExtractorPort,
    PipelinePersonalizationPort,
    SqliteAuditPort,
    SqliteDeadLetterPort,
    SqliteLmsLookupPort,
)
from secretary.agents.state import AgentStage, AgentState, RawDocument, SourceKind
from secretary.collectors.base import FetchedPage
from secretary.collectors.blackboard import collect_blackboard
from secretary.collectors.canvas import collect_canvas
from secretary.collectors.cdp import CDPConnectionError, SessionExpired, connect_cdp, connection_limit
from secretary.collectors.fixture_pages import load_fixture_pages
from secretary.collectors.gmail import _default_finance_sink, collect_gmail_messages
from secretary.collectors.moodle import collect_moodle
from secretary.collectors.portal.links import danger_words_from
from secretary.collectors.portal.outlook_web import collect_outlook_web
from secretary.collectors.portal.reader import collect_generic
from secretary.collectors.portal.teach import RecipeError, parse_recipe
from secretary.collectors.portal.whatsapp_web import collect_whatsapp_web
from secretary.collectors.registry import CollectorRegistry, default_registry
from secretary.collectors.sites import Site, SiteRunReport, host_of
from secretary.safety.allowlist import normalize_host
from secretary.config import Settings
from secretary.domain import ItemRow
from secretary.llm.client import JsonLLM
from secretary.pipeline import date_followup
from secretary.pipeline.deadlines import record_move_if_any
from secretary import lessons as lessons_mod
from secretary.pipeline import mail_warn
from secretary.pipeline.extract import extract_from_text
from secretary.pipeline.filter import decide_mail
from secretary.pipeline.lesson_prompt import LessonExample
from secretary.pipeline.opportunities import sync_opportunity_cards
from secretary import user_kind
from secretary.pipeline.triage import should_triage, skip_reason, triage_mail
from secretary.prefs import Interests, interest_verdict, load_interests, sender_key
from secretary.safety import phishing
from secretary.safety.untrusted import detect_injection
from secretary.store import repo
from secretary.store.db import connect


MAIL_KINDS = ("outlook", "whatsapp")  # course pages (Canvas, Blackboard) are never promo-filtered


MUTE_AFTER = 3  # "Not relevant" taps on one sender, with nothing ever kept from it


MODEL = "model"  # pre-check result: the local model decides (triage)
TRIAGE_REASON = "triage:promo"


def _has_high_warning(row: sqlite3.Row) -> bool:
    """True when the message has a HIGH phishing warning (pure re-check of the stored text and link record)."""
    try:
        meta_json = row["meta_json"]
    except (KeyError, IndexError):
        meta_json = None
    try:
        sender = row["name"].split(":", 1)[-1]
        return phishing.has_high(phishing.check_row(sender, row["title"], row["body_text"], meta_json))
    except Exception:  # noqa: BLE001 - a broken check keeps the mail, it never drops it
        return False


def mail_skip_decision(row: sqlite3.Row, interests: Interests,
                       muted: frozenset[str] | set[str] = frozenset(), *,
                       use_model: bool = False) -> tuple[bool, str]:
    """What happens to a pending raw item before full extraction.

    When the AI is on (`use_model=True`), the only fixed steps before it are course pages, a
    possible attack (`detect_injection` / high phishing warning), mail naming a course code, and
    senders the owner chose (keep_senders / skip_senders / muted, with owner keep words winning).
    `decide_mail` keyword sorting runs only while the AI is off (`use_model=False`), and any mail
    it skips is prefixed `offline:` so it is judged again once the AI is on.
    """
    if row["kind"] not in MAIL_KINDS:
        return False, "course_page"
    if detect_injection(row["title"] + "\n" + row["body_text"]):
        return False, "possible_injection"
    if _has_high_warning(row):
        return False, "possible_phishing"  # never skipped: it must be flagged, not silently dropped
    if not should_triage(row["title"], row["body_text"]):
        return False, "course_code"
    sender = row["name"].split(":", 1)[-1]
    sender_k = sender_key(sender)
    if sender_k and sender_k in interests.keep_senders:
        return False, "keep_sender"  # the owner approved "always keep mail from this sender": no model call
    verdict = interest_verdict(f"{row['title']}\n{row['body_text']}\n{sender}", interests)
    owner_kept = bool(verdict and verdict[0] == "keep")
    if sender_k and sender_k in interests.skip_senders and not owner_kept:
        return True, "skip_sender"  # a keep word still wins
    if sender.strip().casefold() in muted and not owner_kept:
        return True, "sender_muted"
    if use_model:
        return False, MODEL
    skip, reason = decide_mail(row["title"], row["body_text"], sender, interests)
    if skip:
        return True, f"offline:{reason}"
    return False, reason


def triage_outcome(conn: sqlite3.Connection, llm: JsonLLM, row: sqlite3.Row, interests: Interests,
                   profile: dict[str, str], *, now: datetime,
                   lessons: list[LessonExample] | None = None,
                   owner_kind: str | None = "student") -> tuple[bool, str | None]:
    """(skip, the model's short reason). Any error keeps the mail (fail open).
    The reason is untrusted text the model wrote after reading the mail: store and show it only as a quote."""
    sender = row["name"].split(":", 1)[-1]
    try:
        decision = triage_mail(llm, sender=sender, title=row["title"], body=row["body_text"],
                               interests=interests, profile=profile, lessons=lessons,
                               owner_kind=owner_kind)
    except Exception as e:  # noqa: BLE001 - type only: messages may quote mail text
        repo.audit(conn, "collector", "triage_error", {"raw_item_id": row["id"], "error": type(e).__name__}, now=now)
        return False, None
    if skip_reason(decision) is None:
        return False, None
    return True, decision.reason



def requeue_after_prefs_change(conn: sqlite3.Connection, *, now: datetime, use_model: bool = False) -> int:
    """Re-check skipped mail after the lists change; mail it brings back is handled next collect.

    With the model deciding, the lists are hints in its prompt, so every skipped mail is judged
    again with the new hints (except senders still muted). With rules, only mail the rules now keep.
    """
    interests = load_interests(conn)
    muted = repo.muted_senders(conn, threshold=MUTE_AFTER)
    back = [r["id"] for r in repo.filtered_raw_items(conn)
            if not mail_skip_decision(r, interests, muted, use_model=use_model)[0]]
    if back:
        repo.clear_filtered(conn, back)
        repo.audit(conn, "owner", "requeue_filtered", {"count": len(back)}, now=now)
    return len(back)


def quarantine_failed_attack(conn: sqlite3.Connection, row: sqlite3.Row, state: AgentState, *,
                             now: datetime) -> bool:
    """A flagged message must never vanish because extraction failed.

    If the keyword detector (or the graph's own attack signal) flags the message but the run
    dead-lettered, store one suspicious notice built from the message itself (no model output
    involved) and mark the mail handled, so it is neither lost nor retried into the next run.
    Returns True when a notice was stored.
    """
    title, body = row["title"], row["body_text"]
    flagged = (bool(state.triage and state.triage.suspicious) or detect_injection(title + "\n" + body)
               or repo.has_high_mail_warning(conn, row["id"]))
    if not flagged:
        return False
    first_line = next((ln.strip() for ln in body.splitlines() if ln.strip()), "")[:80] or title[:80]
    repo.insert_item(conn, row["id"], ItemRow(
        type="announcement", title=f"Suspicious message: {title[:80] or 'Untitled'}",
        evidence_quote=first_line, due_at=None, time_known=False, confidence=0.9, suspicious=True,
    ), now=now, commit=False)
    repo.mark_extracted(conn, row["id"], now=now, commit=False)
    repo.audit(conn, "collector", "quarantined_after_error",
               {"raw_item_id": row["id"], "stage": getattr(state.dead_letter_stage, "value", state.dead_letter_stage), "error": state.dead_letter_error_type},
               now=now)
    return True


def ingest(conn: sqlite3.Connection, llm: JsonLLM, settings: Settings, pages: list[FetchedPage],
           *, now: datetime, defer_ai: bool = False) -> dict:
    """Store pages, then read every waiting one. `defer_ai`: only store them (and run the checks that need no
    model); they wait until a run with the AI loaded. `waiting` counts what is left."""
    if repo.is_paused(conn):
        return {"paused": 1}

    stats = {"pages": len(pages), "new": 0, "extracted": 0, "items": 0, "dropped": 0, "errors": 0,
             "filtered": 0, "triaged_out": 0, "moved": 0}
    repo.drop_reread_reminders(conn)
    received_by_raw: dict[int, datetime] = {}
    source_ids: dict[str, int] = {}

    for page in pages:
        source_id = repo.upsert_source(conn, page.kind, page.source_name)
        source_ids[page.source_name] = source_id
        raw_id, is_new = repo.insert_raw_item(
            conn, source_id=source_id, external_id=page.external_id, title=page.title,
            body_text=page.body_text, url=page.url, fetched_at=now, label=settings.data_label,
            meta_json=json.dumps(page.meta, ensure_ascii=False, sort_keys=True) if page.meta else None,
            received_at=page.received,
        )
        received_by_raw[raw_id] = page.received
        stats["new"] += int(is_new)
        if is_new and page.kind in MAIL_KINDS:
            mail_warn.scan_page(conn, raw_id, page, now=now)  # codes only; nothing is fetched or opened
    for source_id in source_ids.values():
        repo.mark_source_run(conn, source_id, status="ok", when=now)
    if defer_ai:
        # AI is off: record `not_checked` for new mail so it will be judged once the AI is on again
        for rid in repo.unchecked_scam_raw_ids(conn, now=now, limit=50):
            if repo.get_scam_check(conn, rid) is None:
                repo.upsert_scam_check(conn, rid, status="not_checked", verdict="not_checked", now=now)
        stats["waiting"] = repo.count_pending_raw_items(conn)
        repo.audit(conn, "collector", "ingest_deferred", stats, now=now)
        return stats

    # Every new or previously unchecked mail is judged once by the local AI before the sorter may skip it.
    for rid in repo.unchecked_scam_raw_ids(conn, now=now):
        mail_warn.run_ai_scam_check(conn, llm, rid, now=now, own_address=settings.gmail_address)
    if cleared := mail_warn.look_at_open_warnings(conn, llm, now=now, own_address=settings.gmail_address):
        stats["warnings_cleared"] = cleared

    if settings.llm_triage:
        repo.requeue_offline_filtered(conn)
    interests = load_interests(conn)
    muted = repo.muted_senders(conn, threshold=MUTE_AFTER)
    profile = repo.get_profile(conn)
    owner_kind = user_kind.stored(conn) or "student"
    lessons = lessons_mod.active_examples(conn)  # the examples the owner approved, loaded once per ingest
    audit_port = SqliteAuditPort(conn=conn, now=now, model_id=settings.llm_model)
    dead_letter_port = SqliteDeadLetterPort(conn=conn, now=now)
    lms_lookup_port = SqliteLmsLookupPort(conn=conn, tz=settings.tz)
    allowlist_port = AllowlistAdapter()

    dead_lettered_ids: set[int] = set()
    while True:
        batch = [r for r in repo.pending_raw_items(conn, limit=50) if r["id"] not in dead_lettered_ids]
        if not batch:
            break
        for row in batch:
            received = received_by_raw.get(row["id"]) or datetime.fromisoformat(row["received_at"] or row["fetched_at"])
            sender = row["name"].split(":", 1)[-1] if ":" in row["name"] else row["name"]
            try:
                source_kind = SourceKind(row["kind"])
            except ValueError:
                source_kind = SourceKind.WEB

            raw_combined = f"{row['title']}\n{row['body_text']}"
            detected_courses = sorted({m.group(0).upper() for m in COURSE_CODE_RE.finditer(raw_combined)})

            doc = RawDocument(
                raw_item_id=row["id"],
                source_kind=source_kind,
                external_id=row["external_id"],
                content_hash=row["hash"],
                sent_at=received.astimezone(settings.tz).isoformat(),
                sender=sender[:256],
                spf_dkim_pass=source_kind in (SourceKind.CANVAS, SourceKind.BLACKBOARD, SourceKind.ICS),
                title=row["title"][:512],
                body_text=row["body_text"],
            )
            initial_state = AgentState(
                run_id=f"ingest-{row['id']}-{uuid4().hex[:8]}",
                enrolled_courses=detected_courses,
                owner_keep_words=list(interests.keep),
                owner_skip_words=list(interests.skip),
                doc=doc,
            )

            personalization_port = PipelinePersonalizationPort(
                conn=conn,
                llm=llm,
                settings=settings,
                row=row,
                interests=interests,
                muted=muted,
                profile=profile,
                now=now,
                lessons=lessons,
                owner_kind=owner_kind,
            )
            extractor_port = PipelineExtractorPort(
                llm=llm,
                settings=settings,
                row=row,
                received=received,
                now=now,
                lessons=lessons,
                owner_kind=owner_kind,
            )
            commit_port = PipelineCommitPort(
                conn=conn,
                settings=settings,
                now=now,
                personalization=personalization_port,
                extractor=extractor_port,
                stats=stats,
            )
            deps = AgentDependencies(
                personalization=personalization_port,
                extractor=extractor_port,
                lms_lookup=lms_lookup_port,
                allowlist=allowlist_port,
                commit_port=commit_port,
                audit=audit_port,
                dead_letter=dead_letter_port,
                is_paused=lambda: repo.is_paused(conn),
            )
            graph = build_campus_agent_graph(deps)
            try:
                final_state = graph.run(initial_state)
            except GraphPausedError:
                return {"paused": 1}

            mail_warn.apply_to_items(conn, row["id"])  # a HIGH warning holds every item made from this mail
            if final_state.stage == AgentStage.DEAD_LETTER:
                stats["errors"] += 1
                dead_lettered_ids.add(row["id"])
                if quarantine_failed_attack(conn, row, final_state, now=now):
                    stats["quarantined"] = stats.get("quarantined", 0) + 1

    mail_warn.ask_about_held(conn, now=now)  # held only for asking to "send an email": the owner decides
    dates = date_followup.follow_up(conn, now=now)  # tasks announced without a date, checked on every run
    if any(dates.values()):
        stats["dates"] = dates
    from secretary.pipeline import item_care  # lazy: it reads undo and the agent loop's helpers
    care = item_care.after_reading(conn, llm, now=now, tz=settings.tz)  # copies of turned-down things, repeats, "is it for me"
    if any(care.values()):
        stats["care"] = care
    stats["opportunity_cards"] = sync_opportunity_cards(conn, now=now)  # also backfills older items
    if settings.account_vaults:  # processed bodies go into their account vaults (docs/LOYAL_UPGRADES_SPEC.md B4)
        from secretary.store import account_vault
        try:
            stats["vaulted"] = account_vault.move_processed(conn, now=now, mail_address=settings.gmail_address).total
        except Exception as e:  # noqa: BLE001 - a vault problem must not lose the run; the bodies stay where they are
            repo.audit(conn, "collector", "account_vault_error", {"error": type(e).__name__}, now=now)
    repo.audit(conn, "collector", "ingest", stats, now=now)
    return stats


log = logging.getLogger("secretary.collect")


def site_registry() -> CollectorRegistry:
    """Collector per site kind. The names imported into this module are registered (not the registry's
    own references), so tests can replace collect_canvas / collect_blackboard / collect_moodle /
    collect_generic here. "generic" (eStudent and any other portal) is the read-only generic reader."""
    reg = default_registry()
    reg.register("canvas", collect_canvas)
    reg.register("blackboard", collect_blackboard)
    reg.register("moodle", collect_moodle)
    reg.register("generic", collect_generic)
    reg.register("outlook", collect_outlook_web)  # Outlook on the web: mail read in Agent Chrome, read requests only
    reg.register("whatsapp", collect_whatsapp_web)  # WhatsApp Web: chats read in Agent Chrome, read-only
    return reg


def _danger_words(settings: Settings) -> tuple[str, ...]:
    return danger_words_from(getattr(settings, "portal_danger_words", "") or "")


def _site_recipe(site: Site, report: SiteRunReport) -> dict | None:
    """The site's taught recipe, checked again (hosts, danger words). A bad one is not run: needs re-teaching."""
    try:
        return parse_recipe(site.recipe, allowed_hosts=site.allowed_hosts)
    except RecipeError:
        report.needs_reteach = True
        report.fallbacks.append("recipe_invalid")
        return None


def _call_collector(fn, browser, **kwargs) -> list[FetchedPage]:
    """Call a collector with the keyword arguments it accepts (older collectors take fewer)."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return fn(browser, **kwargs)
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(browser, **kwargs)
    return fn(browser, **{k: v for k, v in kwargs.items() if k in params})


def _collect_site(conn: sqlite3.Connection, browser, site: Site, settings: Settings, registry: CollectorRegistry,
                  *, now: datetime, report: SiteRunReport, llm: JsonLLM | None = None) -> tuple[list[FetchedPage], str]:
    """Read one site with the adapter for its kind. Returns (pages, status). SessionExpired propagates."""
    if site.kind not in registry.supported_kinds():
        log.info("Site %s: the %s reader is not built yet", site.id, site.kind)
        repo.audit(conn, "collector", "site_skipped", {"site_id": site.id, "kind": site.kind,
                                                        "reason": "reader_not_built_yet"}, now=now)
        return [], "not_built"
    fn = registry.get(site.kind)
    started = time.monotonic()
    pages = _call_collector(
        fn, browser, now=now, base_url=site.base_url, report=report, tz=settings.tz,
        deadline=started + site.time_limit_s, signin_hosts=site.signin_hosts, site_hosts=site.allowed_hosts,
        page_budget=site.page_budget, time_limit_s=site.time_limit_s, start_url=site.start_url, site_name=site.name,
        llm=llm, recipe=_site_recipe(site, report) if site.kind == "generic" else None,
        extra_danger=_danger_words(settings))
    if time.monotonic() - started > site.time_limit_s:
        report.time_limit_hit = True
    limited = report.time_limit_hit or report.budget_reached or report.endpoint_failures or report.needs_reteach
    return list(pages or []), ("partial" if limited else "ok")


def _learn_signin_host(conn: sqlite3.Connection, site: Site, exc: SessionExpired) -> None:
    """Record the host a site bounced through to sign in, so the next run spots it at once (spec section 7)."""
    host = normalize_host(host_of(getattr(exc, "url", None)))
    if not host or host in site.allowed_hosts or host in site.signin_hosts or site.id is None:
        return
    repo.update_site(conn, site.id, signin_hosts=[*site.signin_hosts, host][-10:])


def _after_ingest(conn: sqlite3.Connection, runs: list[tuple[Site, SiteRunReport, str, int]], *,
                  now: datetime) -> list[dict]:
    """Per site, after the pages went through the AgentGraph: store grades, close the deadlines of
    submitted assignments, record the run on the site and audit counts (no titles or text)."""
    out: list[dict] = []
    for site, report, status, n_pages in runs:
        closed: list[int] = []
        if site.id is not None:
            for g in report.grades:
                repo.upsert_grade(conn, site.id, g, now=now, commit=False)
            conn.commit()
            if report.closed_external_ids:
                closed = repo.close_submitted_items(conn, kind=site.kind, external_ids=report.closed_external_ids,
                                                    now=now, source_prefix=report.source_prefix or None)
                if closed:
                    repo.audit(conn, "collector", "submitted_closed",
                               {"site_id": site.id, "items": len(closed)}, now=now)
        summary = {"pages": n_pages, "closed_items": len(closed), **report.summary()}
        if site.id is not None:
            repo.mark_site_run(conn, site.id, status=status, stats=summary, when=now)
            if report.recipe_repair is not None:
                from secretary import recipe_admin  # recipe_admin imports the collectors

                if not recipe_admin.stage_repair(conn, site, report.recipe_repair, now=now):
                    summary["recipe_repair_proposed"] = False
        repo.audit(conn, "collector", "site_run", {"site_id": site.id, "kind": site.kind, "status": status,
                                                   **summary}, now=now)
        out.append({"site_id": site.id, "name": site.name, "kind": site.kind, "status": status, **summary})
    return out


def read_waiting(settings: Settings, llm: JsonLLM, *, now: datetime) -> dict:
    """Read the messages an earlier run stored without the AI. Fetches nothing."""
    conn = connect(settings.db_path)
    try:
        return ingest(conn, llm, settings, [], now=now)
    finally:
        conn.close()


def collect_all(settings: Settings, llm: JsonLLM, *, now: datetime, live: bool = False,
                defer_ai: bool = False) -> dict:
    """One collection run on its own connection. Collects from fixtures or live sources.

    Live: forwarded mail (Gmail), then every enabled site profile (docs/PORTAL_READER_SPEC.md section 8)
    through the agent Chrome, with the reader for the site's kind. The PolyU Canvas and Blackboard sites
    are seeded when no site exists, so an install with no setup reads what it read before.
    `defer_ai`: the model is not loaded, so new pages are stored and wait (portal links are chosen by keywords)."""
    conn = connect(settings.db_path)
    try:
        pages: list[FetchedPage] = []
        needs_login: list[str] = []
        site_names: dict[str, str] = {}
        chrome_closed = False
        runs: list[tuple[Site, SiteRunReport, str, int]] = []
        if settings.fixture_pages_dir:
            pages = load_fixture_pages(settings.fixture_pages_dir)
        elif live and getattr(settings, "offline_mode", False):
            # Offline switch: nothing that reaches the internet runs. Chrome's own traffic is not ours to count,
            # so the agent does not drive it either. Stored data, notes and local files still work.
            for source in ("gmail", "sites"):
                repo.audit(conn, "collector", "offline_skipped", {"source": source}, now=now)
        elif live:
            from secretary.pipeline import calendar_sync

            calendar_sync.sync(conn, settings, now=now)
            # 1. Forwarded Outlook via Gmail
            if settings.gmail_configured:
                from secretary import secret_store

                for n, (address, app_password) in enumerate(secret_store.mail_accounts(settings)):
                    try:
                        got = collect_gmail_messages(
                            address=address, app_password=app_password.replace(" ", ""),
                            query=settings.gmail_query, max_results=settings.gmail_max_messages, now=now,
                            finance_sink=lambda page: _default_finance_sink(page, conn),
                        )
                        for page in got:  # which account it came from, so an approved archive uses that one
                            if isinstance(page.meta, dict):
                                page.meta["account"] = n
                        pages.extend(got)
                    except Exception as e:  # type only: the message could echo account details
                        repo.audit(conn, "collector", "gmail_error", {"error": type(e).__name__, "account": n},
                                   now=now)
            else:
                repo.audit(conn, "collector", "gmail_skipped", {"reason": "not_configured"}, now=now)

            # 1b. Gmail via local Desktop OAuth (gmail.readonly)
            from secretary.collectors import gmail_oauth

            if gmail_oauth.is_connected(settings):
                try:
                    oauth_pages = gmail_oauth.collect_gmail_oauth_messages(
                        settings,
                        query=settings.gmail_query,
                        max_results=settings.gmail_max_messages,
                        now=now,
                        finance_sink=lambda page: _default_finance_sink(page, conn),
                    )
                    pages.extend(oauth_pages)
                except Exception as e:  # type only: never echo tokens or account details
                    repo.audit(conn, "collector", "gmail_oauth_error", {"error": type(e).__name__}, now=now)

            # 2. The student's sites via the agent Chrome (CDP), one adapter per site kind
            repo.ensure_default_sites(conn, now=now)
            sites = repo.list_sites(conn, enabled_only=True)
            registry = site_registry()
            try:
                with connection_limit(3600), connect_cdp(settings.chrome_cdp_url) as browser:  # all sites, each with its own limit
                    for site in sites:
                        report = SiteRunReport(site_name=site.name)
                        try:
                            site_pages, status = _collect_site(conn, browser, site, settings, registry,
                                                               now=now, report=report,
                                                               llm=None if defer_ai else llm)
                        except SessionExpired as e:
                            site_pages, status = [], "signed_out"
                            needs_login.append(site.login_key)
                            site_names[site.login_key] = site.name
                            _learn_signin_host(conn, site, e)
                            repo.audit(conn, "collector", "session_expired",
                                       {"source": site.login_key, "site_id": site.id}, now=now)
                        except Exception as e:
                            site_pages, status = [], "error"
                            repo.audit(conn, "collector", f"{site.kind}_error",
                                       {"error": type(e).__name__, "site_id": site.id}, now=now)
                        pages.extend(site_pages)
                        runs.append((site, report, status, len(site_pages)))
            except Exception as e:
                chrome_closed = isinstance(e, CDPConnectionError)
                repo.audit(conn, "collector", "cdp_error", {"error": type(e).__name__}, now=now)
                done = {s.id for s, *_ in runs}
                runs.extend((s, SiteRunReport(site_name=s.name), "chrome_closed" if chrome_closed else "error", 0)
                            for s in sites if s.id not in done)

        try:  # the hidden decoy message (privacy canary); never raises into the run
            from secretary.safety import outbound
            outbound.plant_decoy_message(conn, now=now)
        except Exception as e:  # noqa: BLE001
            repo.audit(conn, "collector", "decoy_error", {"error": type(e).__name__}, now=now)
        stats = ingest(conn, llm, settings, pages, now=now, defer_ai=defer_ai)
        if runs and not stats.get("paused"):
            stats["sites"] = _after_ingest(conn, runs, now=now)
        if settings.notes_dir is not None:  # read-only index of the owner's notes folder; never raises
            from secretary.collectors.notes_cortex import sync_notes
            sync_notes(settings, now=now)
        if live and not settings.fixture_pages_dir:
            stats["needs_login"] = needs_login  # the bot turns these into "please sign in" DMs
            stats["site_names"] = site_names
            stats["chrome_closed"] = chrome_closed
        try:  # network ledger: write this run's counts (no-op when the ledger is not installed)
            from secretary.safety import egress
            egress.flush(conn, now)
        except Exception:  # noqa: BLE001
            pass
        return stats
    finally:
        conn.close()
