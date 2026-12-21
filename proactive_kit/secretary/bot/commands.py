"""Command logic as plain functions; no Discord import, so it is testable without a bot.

Includes all original commands plus Phase 3/4 proactive commands:
- delta-aware `/digest` with grounded executive summary
- `cmd_not_relevant` (one-tap feedback loop -> sender_feedback + triage_example)
- `cmd_interested` (opportunity -> portfolio_entry)
- `cmd_approve_action` / `cmd_reject_action` / `cmd_snooze_action` (T2 human-in-the-loop)
- `moved_deadline_alerts` (immediate "Deadline moved" DM payloads)
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from secretary import prefs
from secretary.bot import messages
from secretary.config import Settings
from secretary.llm.client import JsonLLM
from secretary.pipeline.actions_t2 import execute_approved_action
from secretary.pipeline.briefing import (
    format_delta_digest,
    generate_executive_summary,
    partition_digest_items,
)
from secretary.store import proactive_repo, repo

URGENT_WITHIN = timedelta(hours=48)


def is_owner(user_id: int, settings: Settings) -> bool:
    """Nobody is the owner until discord_owner_id is configured (0 = unset)."""
    return settings.discord_owner_id != 0 and user_id == settings.discord_owner_id


def cmd_today(conn: sqlite3.Connection, settings: Settings, *, now: datetime) -> str:
    return messages.build_today(conn, now=now, tz=settings.tz)


def cmd_week(conn: sqlite3.Connection, settings: Settings, *, now: datetime) -> str:
    return messages.build_week(conn, now=now, tz=settings.tz)


DIGEST_GRACE = timedelta(minutes=30)


def digest_due(routine: prefs.Routine, *, now: datetime, tz: ZoneInfo, last_sent: str | None) -> bool:
    local = now.astimezone(tz)
    if local.weekday() not in routine.digest_days or last_sent == local.date().isoformat():
        return False
    scheduled = datetime.combine(local.date(), routine.digest_time, tzinfo=tz)
    return scheduled <= local < scheduled + DIGEST_GRACE


def scheduled_digest(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    now: datetime,
    llm: JsonLLM | None = None,
) -> str | None:
    """The delta digest text if due now (and record sent date + timestamp), else None."""
    routine = prefs.load_routine(conn, settings)
    if not digest_due(routine, now=now, tz=settings.tz, last_sent=repo.get_setting(conn, "last_digest")):
        return None
    text = cmd_digest(conn, settings, now=now, llm=llm)
    repo.set_setting(conn, "last_digest", now.astimezone(settings.tz).date().isoformat())
    repo.set_setting(conn, "last_digest_at", now.isoformat())
    return text


def cmd_digest(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    now: datetime,
    llm: JsonLLM | None = None,
) -> str:
    """Delta-first Dots/Duet-style morning brief with grounded 9B opening summary."""
    routine = prefs.load_routine(conn, settings)
    last_ts_raw = repo.get_setting(conn, "last_digest_at")
    last_digest_at = datetime.fromisoformat(last_ts_raw) if last_ts_raw else None
    rows = proactive_repo.active_items_for_digest(conn, now=now, window_days=routine.window_days)
    filtered_count = proactive_repo.count_filtered_since(
        conn, since=last_digest_at or (now - timedelta(days=1))
    )
    sections = partition_digest_items(rows, now=now, tz=settings.tz, last_digest_at=last_digest_at)
    summary = generate_executive_summary(
        llm, sections, filtered_count=filtered_count, now=now, tz=settings.tz
    )
    return format_delta_digest(
        sections, summary, tz=settings.tz, filtered_count=filtered_count, paused=repo.is_paused(conn)
    )


def cmd_done(conn: sqlite3.Connection, item_id: int, *, now: datetime) -> str:
    if not repo.mark_done(conn, item_id):
        return f"No active item #{item_id}."
    repo.audit(conn, "owner", "done", {"item_id": item_id}, now=now)
    return f"Marked #{item_id} as done."


def cmd_not_relevant(conn: sqlite3.Connection, item_id: int, *, now: datetime) -> str:
    """Dismiss an item and feed the signal back into sender memory + few-shot triage examples."""
    row = proactive_repo.get_item_with_raw(conn, item_id)
    if not row:
        return f"No item #{item_id} found."
    repo.mark_done(conn, item_id)
    sender = str(row["source_name"]).split(":", 1)[-1]
    dismissed, _kept, muted = proactive_repo.record_sender_feedback(conn, sender, kept=False, now=now)
    proactive_repo.add_triage_example(
        conn,
        sender=sender,
        title=str(row["raw_title"]),
        snippet=str(row["raw_body"])[:200],
        label="promo_or_fyi",
        reason="Owner marked not relevant",
        now=now,
    )
    repo.audit(conn, "owner", "not_relevant", {"item_id": item_id, "muted": muted}, now=now)
    if muted:
        return f"Dismissed #{item_id}. Future mail from `{sender}` will now be auto-muted ({dismissed} dismissals)."
    return f"Dismissed #{item_id} and saved as a negative triage example ({dismissed}/3 before auto-mute)."


def cmd_interested(conn: sqlite3.Connection, opp_id: int, *, now: datetime) -> str:
    entry_id = proactive_repo.mark_opportunity_interested(conn, opp_id)
    if entry_id is None:
        return f"No opportunity #{opp_id} found."
    repo.audit(conn, "owner", "opp_interested", {"opp_id": opp_id, "portfolio_id": entry_id}, now=now)
    return f"Marked opportunity #{opp_id} as interested and logged portfolio entry #{entry_id}."


def cmd_approve_action(conn: sqlite3.Connection, action_id: int, *, now: datetime) -> dict[str, Any]:
    if not proactive_repo.decide_action(conn, action_id, decision="approved", now=now):
        return {"ok": False, "message": f"Action #{action_id} is not pending."}
    result = execute_approved_action(conn, action_id, now=now, student_profile=repo.get_profile(conn))
    return {"ok": True, "message": f"Approved and executed T2 action #{action_id}.", **result}


def cmd_reject_action(conn: sqlite3.Connection, action_id: int, *, now: datetime) -> str:
    if not proactive_repo.decide_action(conn, action_id, decision="rejected", now=now):
        return f"Action #{action_id} is not pending."
    repo.audit(conn, "owner", "t2_rejected", {"action_id": action_id}, now=now)
    return f"Rejected action #{action_id}."


def cmd_snooze_action(conn: sqlite3.Connection, action_id: int, *, now: datetime) -> str:
    if not proactive_repo.decide_action(conn, action_id, decision="snoozed", now=now):
        return f"Action #{action_id} is not pending."
    repo.audit(conn, "owner", "t2_snoozed", {"action_id": action_id}, now=now)
    return f"Snoozed action #{action_id}."


def moved_deadline_alerts(conn: sqlite3.Connection, *, tz: ZoneInfo) -> list[tuple[str, list[int]]]:
    """Return immediate DM alerts for active deadlines whose due date changed."""
    rows = proactive_repo.unalerted_moved_deadlines(conn)
    if not rows:
        return []
    out: list[tuple[str, list[int]]] = []
    for r in rows:
        old_dt = datetime.fromisoformat(r["previous_due_at"]).astimezone(tz)
        new_dt = datetime.fromisoformat(r["due_at"]).astimezone(tz)
        fmt = "%a %d %b %H:%M" if r["time_known"] else "%a %d %b"
        course = f"[{r['course']}] " if r["course"] else ""
        text = (
            f"🔄 **Deadline moved** (`#{r['id']}`)\n"
            f"{course}{r['title']}\n"
            f"Was: {old_dt.strftime(fmt)} → Now: **{new_dt.strftime(fmt)}**"
        )
        out.append((text, [int(r["id"])]))
    return out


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
                                 data_label=settings.data_label)


def urgent_alert_text(conn: sqlite3.Connection, *, now: datetime,
                      tz: ZoneInfo) -> list[tuple[str, list[int]]]:
    rows = messages.visible(repo.urgent_unalerted(conn, now=now, within=URGENT_WITHIN),
                            prefs.load_interests(conn))
    return messages.build_urgent(rows, now=now, tz=tz) if rows else []


def cmd_opps(conn: sqlite3.Connection) -> str:
    opps = repo.list_opportunities(conn)
    return messages.build_opps(opps)


def cmd_opp(conn: sqlite3.Connection, opp_id: int) -> str:
    opp = repo.get_opportunity(conn, opp_id)
    if not opp:
        return f"No opportunity #{opp_id} found."
    return messages.build_opp_card(opp)


def cmd_plan(conn: sqlite3.Connection, settings: Settings, *, now: datetime, days: int = 14) -> str:
    from secretary.pipeline.plan import compute_workload_plan

    end = now + timedelta(days=days)
    rows = repo.items_due_between(conn, start=now, end=end)
    items = [
        {
            "id": r["id"],
            "title": r["title"],
            "course": r["course"],
            "due_at": datetime.fromisoformat(r["due_at"]).astimezone(settings.tz),
            "weight": r["weight"],
        }
        for r in rows
        if r["type"] == "deadline"
    ]
    plan_report = compute_workload_plan(items, start_dt=now, days=days)
    return messages.build_plan_report(plan_report, tz=settings.tz)


def cmd_profile(conn: sqlite3.Connection, update_str: str | None = None) -> str:
    if update_str:
        updates = {}
        for part in update_str.split(","):
            if "=" in part:
                k, v = part.split("=", 1)
                updates[k.strip()] = v.strip()
        if updates:
            repo.set_profile(conn, updates)
            return f"Updated profile fields: {', '.join(updates.keys())}."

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
    try:
        routine = prefs.update_routine(conn, settings, time_str=time, days=days, window=window,
                                       opps_days=opps_days)
    except ValueError as e:
        return f"Not changed: {e}."
    repo.audit(conn, "owner", "routine", {"time": f"{routine.digest_time:%H:%M}",
                                          "days": list(routine.digest_days), "window": routine.window_days,
                                          "opps_days": list(routine.opps_days)}, now=now)
    return "Saved.\n" + build_routine_text(routine)


def build_interests_text(interests: prefs.Interests) -> str:
    keep = ", ".join(interests.keep) or "(none)"
    skip = ", ".join(interests.skip) or "(none)"
    return "\n".join([
        "**Your interests**",
        f"• Always keep: {messages.esc(keep)}",
        f"• Always skip: {messages.esc(skip)}",
        "Keep wins if a mail matches both. Course items always show.",
        "Change with `/interests keep:hackathon, AI skip:sports remove:alumni`.",
    ])


def cmd_interests(conn: sqlite3.Connection, *, now: datetime, keep: str | None = None,
                  skip: str | None = None, remove: str | None = None) -> str:
    if not (keep or skip or remove):
        return build_interests_text(prefs.load_interests(conn))
    from secretary.pipeline.collect import requeue_after_prefs_change

    interests = prefs.update_interests(conn, keep=keep or "", skip=skip or "", remove=remove or "")
    repo.audit(conn, "owner", "interests", {"keep": len(interests.keep), "skip": len(interests.skip)}, now=now)
    back = requeue_after_prefs_change(conn, now=now)
    note = f"\n{back} skipped mail{'s' if back != 1 else ''} will be read at the next collect." if back else ""
    return "Saved.\n" + build_interests_text(interests) + note


def cmd_skipped(conn: sqlite3.Connection, settings: Settings, *, now: datetime, days: int = 3) -> str:
    rows = repo.filtered_raw_items(conn, since=now - timedelta(days=days), limit=20)
    return messages.build_skipped(rows, tz=settings.tz)
