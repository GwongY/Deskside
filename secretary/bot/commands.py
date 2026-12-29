"""Command logic as plain functions; no Discord import, so it is testable without a bot.

Each function takes an open connection (it never opens one) and returns reply text.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo

from secretary import prefs, undo
from secretary.bot import messages
from secretary.config import Settings
from secretary.llm.client import JsonLLM
from secretary.pipeline import briefing, deadlines, live_scout, mail_warn, open_opportunities, uncertainty, weekly_review
from secretary.pipeline.opportunities import (
    evaluate_eligibility,
    parse_eligibility_rules,
    rank_opportunities_with_eligibility,
    rescore_all,
)
from secretary.safety import outbound, outbound_preview
from secretary.safety.allowlist import is_allowed_url, normalize_url
from secretary.safety.outbound_preview import preview_text
from secretary.store import repo

URGENT_WITHIN = timedelta(hours=48)


PLAIN_WORDS_TIP = ("You can just DM me in plain words, e.g. 'what's due this week', "
                   "'snooze the lab report till Friday', '每日摘要改做平日'.")


def is_owner(user_id: int, settings: Settings) -> bool:
    """The DISCORD_OWNER_ID account, or an account the owner approved on this PC (bot/pairing.py).
    Nobody is the owner until one of the two exists."""
    if settings.discord_owner_id != 0 and user_id == settings.discord_owner_id:
        return True
    if getattr(settings, "db_path", None) is None:
        return False
    from secretary.bot.pairing import PairingStore
    return PairingStore.for_settings(settings).is_approved(user_id)


def owner_id(settings: Settings) -> int:
    """Where proactive DMs go: DISCORD_OWNER_ID, else the first account approved by pairing (0 = nobody)."""
    if settings.discord_owner_id != 0:
        return settings.discord_owner_id
    if getattr(settings, "db_path", None) is None:
        return 0
    from secretary.bot.pairing import PairingStore
    return PairingStore.for_settings(settings).first_approved_id()


def cmd_today(conn: sqlite3.Connection, settings: Settings, *, now: datetime) -> str:
    return messages.build_today(conn, now=now, tz=settings.tz)


def cmd_week(conn: sqlite3.Connection, settings: Settings, *, now: datetime) -> str:
    return messages.build_week(conn, now=now, tz=settings.tz)


DIGEST_GRACE = timedelta(minutes=30)  # bot started a little late: still send; much later: wait


def digest_due(routine: prefs.Routine, *, now: datetime, tz: ZoneInfo, last_sent: str | None) -> bool:
    """Whether the scheduled digest should go out at `now` (all judged in local time).

    Due on a chosen day, from the chosen time until DIGEST_GRACE later, once per day.
    """
    local = now.astimezone(tz)
    if local.weekday() not in routine.digest_days or last_sent == local.date().isoformat():
        return False
    scheduled = datetime.combine(local.date(), routine.digest_time, tzinfo=tz)
    return scheduled <= local < scheduled + DIGEST_GRACE


def scheduled_digest(conn: sqlite3.Connection, settings: Settings, *, now: datetime,
                     llm: JsonLLM | None = None) -> str | None:
    """The digest text if it is due now (and record it as sent for today), else None."""
    routine = prefs.load_routine(conn, settings)
    if not digest_due(routine, now=now, tz=settings.tz, last_sent=repo.get_setting(conn, "last_digest")):
        return None
    text = cmd_digest(conn, settings, now=now, llm=llm)
    repo.set_setting(conn, "last_digest", now.astimezone(settings.tz).date().isoformat())
    return text


def cmd_digest(conn: sqlite3.Connection, settings: Settings, *, now: datetime,
               llm: JsonLLM | None = None) -> str:
    summary = None
    if llm is not None and settings.llm_digest_summary and not repo.is_paused(conn):
        summary = briefing.write_summary(llm, briefing.collect_facts(conn, now=now, tz=settings.tz))
    from secretary.pipeline import study_flow

    return messages.build_digest(conn, now=now, tz=settings.tz, paused=repo.is_paused(conn),
                                 routine=prefs.load_routine(conn, settings), summary=summary,
                                 study_lines=study_flow.today_lines(conn, settings, now=now),
                                 replan_notice=study_flow.replan_notice(conn))


def cmd_weekly(conn: sqlite3.Connection, settings: Settings, *, now: datetime,
               llm: JsonLLM | None = None, for_discord: bool = False) -> str:
    """On-demand Sunday-style weekly review. The app view always shows grades; Discord checks `weekly_grades`."""
    use_llm = llm if (llm is not None and not repo.is_paused(conn)) else None
    show_grades = weekly_review.weekly_grades_enabled(conn, settings) if for_discord else True
    return weekly_review.build_weekly_review(conn, now=now, tz=settings.tz, llm=use_llm, show_grades=show_grades)


def scheduled_weekly(conn: sqlite3.Connection, settings: Settings, *, now: datetime,
                     llm: JsonLLM | None = None) -> str | None:
    """The weekly review text if it is due now (Sundays 20:00-20:30 local, once per ISO week)."""
    return weekly_review.scheduled_weekly(conn, settings, now=now, llm=llm)


def cmd_scout(
    conn: sqlite3.Connection,
    settings: Settings,
    opp_id: int,
    *,
    now: datetime,
    llm: JsonLLM | None = None,
    fetcher: Callable[[str], str] = live_scout.fetch_page,
) -> tuple[str, int | None]:
    """Scout an opportunity URL on demand. Returns (reply text, pending action id or None)."""
    opp = repo.get_opportunity(conn, opp_id)
    if not opp:
        return f"No opportunity #{opp_id} found.", None
    if not opp.official_url:
        return f"Opportunity #{opp_id} has no link to check.", None
    try:
        live_scout.check_url(opp.official_url)
    except live_scout.BlockedURL:
        return f"Cannot open that link for #{opp_id} (blocked address).", None

    if is_allowed_url(opp.official_url):
        if llm is None:
            return "Could not read that page (NoModelConfigured).", None
        try:
            updated = live_scout.run_scout(
                conn, llm, opp_id, now=now, tz=settings.tz, fetcher=fetcher, settings=settings
            )
        except live_scout.OutboundBlocked:
            return outbound.HELD_BACK_SCOUT, None
        except live_scout.PageUnreadable as e:
            return f"Could not read that link: {e}", None
        except Exception as e:  # noqa: BLE001
            return f"Could not read that page ({type(e).__name__}).", None
        return messages.build_opp_card(updated), None

    action_id = repo.create_action(
        conn,
        kind="scout_url",
        payload={"opp_id": opp_id, "url": opp.official_url},
        proposed_at=now,
    )
    msg = (
        f"This link came from an email and has not been checked. "
        f"Opening it tells the sender you read the mail.\n"
        f"Opportunity #{opp_id}: {messages.esc(opp.name)}\n\n"
        + preview_text(outbound_preview.preview(
            "scout_url", {"bound_url": normalize_url(opp.official_url)}, settings))
    )
    return msg, action_id


def cmd_handle_action(
    conn: sqlite3.Connection,
    settings: Settings,
    act: str,
    action_id: int,
    *,
    now: datetime,
    llm: JsonLLM | None = None,
    fetcher: Callable[[str], str] = live_scout.fetch_page,
) -> str:
    """Handle Approve ('ok') / Reject ('no') on a pending T2 action. Second tap does nothing."""
    action = repo.get_action(conn, action_id)
    if not action:
        return f"No action #{action_id}."
    if action["decision"] != "pending":
        return f"Action #{action_id} was already {action['decision']}."
    if act == "no":
        repo.decide_action(conn, action_id, "rejected", decided_at=now, result="rejected by owner")
        return f"Rejected action #{action_id}."
    if act != "ok":
        return f"Unknown action decision '{act}'."
    if action["kind"] != "scout_url":
        return f"Unsupported action kind '{action['kind']}'."

    if llm is None:  # checked before approving, so the action stays pending for a later tap
        return "Could not read that page (NoModelConfigured)."
    if not repo.decide_action(conn, action_id, "approved", decided_at=now, result="approved by owner"):
        return f"Action #{action_id} was already decided."  # a racing second tap
    try:
        opp_id = int(action["payload"]["opp_id"])
        updated = live_scout.run_scout(
            conn, llm, opp_id, now=now, tz=settings.tz, fetcher=fetcher, settings=settings
        )
    except live_scout.OutboundBlocked:
        return outbound.HELD_BACK_SCOUT
    except live_scout.PageUnreadable as e:
        return f"Could not read that link: {e}"
    except Exception as e:  # noqa: BLE001
        return f"Could not read that page ({type(e).__name__})."
    return messages.build_opp_card(updated)


def _sender_of(row: sqlite3.Row) -> str | None:
    """The mail sender an item came from, or None for course pages (never muted)."""
    return row["source_name"].split(":", 1)[-1] if row and row["kind"] == "outlook" else None


def cmd_done(conn: sqlite3.Connection, item_id: int, *, now: datetime) -> str:
    row = repo.item_with_source(conn, item_id)
    tr = undo.begin(conn, "item_done", {"item_id": item_id})
    if not repo.mark_done(conn, item_id):
        return f"No active item #{item_id}."
    if sender := _sender_of(row):
        repo.record_sender_feedback(conn, sender, kept=True, now=now)  # useful mail: never auto-mute it
    repo.audit(conn, "owner", "done", {"item_id": item_id}, now=now)
    undo.finish(tr, conn, now=now)
    return f"Marked #{item_id} as done."


def cmd_not_relevant(conn: sqlite3.Connection, item_id: int, *, now: datetime) -> str:
    """Hide an item; after MUTE_AFTER of these from one sender (and nothing kept), skip that sender."""
    from secretary.pipeline.collect import MUTE_AFTER

    row = repo.item_with_source(conn, item_id)
    tr = undo.begin(conn, "item_done", {"item_id": item_id})
    if not repo.dismiss_item(conn, item_id):
        return f"No active item #{item_id}."
    repo.audit(conn, "owner", "not_relevant", {"item_id": item_id}, now=now)
    undo.finish(tr, conn, now=now)
    sender = _sender_of(row)
    if not sender:
        return f"Hidden #{item_id}."
    mute_tr = undo.begin(conn, "sender_mute", {"sender": sender})
    fb = repo.record_sender_feedback(conn, sender, kept=False, now=now)
    if fb["kept_count"] == 0 and fb["dismissed_count"] == MUTE_AFTER:
        undo.finish(mute_tr, conn, now=now)  # this tap is the one that muted the sender
    if fb["kept_count"] == 0 and fb["dismissed_count"] >= MUTE_AFTER:
        return (f"Hidden #{item_id}. Mail from {messages.esc(sender)} will now be skipped "
                f"(see /skipped; `/interests keep:` a word to let some through).")
    if fb["kept_count"] == 0:
        return f"Hidden #{item_id} ({fb['dismissed_count']} of {MUTE_AFTER} before this sender is muted)."
    return f"Hidden #{item_id}."


def cmd_add_to_calendar(conn: sqlite3.Connection, item_id: int, *, now: datetime
                        ) -> tuple[str, str | None, bytes | None]:
    """T2, approved by the owner's own tap: record the action, return (reply, filename, .ics bytes).
    Nothing is written to any calendar by the agent; the owner opens the file themselves."""
    from secretary.pipeline.actions import item_ics

    row = repo.item_with_source(conn, item_id)
    if not row or row["status"] != "active" or not row["due_at"] or row["type"] not in ("deadline", "event"):
        return f"#{item_id} has no date to add.", None, None
    if row["suspicious"]:
        return f"#{item_id} is flagged suspicious; not exported.", None, None
    ics = item_ics(item_id=item_id, title=row["title"], course=row["course"],
                   due_at=datetime.fromisoformat(row["due_at"]), time_known=bool(row["time_known"]),
                   evidence_quote=row["evidence_quote"], now=now)
    action_id = repo.create_action(conn, kind="export_ics", payload={"item_id": item_id}, proposed_at=now)
    repo.decide_action(conn, action_id, "approved", decided_at=now, result="ics sent to owner")
    if sender := _sender_of(row):
        repo.record_sender_feedback(conn, sender, kept=True, now=now)
    note = "" if row["time_known"] else " No time was given, so it is an all-day event."
    return f"Open the file to add #{item_id} to your calendar.{note}", f"item-{item_id}.ics", ics


SNOOZE_DEFAULT_HOURS = 24
SNOOZE_MAX_HOURS = 24 * 14


def cmd_snooze(conn: sqlite3.Connection, item_id: int, *, now: datetime, tz: ZoneInfo,
               hours: int = SNOOZE_DEFAULT_HOURS) -> str:
    """No urgent alert for this item until later; it stays in /today, /week and the digest."""
    hours = max(1, min(int(hours), SNOOZE_MAX_HOURS))
    row = repo.item_with_source(conn, item_id)
    until = now + timedelta(hours=hours)
    tr = undo.begin(conn, "item_snooze", {"item_id": item_id})
    if not row or not repo.snooze_item(conn, item_id, until=until):
        return f"No open item #{item_id}."
    repo.audit(conn, "owner", "snooze", {"item_id": item_id, "hours": hours}, now=now)
    undo.finish(tr, conn, now=now)
    note = ""
    if row["due_at"] and datetime.fromisoformat(row["due_at"]) <= until:
        note = " It is due before then, so there will be no more reminder; it still shows in /today."
    return f"💤 #{item_id} snoozed until {until.astimezone(tz):%a %d %b %H:%M}.{note}"


def cmd_draft(conn: sqlite3.Connection, item_id: int, *, now: datetime, tz: ZoneInfo) -> str:
    """T2, approved by the owner's own command: a text-only question email to copy into Outlook.
    The agent never sends mail; nothing here leaves this PC except the Discord reply to the owner."""
    row = repo.item_with_source(conn, item_id)
    if not row or row["status"] != "active":
        return f"No open item #{item_id}."
    if row["suspicious"]:
        return f"#{item_id} is flagged suspicious; no draft made. Do not reply to that message."
    name = repo.get_profile(conn).get("name", "").strip() or "[your name]"
    to = _sender_of(row) or "your course instructor"
    course = f"[{row['course']}] " if row["course"] else ""
    due = ""
    if row["due_at"]:
        local = datetime.fromisoformat(row["due_at"]).astimezone(tz)
        due = f" (listed as due {local:%a %d %b %H:%M})" if row["time_known"] else f" (listed as due {local:%a %d %b})"
    draft = (f"To: {to}\nSubject: {course}Question about {row['title']}\n\n"
             f"Dear Sir/Madam,\n\nI have a question about {row['title']}{due}.\n"
             f"The notice says: \"{row['evidence_quote'][:200]}\"\n\n"
             f"[Write your question here]\n\nThank you.\n\nBest regards,\n{name}")
    draft = draft.replace("```", "'''")
    action_id = repo.create_action(conn, kind="draft_email", payload={"item_id": item_id}, proposed_at=now)
    repo.decide_action(conn, action_id, "approved", decided_at=now, result="draft shown to owner, not sent")
    return (f"✉️ Draft for #{item_id}. **Not sent.** Check it, add your question and send it yourself "
            f"from Outlook.\n```text\n{draft}\n```")


DISCORD_DETAIL_TEXT = {
    "minimal": ("Discord is now on minimal: messages carry counts only and never a title, sender or quote. "
                "Open the desktop app to see the details."),
    "full": "Discord is back on full detail: messages show titles and dates, like before.",
}


def cmd_discord_detail(conn: sqlite3.Connection, level: str, *, now: datetime) -> str:
    """Set how much Discord may say (owner's own words in chat, or the dashboard Settings switch)."""
    if level not in messages.DETAIL_LEVELS:
        raise ValueError("level must be full or minimal")
    before = repo.get_setting(conn, messages.DETAIL_SETTING)
    repo.set_setting(conn, messages.DETAIL_SETTING, level)
    repo.audit(conn, "owner", "discord_detail", {"level": level, "was": before}, now=now)
    return DISCORD_DETAIL_TEXT[level]


def cmd_pause(conn: sqlite3.Connection, *, now: datetime) -> str:
    repo.set_paused(conn, True)
    repo.audit(conn, "owner", "pause", {}, now=now)
    return "⏸ Paused: collectors and alerts are stopped. Send /resume to restart."


def cmd_resume(conn: sqlite3.Connection, *, now: datetime) -> str:
    repo.set_paused(conn, False)
    repo.audit(conn, "owner", "resume", {}, now=now)
    return "▶️ Resumed: collectors and alerts are running."


def cmd_status(conn: sqlite3.Connection, settings: Settings) -> str:
    return messages.build_status(conn, tz=settings.tz, model=settings.llm_model,
                                 data_label=settings.data_label) + "\n" + PLAIN_WORDS_TIP


def urgent_alert_text(conn: sqlite3.Connection, *, now: datetime,
                      tz: ZoneInfo) -> list[tuple[str, list[int]]]:
    """Messages (text, item ids) for deadlines due within 48 h not yet alerted.

    Every urgent item appears in exactly one message, each within the Discord limit.
    Does NOT mark them alerted: the caller marks each message's ids only after its send succeeds.
    """
    rows = messages.visible(repo.urgent_unalerted(conn, now=now, within=URGENT_WITHIN),
                            prefs.load_interests(conn))
    if prefs.load_proactive_prefs(conn).kind_enabled("life"):  # these have their own reminders
        from secretary.pipeline.life import LIFE_KINDS

        rows = [r for r in rows if r["life_kind"] not in LIFE_KINDS]
    return messages.build_urgent(rows, now=now, tz=tz) if rows else []


def moved_alert_text(conn: sqlite3.Connection, *, tz: ZoneInfo) -> list[tuple[str, list[int]]]:
    """(text, [item id]) per moved deadline not yet announced. The caller marks each one only
    after its message was sent. Items on topics the owner skips stay quiet."""
    rows = messages.visible(repo.unalerted_moves(conn), prefs.load_interests(conn))
    return [(messages.build_moved(r, tz=tz), [r["id"]]) for r in rows]


MAIL_WARNING_LOOKBACK = timedelta(days=3)


def mail_warning_alert_texts(conn: sqlite3.Connection, *, now: datetime, tz: ZoneInfo) -> list[tuple[str, list[int]]]:
    """(DM text, [raw_item id]) for messages with a HIGH warning that no DM covered yet: at most
    MAIL_WARNING_DMS_PER_DAY a day. The rest wait for the next day and are mentioned on the last DM.
    The caller marks each one only after its message was sent."""
    day_start = now.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    left = max(0, repo.MAIL_WARNING_DMS_PER_DAY - repo.mail_warning_dms_since(conn, since=day_start))
    pending = repo.unalerted_high_mail_warnings(conn, since=now - MAIL_WARNING_LOOKBACK)
    send, overflow = pending[:left], max(0, len(pending) - left)
    out: list[tuple[str, list[int]]] = []
    for i, rid in enumerate(send):
        mail = repo.raw_item_mail(conn, rid)
        warnings = mail_warn.warnings_for_raw(conn, rid)
        if mail is None or not warnings:
            continue
        out.append((messages.build_mail_warning(
            mail["title"], mail_warn.sender_of(mail["name"]), warnings, mail_warn.link_hosts(mail["meta_json"]),
            more=overflow if i == len(send) - 1 else 0), [rid]))
    return out


def held_question_texts(conn: sqlite3.Connection) -> list[tuple[str, list[int]]]:
    """(DM text, [raw_item id]) for held messages the owner has not been asked about yet, at most 3 a run."""
    return [(messages.build_held_question(q), [q["raw_item_id"]])
            for q in mail_warn.open_questions(conn, limit=3, unasked_only=True)]


def cmd_answer_held(conn: sqlite3.Connection, raw_item_id: int, *, fine: bool, now: datetime) -> str:
    """The owner's answer about one held message."""
    if not any(r["code"] == mail_warn.ASK_CODE for r in repo.mail_warning_rows(conn, raw_item_id)):
        return "That message is not waiting for an answer any more."
    if fine:
        mail_warn.dismiss(conn, raw_item_id, now=now)
        return "OK, I show it now. If it has no date yet, I look for one on your course sites."
    mail_warn.keep_hidden(conn, raw_item_id, now=now)
    return "OK, it stays hidden and I do nothing with it."


LOGIN_ALERT_EVERY = timedelta(hours=12)
_SITE_NAMES = {"canvas": "Canvas", "blackboard": "Blackboard"}


def login_alert_texts(conn: sqlite3.Connection, stats: dict, *, now: datetime) -> list[str]:
    """'Please sign in' DMs for sites that sent the agent Chrome to a login page, or for a closed
    agent Chrome; each at most once per LOGIN_ALERT_EVERY. The agent never signs in itself."""
    names = stats.get("site_names") or {}
    def _signin(s: str) -> str:
        site = messages.esc(names.get(s) or _SITE_NAMES.get(s, s))
        return (f"🔑 **{site} needs you to sign in again.** Reply `open sign in for {site}` and I bring its sign-in "
                "page up in Agent Chrome on your PC. Sign in there yourself (I never type passwords), then reply "
                "`done` and I check it. The next collect picks it up.")
    wanted = [(f"login:{s}", _signin(s)) for s in stats.get("needs_login", [])]
    if stats.get("chrome_closed"):
        wanted.append(("login:chrome", "🌐 **The agent Chrome window is not open**, so your sites (Canvas, "
                       "Blackboard and any others you added) were skipped. Press **Start Agent Chrome** in the "
                       "dashboard (Settings → Agent Chrome), or reply `open sign in for <site>` and I start it."))
    out = []
    for key, text in wanted:
        last = repo.get_setting(conn, key)
        if last and now - datetime.fromisoformat(last) < LOGIN_ALERT_EVERY:
            continue
        repo.set_setting(conn, key, now.isoformat())
        out.append(text)
    # A taught recipe that no longer replays: one DM per site until it is taught again (spec section 6).
    for site in stats.get("sites") or []:
        if not site.get("needs_reteach") or site.get("site_id") is None:
            continue
        key = f"reteach:{site['site_id']}"
        if repo.get_setting(conn, key):
            continue
        repo.set_setting(conn, key, now.isoformat())
        out.append(f"🧭 **{messages.esc(site.get('name') or 'A site')} needs re-teaching.** The steps you showed me "
                   "no longer match the site, so I read it from its start page instead. Teach it again from "
                   "Sites on the dashboard, or say \"teach " + messages.esc(site.get('name') or '') + "\".")
    # A taught recipe that worked only after code found moved links: one DM until the owner decides.
    for site in stats.get("sites") or []:
        if not site.get("recipe_repair_proposed") or site.get("site_id") is None:
            continue
        key = f"repairdm:{site['site_id']}"
        if repo.get_setting(conn, key):
            continue
        repo.set_setting(conn, key, now.isoformat())
        out.append(f"🧭 **{messages.esc(site.get('name') or 'A site')} changed its layout.** I found the moved "
                   "links and read it as usual, but I haven't changed your taught steps. Check the fix in Sites "
                   "on the dashboard and approve it, or keep the old steps.")
    return out


OPPS_SHOWN = 15


def cmd_opps(conn: sqlite3.Connection, *, now: datetime | None = None) -> str:
    """Open opportunities, eligible & best fit first; ineligible sorted to bottom; skipped hidden."""
    opps = [s.opp for s in open_opportunities.open_list(conn, now=now or datetime.now().astimezone())]
    hidden = [o for o in opps if (o.fit_score or 0) <= 0.1]
    visible_opps = [o for o in opps if o not in hidden]
    profile = repo.get_profile(conn)
    ranked = rank_opportunities_with_eligibility(visible_opps, profile)[:OPPS_SHOWN]
    shown = [o for o, _ in ranked]
    badges = {
        o.id: v.badge
        for o, v in ranked
        if o.id is not None and o.eligibility
    }
    text = messages.build_opps(shown, badges=badges or None)
    if hidden:
        text += f"\n({len(hidden)} on topics you skip are hidden.)"
    return text


def cmd_interested(conn: sqlite3.Connection, opp_id: int, *, now: datetime) -> str:
    """Mark an opportunity as interested and log it in the portfolio (once)."""
    if not repo.get_opportunity(conn, opp_id):
        return f"No opportunity #{opp_id} found."
    repo.update_opportunity_status(conn, opp_id, "interested")
    entry = repo.portfolio_entry_for(conn, opp_id)
    if entry is None:
        entry = repo.add_portfolio_entry(conn, opportunity_id=opp_id, role="participant", outcome="interested")
    repo.audit(conn, "owner", "opp_interested", {"opp_id": opp_id, "portfolio_id": entry}, now=now)
    return f"Marked #{opp_id} as interested. It is in your portfolio (entry #{entry}); see /portfolio."


def cmd_opp(conn: sqlite3.Connection, opp_id: int) -> str:
    opp = repo.get_opportunity(conn, opp_id)
    if not opp:
        return f"No opportunity #{opp_id} found."
    badge = None
    if opp.eligibility:
        badge = evaluate_eligibility(parse_eligibility_rules(opp.eligibility), repo.get_profile(conn)).badge
    return messages.build_opp_card(opp, eligibility_badge=badge)


def cmd_plan(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    now: datetime,
    days: int = 7,
    timetable_ics: bytes | None = None,
) -> str:
    """Propose a study plan (T0: stored on this PC, nothing exported). An attached timetable is
    saved first. Export it with /planexport, which is the owner's approval (T2)."""
    from secretary.pipeline import study_flow
    from secretary.pipeline.plan import compute_workload_plan

    notes: list[str] = []
    if timetable_ics is not None:
        try:
            notes.append(study_flow.save_timetable_upload(conn, settings, timetable_ics, now=now))
        except ValueError as exc:
            notes.append(f"Timetable not saved: {exc}.")
    plan_id = study_flow.propose(conn, settings, now=now, days=days)
    view = study_flow.plan_view(conn, settings, plan_id)
    lines = [f"**Study plan #{plan_id}**", *notes, messages.esc(study_flow.plan_text(view))]
    items = [{"title": i["title"], "course": i["course"],
              "due_at": datetime.fromisoformat(i["due_at"]).astimezone(settings.tz)} for i in view["items"]]
    clashes = compute_workload_plan(items, start_dt=now, days=days)["clashes"] if items else []
    lines += [messages.esc(c) for c in clashes]
    if any(b["status"] == "planned" for b in view["blocks"]):
        lines.append(f"Add it to your calendar with `/planexport plan:{plan_id}`.")
    return "\n".join(lines)


def cmd_plan_export(conn: sqlite3.Connection, settings: Settings, plan_id: int, *,
                    now: datetime) -> tuple[str, str | None, bytes | None]:
    """T2: the owner's own /planexport command approves the plan he was shown. Refused if anything
    it was built from changed since."""
    from secretary.pipeline import study_flow

    plan = repo.get_study_plan(conn, plan_id)
    if plan is None:
        return f"No study plan #{plan_id}. Make one with /plan.", None, None
    try:
        filename, ics = study_flow.approve(conn, settings, plan_id=plan_id, signed_hash=plan["inputs_hash"],
                                           now=now, approval_token_id=f"discord-planexport-{plan_id}")
    except study_flow.StudyPlanError as exc:
        return str(exc), None, None
    return ("Open the file to add the study blocks to your calendar. Importing a newer plan later "
            "updates the same events."), filename, ics


def cmd_study_block(conn: sqlite3.Connection, block_id: int, *, now: datetime, skip: bool = False) -> str:
    row = repo.get_study_block(conn, block_id)
    if row is None:
        return f"No study block #{block_id}."
    status = "skipped" if skip else "done"
    tr = undo.begin(conn, "study_block_status", {"block_id": block_id})
    if not repo.set_study_block_status(conn, block_id, status, now=now):
        return f"Study block #{block_id} is already {row['status']}."
    undo.finish(tr, conn, now=now)
    label = messages.esc((f"[{row['course']}] " if row["course"] else "") + row["title"])
    if skip:
        return f"Skipped block #{block_id} ({label}). Run /plan to fit the time back in."
    return f"Block #{block_id} ({label}) is done."


def cmd_effort(conn: sqlite3.Connection, item_id: int, hours: float | None, *, now: datetime) -> str:
    if hours is not None and not 0.5 <= hours <= 60:
        return "Hours must be 0.5 to 60."
    tr = undo.begin(conn, "effort", {"item_id": item_id})
    if not repo.set_item_effort(conn, item_id, None if hours is None else round(hours * 2) / 2):
        return f"No active item #{item_id}."
    repo.audit(conn, "owner", "effort", {"item_id": item_id}, now=now)
    undo.finish(tr, conn, now=now)
    repo.mark_study_plan_stale(conn, now=now, item_id=item_id)
    if hours is None:
        return f"#{item_id} is back to the estimated study time. Run /plan to re-plan."
    return f"#{item_id} needs about {round(hours * 2) / 2:g} h of study. Run /plan to re-plan."


def cmd_studyprefs(conn: sqlite3.Connection, *, now: datetime, window: str | None = None,
                   days: str | None = None, max_hours: float | None = None,
                   prefer: str | None = None) -> str:
    """View or change the study settings. window looks like 09:00-22:00."""
    start = end = None
    if window:
        parts = window.replace("–", "-").split("-")
        if len(parts) != 2:
            return "Window looks like 09:00-22:00."
        start, end = parts[0].strip(), parts[1].strip()
    if not any([window, days, max_hours, prefer]):
        return prefs.describe_study_prefs(prefs.load_study_prefs(conn))
    try:
        new = prefs.update_study_prefs(conn, window_start=start, window_end=end, days=days,
                                       max_hours_per_day=max_hours, prefer=prefer)
    except ValueError as exc:
        return f"Not changed: {exc}."
    repo.mark_study_plan_stale(conn, now=now)
    return f"Saved. {prefs.describe_study_prefs(new)}"


def cmd_search(conn: sqlite3.Connection, query: str, *, tz: ZoneInfo) -> str:
    rows = repo.search_items_fts(conn, query, limit=15)
    return messages.build_search_results(query, rows, tz=tz)


def cmd_audit(conn: sqlite3.Connection, item_id: int, *, tz: ZoneInfo) -> str:
    row = repo.item_with_source(conn, item_id)
    if not row:
        return f"No item #{item_id} found."
    chain_ok, chain_count = repo.verify_audit_chain(conn)
    revisions = repo.list_item_revisions(conn, item_id)
    chain_rows = repo.recent_audit_chain(conn, limit=10)
    card = messages.build_audit_card(
        row,
        tz=tz,
        chain_ok=chain_ok,
        chain_count=chain_count,
        revisions=revisions,
        chain_rows=chain_rows,
        provenance=repo.item_provenance(conn, item_id),  # plain-words source first, chain detail last
        conflicts=deadlines.find_conflicts(conn, item_id, tz=tz),
    )
    unsure = uncertainty.assess(conn, item_id, tz=tz)
    if unsure.level == "check":  # B3: say so first, then show the source
        card = messages.fit_message(f"I'm not sure about this one: {' '.join(unsure.reasons)} "
                                    f"Please check the source:\n{card}")
    return card


def cmd_resolve_conflict(conn: sqlite3.Connection, item_id: int, keep_item_id: int, *, now: datetime,
                         tz: ZoneInfo) -> str:
    """Owner's choice between disagreeing sources (T1). Keeps one date, hides the others as done."""
    group = [item_id, keep_item_id, *(c.other_item_id for c in deadlines.find_conflicts(conn, item_id, tz=tz))]
    tr = undo.begin(conn, "conflict_resolve", {"item_ids": sorted(set(group))})
    try:
        kept, dropped = deadlines.resolve_conflict(conn, item_id, keep_item_id, now=now, tz=tz)
    except deadlines.ConflictResolutionError as exc:
        return f"Not changed: {exc}"
    undo.finish(tr, conn, now=now)
    prov = repo.item_provenance(conn, kept)
    when = messages._plain_when(prov["due_at"], prov["time_known"], tz) if prov else "that date"
    src = f" ({messages.esc(prov['source_label'])})" if prov else ""
    gone = ", ".join(f"#{i}" for i in dropped)
    return (f"Kept #{kept}: {when}{src}. Marked {gone} as done because you chose the other date. "
            "Nothing was deleted; the audit log has both.")


def cmd_export(
    conn: sqlite3.Connection, settings: Settings, *, now: datetime, days: int = 14
) -> tuple[str, str | None, bytes | None]:
    """T2 owner-commanded calendar pack: deadlines in the next `days` days, plus the future blocks
    of the approved study plan. Stable UIDs, so importing it again updates instead of duplicating."""
    from secretary.pipeline.actions import item_ics
    from secretary.pipeline.study_plan import IcsEntry, study_plan_ics

    end = now + timedelta(days=days)
    rows = repo.items_due_between(conn, start=now, end=end)
    deadlines = [r for r in rows if r["type"] == "deadline" and not r["suspicious"]]
    if not deadlines:
        return f"Nothing due in the next {days} days to export.", None, None

    events: list[str] = []
    for r in deadlines:
        single = item_ics(
            item_id=int(r["id"]), title=r["title"], course=r["course"],
            due_at=datetime.fromisoformat(r["due_at"]), time_known=bool(r["time_known"]),
            evidence_quote=r["evidence_quote"], now=now,
        ).decode("utf-8")
        if "BEGIN:VEVENT" in single and "END:VEVENT" in single:
            ev = single.split("BEGIN:VEVENT", 1)[1].split("END:VEVENT", 1)[0]
            events.append("BEGIN:VEVENT" + ev + "END:VEVENT")
    blocks = 0
    plan = repo.approved_study_plan(conn)
    if plan is not None:
        entries = []
        for b in repo.study_blocks(conn, int(plan["id"])):
            start = datetime.fromisoformat(b["start_at"])
            if b["status"] in ("planned", "stale") and start >= now:  # stale = still in the calendar
                course = f"[{b['course']}] " if b["course"] else ""
                entries.append(IcsEntry(uid=b["uid"], sequence=int(b["ics_sequence"]), start=start,
                                        end=datetime.fromisoformat(b["end_at"]),
                                        summary=f"Study: {course}{b['title']}"))
        if entries:
            blocks = len(entries)
            text = study_plan_ics(entries, now=now).decode("utf-8")
            body = text.split("METHOD:PUBLISH\r\n", 1)[1].rsplit("END:VCALENDAR", 1)[0].rstrip("\r\n")
            events.append(body)

    pack = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Campus Secretary Agent//EN\r\nCALSCALE:GREGORIAN\r\n"
        + "\r\n".join(events)
        + "\r\nEND:VCALENDAR\r\n"
    ).encode("utf-8")
    action_id = repo.create_action(
        conn, kind="export_ics", payload={"days": days, "count": len(deadlines), "study_blocks": blocks},
        proposed_at=now,
    )
    repo.decide_action(conn, action_id, "approved", decided_at=now, result=f"{days}-day pack exported")
    text = f"Exported {len(deadlines)} deadline(s) for the next {days} days"
    text += (f", plus {blocks} study block(s) from your approved plan." if blocks
             else ". No approved study plan yet: make one with /plan.")
    return text, f"campus-next-{days}d.ics", pack


def cmd_fix_date(
    conn: sqlite3.Connection,
    item_id: int,
    *,
    date_str: str,
    time_str: str = "",
    now: datetime,
    tz: ZoneInfo,
) -> str:
    d_clean = (date_str or "").strip()
    t_clean = (time_str or "").strip()
    try:
        if t_clean:
            due_dt = datetime.fromisoformat(f"{d_clean}T{t_clean}").replace(tzinfo=tz)
            time_known = True
        else:
            due_dt = datetime.fromisoformat(d_clean).replace(tzinfo=tz)
            time_known = False
    except ValueError:
        return "Invalid date/time format. Use YYYY-MM-DD and optional HH:MM."
    tr = undo.begin(conn, "fix_date", {"item_id": item_id})
    if not repo.update_item_due(conn, item_id, due_at=due_dt, time_known=time_known, now=now):
        return f"No active item #{item_id}."
    repo.audit(conn, "owner", "fix_date", {"item_id": item_id, "time_known": time_known}, now=now)
    undo.finish(tr, conn, now=now)
    when = due_dt.strftime("%a %d %b %H:%M" if time_known else "%a %d %b (all-day)")
    return f"✏️ Updated #{item_id} due date to {when}."


def cmd_mark_optional(conn: sqlite3.Connection, item_id: int, *, now: datetime) -> str:
    row = repo.item_with_source(conn, item_id)
    if not repo.mark_item_optional(conn, item_id):
        return f"No active item #{item_id}."
    if sender := _sender_of(row):
        repo.record_sender_feedback(conn, sender, kept=False, now=now)
    repo.audit(conn, "owner", "mark_optional", {"item_id": item_id}, now=now)
    return f"🏷️ Marked #{item_id} as optional event."


def cmd_profile(conn: sqlite3.Connection, update_str: str | None = None, *, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    if update_str:
        updates = {}
        for part in update_str.split(","):
            if "=" in part:
                k, v = part.split("=", 1)
                updates[k.strip()] = v.strip()
        if updates:
            trs = [undo.begin(conn, "profile_edit", {"field": k}) for k in updates]
            repo.set_profile(conn, updates)
            for k in updates:
                repo.audit(conn, "owner", "profile", {"field": k}, now=now)
                undo.finish(trs.pop(0), conn, now=now)
            rescore_all(conn)
            return f"Updated profile fields: {', '.join(updates.keys())}. Opportunity fit scores updated."

    prof = repo.get_profile(conn)
    if not prof:
        return "Profile is currently empty. Use `/profile key=value, key2=value2` to configure."
    lines = ["**Student Profile**"]
    for k, v in prof.items():
        lines.append(f"• {k}: {v}")
    return "\n".join(lines)


def cmd_portfolio(conn: sqlite3.Connection) -> str:
    entries = repo.list_portfolio_entries(conn)
    return messages.build_portfolio_view(entries)


def build_routine_text(routine: prefs.Routine) -> str:
    return "\n".join([
        "**Your routine**",
        f"• Daily digest: {routine.digest_time:%H:%M}, {prefs.format_days(routine.digest_days)}",
        f"• Looks ahead: {routine.window_days} days",
        f"• Opportunities in the digest: {prefs.format_days(routine.opps_days)}",
        "Change with `/routine time:07:30 days:mon-fri window:14 opps_days:mon,thu`.",
    ])


def cmd_routine(conn: sqlite3.Connection, settings: Settings, *, now: datetime, time: str | None = None,
                days: str | None = None, window: int | None = None, opps_days: str | None = None) -> str:
    if all(v is None for v in (time, days, window, opps_days)):
        return build_routine_text(prefs.load_routine(conn, settings))
    tr = undo.begin(conn, "prefs_change", {})
    try:
        routine = prefs.update_routine(conn, settings, time_str=time, days=days, window=window,
                                       opps_days=opps_days)
    except ValueError as e:
        return f"Not changed: {e}."
    repo.audit(conn, "owner", "routine", {"time": f"{routine.digest_time:%H:%M}",
                                          "days": list(routine.digest_days), "window": routine.window_days,
                                          "opps_days": list(routine.opps_days)}, now=now)
    undo.finish(tr, conn, now=now)
    return "Saved.\n" + build_routine_text(routine)


def build_interests_text(interests: prefs.Interests) -> str:
    keep = ", ".join(interests.keep) or "(none)"
    skip = ", ".join(interests.skip) or "(none)"
    return "\n".join([
        "**Your interests**",
        f"• Keep: {messages.esc(keep)}",
        f"• Skip: {messages.esc(skip)}",
        "The local model weighs these when it sorts new mail; items on skip topics are hidden from "
        "your lists. Course mail and course items always show.",
        "Change with `/interests keep:hackathon, AI skip:sports remove:alumni`.",
    ])


def cmd_interests(conn: sqlite3.Connection, *, now: datetime, keep: str | None = None,
                  skip: str | None = None, remove: str | None = None, use_model: bool = False) -> str:
    """use_model: the local model judges mail (settings.llm_triage), so skipped mail is re-judged."""
    if not (keep or skip or remove):
        return build_interests_text(prefs.load_interests(conn))
    from secretary.pipeline.collect import requeue_after_prefs_change

    tr = undo.begin(conn, "prefs_change", {})
    interests = prefs.update_interests(conn, keep=keep or "", skip=skip or "", remove=remove or "")
    repo.audit(conn, "owner", "interests", {"keep": len(interests.keep), "skip": len(interests.skip)}, now=now)
    undo.finish(tr, conn, now=now)
    back = requeue_after_prefs_change(conn, now=now, use_model=use_model)
    rescore_all(conn)
    verb = "checked again" if use_model else "read"
    note = f"\n{back} skipped mail{'s' if back != 1 else ''} will be {verb} at the next collect." if back else ""
    return "Saved.\n" + build_interests_text(interests) + note


def cmd_skipped(conn: sqlite3.Connection, settings: Settings, *, now: datetime, days: int = 3) -> str:
    rows = repo.filtered_raw_items(conn, since=now - timedelta(days=days), limit=20)
    return messages.build_skipped(rows, tz=settings.tz)


_SITE_STATUS = {"ok": "read fine", "partial": "read, some parts failed", "signed_out": "needs you to sign in",
                "chrome_closed": "Chrome was not open", "error": "error", "not_built": "reader not built yet"}


def build_sites_text(sites: list, *, tz: ZoneInfo) -> str:
    if not sites:
        return "No sites yet. Add one on the dashboard (Settings, Sites)."
    lines = ["**Your sites** (read only: the bot never signs in, types or submits)"]
    for s in sites:
        when = (datetime.fromisoformat(s.last_run).astimezone(tz).strftime("%d %b %H:%M")
                if s.last_run else "not run yet")
        status = _SITE_STATUS.get(s.last_status or "", s.last_status or "")
        state = "on" if s.enabled else "off"
        lines.append(f"• {messages.esc(s.name)} ({s.kind}, {messages.esc(s.host)}): {state}; last run {when}"
                     + (f", {status}" if status else ""))
    lines.append("Turn one off or on: /sites action:off name:<name>")
    return "\n".join(lines)


def cmd_sites(conn: sqlite3.Connection, settings: Settings, *, now: datetime, action: str | None = None,
              name: str | None = None) -> str:
    """List the sites the reader opens, or turn one on/off by name. Adding a site is on the dashboard.
    Turning a site off or on is local config (tier T1, no approval card)."""
    repo.ensure_default_sites(conn, now=now)
    if not action:
        return build_sites_text(repo.list_sites(conn), tz=settings.tz)
    action = action.strip().lower()
    if action not in ("on", "off"):
        return "Not changed: use action on or off."
    site = repo.get_site_by_name(conn, name or "")
    if site is None:
        names = ", ".join(messages.esc(s.name) for s in repo.list_sites(conn)) or "(none)"
        return f"Not changed: no site called {messages.esc((name or '').strip()[:40]) or '(empty)'}. Sites: {names}."
    enabled = action == "on"
    if repo.set_site_enabled(conn, site.id, enabled):
        repo.audit(conn, "owner", "site_enabled", {"site_id": site.id, "enabled": enabled}, now=now)
        return f"{messages.esc(site.name)} is {action}." + ("" if enabled else " It is skipped from the next collect.")
    return f"{messages.esc(site.name)} was already {action}."
