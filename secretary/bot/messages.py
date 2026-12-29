"""Every Discord message, built as markdown text by pure functions (easy to test)."""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from secretary.domain import Opportunity
from secretary.pipeline import date_followup, deadlines, uncertainty
from secretary.prefs import Interests, Routine, interest_verdict, load_interests
from secretary.safety import phishing
from secretary.store import repo

MESSAGE_LIMIT = 1900  # Discord's hard limit is 2000 characters
URGENT = timedelta(hours=48)
DIGEST_DAYS = 14  # coursework needs more warning than a week
MORE = "… (more)"
_MD_SPECIAL = re.compile(r"([\\*_~`|>#\[\]])")


_NEWLINES = re.compile(r"[\r\n]+")


def esc(text: str) -> str:
    """Neutralise Discord markdown and @mentions in untrusted text (titles, names)."""
    text = _NEWLINES.sub(" ", text)  # a newline would start a fake line (heading, list, quote)
    return _MD_SPECIAL.sub(lambda m: "\\" + m.group(1), text).replace("@", "@\u200b")


def _local(iso: str, tz: ZoneInfo) -> datetime:
    return datetime.fromisoformat(iso).astimezone(tz)


def _when(row: sqlite3.Row, tz: ZoneInfo, *, with_day: bool) -> str:
    dt = _local(row["due_at"], tz)
    clock = dt.strftime("%H:%M") if row["time_known"] else "no time given"
    return f"{dt.strftime('%a %d %b')} {clock}" if with_day else clock


def _line(row: sqlite3.Row, tz: ZoneInfo, now: datetime, *, with_day: bool) -> str:
    if row["type"] == "deadline":
        icon = "⚠️" if datetime.fromisoformat(row["due_at"]) - now < URGENT else "📝"
    else:
        icon = "📅"
    course = f" ({esc(row['course'])})" if row["course"] else ""
    moved = ""
    if "previous_due_at" in row.keys() and row["previous_due_at"]:
        moved = f" · 🔄 moved (was {_local(row['previous_due_at'], tz):%a %d %b})"
    snoozed = ""
    if "snoozed_until" in row.keys() and row["snoozed_until"] and datetime.fromisoformat(row["snoozed_until"]) > now:
        snoozed = " · 💤"
    return f"{icon} **{esc(row['title'])}**{course} — {_when(row, tz, with_day=with_day)}{moved}{snoozed} · #{row['id']}"


def build_moved(row: sqlite3.Row, *, tz: ZoneInfo) -> str:
    """One "deadline moved" alert, old and new time side by side."""
    def when(iso: str) -> str:
        dt = _local(iso, tz)
        return dt.strftime("%a %d %b %H:%M") if row["time_known"] else dt.strftime("%a %d %b")
    course = f" ({esc(row['course'])})" if row["course"] else ""
    return (f"🔄 **Deadline moved** · #{row['id']}\n**{esc(row['title'])}**{course}\n"
            f"Was {when(row['previous_due_at'])} → now **{when(row['due_at'])}**")


def fit_message(text: str, limit: int = MESSAGE_LIMIT) -> str:
    """Cut on whole lines so no markdown is broken mid-line; end with a marker line."""
    if len(text) <= limit:
        return text
    kept, size = [], 0
    for line in text.split("\n"):
        if size + len(line) + 1 > limit - len(MORE) - 2:
            break
        kept.append(line)
        size += len(line) + 1
    return "\n".join([*kept, MORE])


def visible(rows: list[sqlite3.Row], interests: Interests) -> list[sqlite3.Row]:
    """Hide items on topics the owner skips. Course items (with a course code) always show."""
    def shown(r: sqlite3.Row) -> bool:
        if r["course"]:
            return True
        verdict = interest_verdict(f"{r['title']}\n{r['evidence_quote']}", interests)
        return not verdict or verdict[0] == "keep"
    return [r for r in rows if shown(r)]


_COURSE_PREFIX_RE = re.compile(r"^\[[A-Za-z0-9_-]{2,12}\]\s*")


def _norm_obligation_title(title: str) -> str:
    cleaned = _COURSE_PREFIX_RE.sub("", str(title or "").strip())
    return " ".join(re.findall(r"[a-z0-9\u4e00-\u9fff]+", cleaned.casefold()))


def dedupe_reminder_clones(
    conn: sqlite3.Connection,
    rows: list[sqlite3.Row],
    *,
    tz: ZoneInfo | Any,
    check_all_saved: bool = False,
) -> list[sqlite3.Row]:
    """Hide owner:reminders rows that duplicate a non-reminder obligation (render-time join)."""
    if not rows or (not check_all_saved and len(rows) < 2):
        return rows
    ids = [int(r["id"]) for r in rows if r["id"] is not None]
    if not ids:
        return rows
    marks = ",".join("?" for _ in ids)
    source_rows = conn.execute(
        f"SELECT i.id, s.kind, s.name FROM item i "
        f"JOIN raw_item r ON r.id = i.raw_item_id "
        f"JOIN source s ON s.id = r.source_id "
        f"WHERE i.id IN ({marks})",
        ids,
    ).fetchall()
    reminder_ids = {
        int(sr["id"]) for sr in source_rows
        if sr["kind"] == "owner" and sr["name"] == "owner:reminders"
    }
    if not reminder_ids:
        return rows
    originals: list[tuple[str, str, bool]] = []
    for r in rows:
        if int(r["id"]) in reminder_ids or not r["due_at"]:
            continue
        originals.append((_norm_obligation_title(r["title"]), str(r["due_at"]), bool(r["time_known"])))
    if check_all_saved:
        db_originals = conn.execute(
            "SELECT i.title, i.due_at, i.time_known FROM item i "
            "JOIN raw_item r ON r.id = i.raw_item_id "
            "JOIN source s ON s.id = r.source_id "
            "WHERE i.status NOT IN ('dismissed', 'superseded') AND i.due_at IS NOT NULL "
            "AND NOT (s.kind = 'owner' AND s.name = 'owner:reminders')"
        ).fetchall()
        for r in db_originals:
            originals.append((_norm_obligation_title(r["title"]), str(r["due_at"]), bool(r["time_known"])))
    if not originals:
        return rows
    eff_tz = tz if tz is not None else ZoneInfo("Asia/Hong_Kong")
    kept: list[sqlite3.Row] = []
    for r in rows:
        if int(r["id"]) in reminder_ids and r["due_at"]:
            norm = _norm_obligation_title(r["title"])
            if norm and any(
                norm == orig_norm and deadlines.due_times_agree(str(r["due_at"]), bool(r["time_known"]), orig_due, orig_known, tz=eff_tz)
                for orig_norm, orig_due, orig_known in originals
            ):
                continue
        kept.append(r)
    return kept


def _one_each(conn: sqlite3.Connection, rows: list[sqlite3.Row], tz: Any) -> list[sqlite3.Row]:
    """The same notice from several messages is one line."""
    from secretary.pipeline import item_care

    return item_care.one_each(conn, rows, tz=tz)[0]


CHECK_FOOTER = "Lines marked (check) are guesses: say 'why' to see the source."


def build_week(conn: sqlite3.Connection, *, now: datetime, tz: ZoneInfo, days: int = 7) -> str:
    rows = dedupe_reminder_clones(
        conn,
        visible(repo.items_due_between(conn, now, now + timedelta(days=days)), load_interests(conn)),
        tz=tz,
    )
    rows = _one_each(conn, rows, tz)
    header = f"**Next {days} days**"
    if not rows:
        return f"{header}\nNothing due. 🎉"
    lines, current_day, marked = [header], None, False
    for row in rows:
        day = _local(row["due_at"], tz).strftime("%a %d %b")
        if day != current_day:
            lines.append(f"**{day}**")
            current_day = day
        unsure = uncertainty.assess(conn, int(row["id"]), tz=tz).level == "check"
        lines.append(_line(row, tz, now, with_day=False) + (" (check)" if unsure else ""))
        marked = marked or unsure
    if marked:
        lines.append(CHECK_FOOTER)
    return fit_message("\n".join(lines))


def build_today(conn: sqlite3.Connection, *, now: datetime, tz: ZoneInfo) -> str:
    local = now.astimezone(tz)
    midnight = datetime(local.year, local.month, local.day, tzinfo=tz) + timedelta(days=1)
    rows = dedupe_reminder_clones(
        conn,
        visible(repo.items_due_between(conn, now, midnight), load_interests(conn)),
        tz=tz,
    )
    rows = _one_each(conn, rows, tz)
    if not rows:
        return "**Today**\nNothing else due today."
    return fit_message("\n".join(["**Today**", *(_line(r, tz, now, with_day=False) for r in rows)]))


OPPS_LOOKBACK = timedelta(days=7)
OPPS_MAX = 8


def build_opportunity_section(conn: sqlite3.Connection, *, now: datetime) -> str | None:
    """Opportunities found in the last week: ones matching a keep term first (⭐), skipped topics hidden."""
    interests = load_interests(conn)
    rows = visible(repo.recent_items(conn, "opportunity", since=now - OPPS_LOOKBACK), interests)
    if not rows:
        return None
    starred = [r for r in rows if interest_verdict(f"{r['title']}\n{r['evidence_quote']}", interests)]
    rest = [r for r in rows if r not in starred]
    lines = ["**🎯 Opportunities this week**"]
    for r in [*starred, *rest][:OPPS_MAX]:
        star = "⭐ " if r in starred else ""
        lines.append(f"• {star}{esc(r['title'])} · #{r['id']}")
    if len(rows) > OPPS_MAX:
        lines.append(f"…and {len(rows) - OPPS_MAX} more. Use /interests to tune what shows here.")
    return "\n".join(lines)


CONFLICT_DIGEST_MAX = 4


def build_conflict_digest(conn: sqlite3.Connection, *, now: datetime, tz: ZoneInfo, days: int) -> str | None:
    """One line per real disagreement among the deadlines due soon (each pair once), else None.
    Built from SQLite facts by code; sender names and titles are escaped."""
    rows = visible(repo.items_due_between(conn, now, now + timedelta(days=days)), load_interests(conn))
    seen: set[frozenset[int]] = set()
    lines: list[str] = []
    for r in rows:
        if r["type"] != "deadline" or r["suspicious"]:
            continue
        for c in deadlines.find_conflicts(conn, int(r["id"]), tz=tz):
            pair = frozenset((c.item_id, c.other_item_id))
            if pair in seen:
                continue
            seen.add(pair)
            a, b = ((c.this_source_short, c.this_due_at, c.this_time_known),
                    (c.other_source_short, c.other_due_at, c.other_time_known))
            if c.other_authority > c.this_authority:
                a, b = b, a  # the higher-ranked source is named first
            name = f"{r['course']} {r['title']}" if r["course"] and r["course"] not in r["title"] else r["title"]
            lines.append(f"⚠ {esc(name)}: {esc(a[0])} says {_short_date(a[1], a[2], tz)}, "
                         f"{esc(b[0])} says {_short_date(b[1], b[2], tz)} — say 'why' to see both.")
    if not lines:
        return None
    if len(lines) > CONFLICT_DIGEST_MAX:
        extra = len(lines) - CONFLICT_DIGEST_MAX
        lines = [*lines[:CONFLICT_DIGEST_MAX], f"…and {extra} more. Say 'why' about any item."]
    return "\n".join(lines)


def _short_date(iso: str, time_known: bool, tz: ZoneInfo) -> str:
    d = _local(iso, tz)
    return f"{d.day} {d:%b}" + (f" {d:%H:%M}" if time_known else "")


def build_digest(conn: sqlite3.Connection, *, now: datetime, tz: ZoneInfo, paused: bool,
                 routine: Routine | None = None, summary: str | None = None,
                 study_lines: list[str] | None = None, replan_notice: str | None = None) -> str:
    window = routine.window_days if routine else DIGEST_DAYS
    parts = [f"**Daily digest** — {now.astimezone(tz):%a %d %b %Y}"]
    if summary:  # written by the local model, checked against the facts in pipeline/briefing.py
        parts.append(f"🧠 {esc(summary)}")
    if paused:
        parts.append("⏸ Paused: collectors and actions are stopped. Send /resume to restart.")
    parts.append(build_week(conn, now=now, tz=tz, days=window))
    if conflict_text := build_conflict_digest(conn, now=now, tz=tz, days=window):
        parts.append(conflict_text)
    if waiting := date_followup.waiting_items(conn, now=now, days=date_followup.SHOW_DAYS):
        parts.append("\n".join(["**🔎 No date yet** (I check your course sites for it on every collection)",
                                 *(f"• {esc(r['title'])} · #{r['id']}" for r in waiting[:5]),
                                 *([f"• and {len(waiting) - 5} more"] if len(waiting) > 5 else [])]))
    if study_lines:  # from the approved study plan in SQLite (facts only, no model)
        parts.append("\n".join(["**📚 Today's study**", *(f"• {esc(ln)}" for ln in study_lines),
                                 "Tick one off with `/studydone block:<#>`."]))
    if replan_notice:
        parts.append(f"🔁 {esc(replan_notice)}")
    flagged = repo.suspicious_items(conn, since=now - timedelta(days=1))
    if flagged:
        parts.append("\n".join([
            "**⚠️ Suspicious messages — no action taken**",
            *(f"• {esc(r['title'])} · #{r['id']}" for r in flagged),
        ]))
    if routine and now.astimezone(tz).weekday() in routine.opps_days:
        if section := build_opportunity_section(conn, now=now):
            parts.append(section)
    skipped = len(repo.filtered_raw_items(conn, since=now - timedelta(days=1)))
    if skipped:
        parts.append(f"🗑 Skipped {skipped} promo mail{'s' if skipped != 1 else ''} since yesterday. "
                     "Check with /skipped.")
    return fit_message("\n\n".join(parts))


def build_skipped(rows: list[sqlite3.Row], *, tz: ZoneInfo) -> str:
    if not rows:
        return "**Skipped mail**\nNothing skipped in the last 3 days."
    lines = ["**Skipped mail** (never sent to the model). Wrong? `/interests keep:<word>`"]
    for r in rows:
        when = _local(r["fetched_at"], tz).strftime("%d %b")
        lines.append(f"• {esc(r['title'])} — {when}, {esc(_reason_text(r['filtered_reason']))}")
    return fit_message("\n".join(lines))


def reason_text(reason: str) -> str:
    """Plain-English reason a mail was skipped (shared with the dashboard review)."""
    if reason.startswith("offline:"):
        return f"{reason_text(reason[8:])} (not read by the AI yet)"
    if reason.startswith("skip:"):
        return f"you skip “{reason[5:]}”"
    return {"sender_muted": "you marked this sender not relevant 3 times",
            "skip_sender": "you told me to skip mail from this sender",
            "triage:promo": "the local model judged it mass mail with nothing to do",
            "promo_keyword_in_title": "promo words in the subject",
            "marketing_unsub_and_promo_keywords": "marketing mail",
            "commercial_sender": "commercial sender",
            "promo_density": "mostly promo wording"}.get(reason, reason)


_reason_text = reason_text  # old name, kept for imports


URGENT_HEADER = "⏰ **Due within 48 hours**"


_ADDR_OR_HOST = re.compile(r"(?<![\w.@-])((?:[\w.+-]+@)?(?:[a-z0-9-]+\.)+[a-z]{2,24})(?![\w-])", re.I)


def _plain_defanged(text: str, hosts: list[str] | tuple[str, ...] = ()) -> str:
    """Untrusted text for Discord: every host name and email address goes in a code span, where Discord makes no
    link and shows no markdown, so it reads as written (no [.] brackets, no backslashes); the rest is escaped."""
    text = re.sub(r"\bhttp(s?)://", r"hxxp\1://", _NEWLINES.sub(" ", str(text or "")), flags=re.I)
    out, last = [], 0
    for m in _ADDR_OR_HOST.finditer(text):
        out.append(esc(text[last:m.start()]))
        out.append("`" + m.group(1).replace("`", "") + "`")
        last = m.end()
    out.append(esc(text[last:]))
    return "".join(out)


def build_mail_warning(title: str, sender: str, warnings: list[phishing.MailWarning], link_hosts: list[str], *,
                       more: int = 0) -> str:
    """One DM for a message with a HIGH warning. Link host names appear as plain text only, never as a link.
    Nothing was opened; the text says so and says what the owner can do (nothing is clicked or deleted for him)."""
    hosts = list(link_hosts) + [h for w in warnings for h in w.hosts]
    lines = ["🚨 **A message looks like phishing. I held it back.**",
             f"Subject: {_plain_defanged(title, hosts)[:140]}",
             f"From: {_plain_defanged(sender, hosts)[:100]}"]
    for w in [w for w in warnings if w.severity == phishing.HIGH][:4] or warnings[:2]:
        r = phishing.render(w, "en")
        lines.append(f"• {_plain_defanged(r['reason'], hosts)}")
    if link_hosts:
        lines.append("Link hosts (not opened): " + ", ".join(_plain_defanged(h) for h in link_hosts))
    lines.append("I did not open any link or attachment, and I did not reply, report or delete anything. "
                 "If it is a real message, press This is fine in the dashboard (Vault, Message warnings).")
    if more:
        lines.append(f"{more} more warned message{'s' if more != 1 else ''} are waiting in the dashboard.")
    return "\n".join(lines)


def build_held_question(q: dict) -> str:
    """The question about one held message. Its words are escaped, and no address in them becomes a link."""
    lines = ["✉️ **Is this message fine?** It asks you to send an email to someone.",
             f"Message: {_plain_defanged(q['title'])[:140]}", f"From: {_plain_defanged(q['source'])[:100]}"]
    if q["quote"]:
        lines.append(f"It says: “{_plain_defanged(q['quote'])}”")
    lines.append("Teachers often write this for enquiries, but attacks on AI assistants use the same words, so I am "
                 "holding it back. I have not sent any email. Do you know this sender, and shall I show it?")
    return "\n".join(lines)


def build_urgent(rows: list[sqlite3.Row], *, now: datetime, tz: ZoneInfo,
                 limit: int = MESSAGE_LIMIT) -> list[tuple[str, list[int]]]:
    """Split urgent rows into messages of at most `limit` characters; nothing is ever cut.

    Returns (text, item ids in that text) per message, in order, so a caller can mark each
    group alerted only after its own message was sent.
    """
    chunks: list[tuple[str, list[int]]] = []
    lines, ids = [URGENT_HEADER], []
    for row in rows:
        line = _line(row, tz, now, with_day=True)
        if len(line) > limit - len(URGENT_HEADER) - 1:  # pathological title: shorten, keep the item
            line = line[: limit - len(URGENT_HEADER) - 2] + "…"
        if ids and len("\n".join([*lines, line])) > limit:
            chunks.append(("\n".join(lines), ids))
            lines, ids = [URGENT_HEADER], []
        lines.append(line)
        ids.append(row["id"])
    if ids:
        chunks.append(("\n".join(lines), ids))
    return chunks


def build_status(conn: sqlite3.Connection, *, tz: ZoneInfo, model: str, data_label: str) -> str:
    lines = [
        "**Status**",
        "State: ⏸ paused" if repo.is_paused(conn) else "State: ▶️ running",
        f"Model: {esc(model)} (local)",
        f"Data: {data_label}",
    ]
    sources = repo.list_sources(conn)
    if not sources:
        lines.append("No sources have run yet.")
    for s in sources:
        last = _local(s["last_run"], tz).strftime("%d %b %H:%M") if s["last_run"] else "never"
        lines.append(f"• {esc(s['name'])} ({esc(s['kind'])}): {esc(s['status'])}, last run {last}")
    return fit_message("\n".join(lines))


def build_opps(opps: list[Opportunity], *, badges: dict[int, str] | None = None) -> str:
    """List tracked opportunities."""
    if not opps:
        return "No opportunities yet. They appear here as mail about competitions, scholarships and internships arrives."
    lines = [f"**Discovered Opportunities ({len(opps)})**"]
    for opp in opps:
        fit = f"[fit {int(opp.fit_score * 100)}%] " if opp.fit_score is not None else ""
        badge = f" {badges[opp.id]}" if (badges and opp.id in badges) else ""
        dl = opp.deadline.strftime("%d %b %Y") if opp.deadline else "TBD"
        lines.append(f"• #{opp.id} {fit}**{esc(opp.name)}**{badge} ({'' if opp.status == 'new' else opp.status + ', '}deadline: {dl})")
    lines.append("\nUse `/opp <id>` for the card, `/interested <id>` to track one.")
    return fit_message("\n".join(lines))


def build_opp_card(opp: Opportunity, *, eligibility_badge: str | None = None) -> str:
    """Build full detailed card for a single opportunity."""
    lines = [
        f"🏆 **{esc(opp.name)}**",
        f"Organiser: {esc(opp.organiser or 'Unknown')}",
    ]
    if eligibility_badge:
        lines.append(f"Eligibility: **{esc(eligibility_badge)}**")
    if opp.official_url:
        # From the mail, not checked: <...> stops Discord previewing it. Never call it official.
        lines.append(f"Link in the mail (not checked, open with care): <{opp.official_url.replace('>', '')}>")

    if opp.deadline:
        clock = opp.deadline.strftime("%H:%M") if opp.deadline_time_known else "time not published"
        lines.append(f"📅 Deadline: **{opp.deadline.strftime('%d %b %Y')}** ({clock})")

    if opp.fit_score is not None:
        lines.append(f"🎯 Fit Score: **{int(opp.fit_score * 100)}%** — {esc(opp.fit_reason or '')}")

    if opp.deliverables:
        lines.append("\n**Deliverables:**")
        for d in opp.deliverables:
            lines.append(f"• {esc(d)}")

    if opp.conflicts:
        lines.append("\n**⚠️ Conflicts & Discrepancies:**")
        for c in opp.conflicts:
            lines.append(f"• {esc(c)}")

    if opp.missing_items:
        lines.append("\n**❓ Missing Information:**")
        for m in opp.missing_items:
            lines.append(f"• {esc(m)}")

    lines.append(f"\nStatus: **{opp.status}** · Opportunity #{opp.id}")
    return fit_message("\n".join(lines))


def build_plan_report(report: dict, *, tz: ZoneInfo) -> str:
    """Build workload view with crunch clusters, clashes, and suggested prep blocks."""
    lines = [
        f"**Workload Plan ({report['items_count']} deadlines in window)**",
        f"Overall Load: **{report['load_level'].upper()}**",
    ]

    if report.get("crunch_clusters"):
        lines.append("\n**🔥 72h Crunch Clusters:**")
        for cl in report["crunch_clusters"]:
            w0 = cl["window_start"].strftime("%d %b")
            w1 = cl["window_end"].strftime("%d %b")
            lines.append(f"• {cl['count']} deadlines ({w0} – {w1}): {', '.join(esc(t) for t in cl['titles'][:4])}")

    if report.get("clashes"):
        lines.append("\n**⚠️ Schedule Clashes:**")
        for c in report["clashes"]:
            lines.append(f"• {esc(c)}")

    if report.get("suggested_blocks"):
        lines.append("\n**📅 Suggested Prep Work Blocks:**")
        for b in report["suggested_blocks"]:
            t = b["block_start"].strftime("%a %d %b %H:%M")
            course = f" ({esc(b['course'])})" if b.get("course") else ""
            lines.append(f"• **{esc(b['title'])}**{course} — {t} ({b['duration_hours']}h block)")

    return fit_message("\n".join(lines))


def build_search_results(query: str, rows: list[sqlite3.Row], *, tz: ZoneInfo) -> str:
    if not rows:
        return f"No stored items matched `{esc(query)}`."
    lines = [f"**Search results for `{esc(query)}` ({len(rows)})**"]
    for r in rows:
        course = f"[{esc(r['course'])}] " if r["course"] else ""
        due = _local(r["due_at"], tz).strftime("%a %d %b %H:%M" if r["time_known"] else "%a %d %b") if r["due_at"] else "no due date"
        lines.append(f"• #{r['id']} {course}**{esc(r['title'])}** — {due} ({r['type']}, {r['status']})")
    return fit_message("\n".join(lines))


def _plain_when(iso: str | None, time_known: bool, tz: ZoneInfo) -> str:
    if not iso:
        return "no date"
    return _local(iso, tz).strftime("%a %d %b %Y %H:%M" if time_known else "%a %d %b %Y")


def _quote(text: str | None, limit: int = 200) -> str:
    """A quote from the source, escaped (no markdown, no pings) and cut at `limit` characters."""
    t = " ".join((text or "").split())
    return f"“{esc(t[:limit])}{'…' if len(t) > limit else ''}”" if t else "(no quote kept)"


def build_provenance_lines(prov: dict, *, tz: ZoneInfo) -> list[str]:
    """Where a date came from, in plain words. Everything from the source is escaped."""
    lines = [f"**Where this date came from** (item #{prov['item_id']})",
             f"• **{esc(prov['title'])}** is due {_plain_when(prov['due_at'], prov['time_known'], tz)}.",
             f"• Source: {esc(prov['source_label'])} · standing: {esc(prov['authority_name'])}"]
    if prov.get("subject") and prov["source_group"] != "lms":
        lines.append(f"• Subject: {esc(prov['subject'][:120])}")
    if prov.get("received_at"):
        lines.append(f"• Received: {_plain_when(prov['received_at'], True, tz)}")
    if prov.get("url"):
        lines.append(f"• Page: <{prov['url'].replace('>', '')}>")
    lines.append(f"• It says: {_quote(prov['evidence_quote'])}")
    for rev in prov.get("revisions", [])[:3]:
        was = f"{rev['prev_due_date']} {rev['prev_due_time'] or ''}".strip()
        now = f"{rev['new_due_date']} {rev['new_due_time'] or ''}".strip()
        lines.append(f"• Moved from {esc(was)} to {esc(now)} ({esc(rev['authority_name'])} source)")
    return lines


def build_conflict_lines(conflicts: list, *, tz: ZoneInfo) -> list[str]:
    """Sources that disagree: both dates side by side, then which one is used and why."""
    if not conflicts:
        return []
    lines = ["⚠️ **Sources disagree**"]
    for c in conflicts[:3]:
        lines.append(f"• {esc(c.this_source_label)} says "
                     f"**{_plain_when(c.this_due_at, c.this_time_known, tz)}** (#{c.item_id}): {_quote(c.this_quote, 120)}")
        lines.append(f"• {esc(c.other_source_label)} says "
                     f"**{_plain_when(c.other_due_at, c.other_time_known, tz)}** (#{c.other_item_id}): {_quote(c.other_quote, 120)}")
        lines.append(f"{esc(c.sentence)} Say \"use the email date\" or \"use the Blackboard date\" to choose; "
                     "I will not pick for you.")
    return lines


def build_audit_card(
    row: sqlite3.Row,
    *,
    tz: ZoneInfo,
    chain_ok: bool,
    chain_count: int,
    revisions: list[sqlite3.Row],
    chain_rows: list[sqlite3.Row],
    provenance: dict | None = None,
    conflicts: list | None = None,
) -> str:
    """Provenance first (source, when received, quote), then disagreeing sources, then the hash chain."""
    due = _local(row["due_at"], tz).strftime("%Y-%m-%d %H:%M" if row["time_known"] else "%Y-%m-%d") if row["due_at"] else "none"
    chain_badge = f"✅ Valid ({chain_count} entries)" if chain_ok else f"❌ Tampered at #{chain_count}"
    lines: list[str] = []
    if provenance:
        lines += build_provenance_lines(provenance, tz=tz)
        lines += ["", *build_conflict_lines(conflicts or [], tz=tz)] if conflicts else []
        lines.append("")
    lines += [
        f"**Audit Trail — Item #{row['id']}**",
        f"• Title: **{esc(row['title'])}** ({esc(row['type'])}, status: {esc(row['status'])})",
        f"• Source: {esc(row['source_name'])} ({esc(row['kind'])}) | Due: {due}",
        f"• Suspicious: {'Yes' if row['suspicious'] else 'No'} | Hash Chain: {chain_badge}",
    ]
    if not provenance:
        lines.append(f"• Verbatim Quote: `{esc(row['evidence_quote'][:240])}`")
    if revisions and not provenance:
        lines.append("• Revisions:")
        for rev in revisions[:5]:
            lines.append(
                f"  - {rev['prev_due_date']} {rev['prev_due_time'] or ''} -> "
                f"{rev['new_due_date']} {rev['new_due_time'] or ''} (authority={rev['source_authority']})"
            )
    if chain_rows:
        lines.append("• Recent Graph Nodes:")
        for ch in chain_rows[:5]:
            lines.append(f"  - `{esc(ch['node_name'])}` [{esc(ch['tier'])}] {esc(ch['status'])} ({ch['latency_ms']}ms)")
    return fit_message("\n".join(lines))


def build_portfolio_view(entries: list[dict]) -> str:
    """Build summary of logged portfolio entries."""
    if not entries:
        return "No portfolio entries logged yet. Mark opportunities as 'interested' to record them."
    lines = [f"**Opportunity Portfolio ({len(entries)} entries)**"]
    for e in entries:
        lines.append(f"• **{esc(e['opportunity_name'])}** — Role: {esc(e['role'])} (status: {esc(e['outcome'])})")
    lines.append("\nExport full markdown portfolio to file using `/portfolio export`.")
    return fit_message("\n".join(lines))


# ---------------------------------------------------------------------------------------------------
# Discord detail level (docs/PRIVACY_PROOF_SPEC.md A3)
#
# Discord is a cloud service: what the bot sends is stored on Discord's servers. In "minimal" mode the
# proactive DMs and the replies that would show mail-derived text carry COUNTS ONLY. Every count comes
# from SQLite; no title, sender, quote or course name is ever read into these builders.
# ---------------------------------------------------------------------------------------------------

DETAIL_SETTING = "discord_detail"
DETAIL_LEVELS = ("full", "minimal")
OPEN_APP = "Open the desktop app to see them."


def detail_level(conn: sqlite3.Connection, settings) -> str:
    """'full' or 'minimal'. The owner's stored choice wins over the env value; anything else means 'full'."""
    stored = repo.get_setting(conn, DETAIL_SETTING)
    if stored in DETAIL_LEVELS:
        return stored
    configured = getattr(settings, "discord_detail", "full")
    return configured if configured in DETAIL_LEVELS else "full"


def _count(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def minimal_counts(conn: sqlite3.Connection, *, now: datetime, hours: int = 48) -> dict[str, int]:
    from secretary.pipeline import open_opportunities

    rows = visible(repo.items_due_between(conn, now, now + timedelta(hours=hours)), load_interests(conn))
    return {
        "deadlines": sum(1 for r in rows if r["type"] == "deadline"),
        "events": sum(1 for r in rows if r["type"] != "deadline"),
        "opportunities": sum(s.is_new for s in open_opportunities.open_list(conn, now=now)),
        "warnings": len(repo.unalerted_high_mail_warnings(conn, since=now - timedelta(days=3))),
        "moved": len(repo.unalerted_moves(conn)),
    }


def build_minimal_summary(conn: sqlite3.Connection, *, now: datetime) -> str:
    """'3 deadlines in the next 48 hours, 1 new opportunity, 1 message warning. Open the desktop app to see them.'"""
    c = minimal_counts(conn, now=now)
    parts = [f"{_count(c['deadlines'], 'deadline')} in the next 48 hours"]
    if c["opportunities"]:
        parts.append(_count(c["opportunities"], "new opportunity", "new opportunities"))
    if c["warnings"]:
        parts.append(_count(c["warnings"], "message warning"))
    if c["moved"]:
        parts.append(_count(c["moved"], "moved deadline"))
    return ", ".join(parts) + ". " + OPEN_APP


def build_minimal_digest(conn: sqlite3.Connection, *, now: datetime, tz: ZoneInfo) -> str:
    return f"**Daily digest** — {now.astimezone(tz):%a %d %b %Y}\n{build_minimal_summary(conn, now=now)}"


def build_minimal_weekly(
    conn: sqlite3.Connection, *, now: datetime, tz: ZoneInfo, show_grades: bool = False
) -> str:
    rows = visible(repo.items_due_between(conn, now, now + timedelta(days=7)), load_interests(conn))
    n = sum(1 for r in rows if r["type"] == "deadline")
    parts = [f"{_count(n, 'deadline')} in the next 7 days"]
    if show_grades:
        g_count = len(repo.new_grades_between(conn, now - timedelta(days=7), now))
        if g_count:
            parts.append(f"{_count(g_count, 'new grade')} this week")
    return (f"**Weekly review** — {now.astimezone(tz):%a %d %b %Y}\n"
            f"{', '.join(parts)}. {OPEN_APP}")


def build_minimal_alert(kind: str, count: int) -> str:
    """One proactive alert, counts only. kind: urgent | moved | phish | start | gap | missed | updates."""
    if kind == "urgent":
        return f"⚠️ {_count(count, 'deadline')} due in the next 48 hours. {OPEN_APP}"
    if kind == "moved":
        return f"🔄 {_count(count, 'deadline')} moved. {OPEN_APP}"
    if kind == "phish":
        return f"🛡 {_count(count, 'message warning')}. {OPEN_APP}"
    if kind == "ask":
        return f"✉️ {_count(count, 'message')} needs your decision. {OPEN_APP}"
    if kind == "start":
        return f"⏰ {_count(count, 'deadline')} may be time to start. {OPEN_APP}"
    if kind == "gap":
        return f"🕳 You have a free gap today for study. {OPEN_APP}"
    if kind == "missed":
        return f"📋 {_count(count, 'planned study block')} missed yesterday. {OPEN_APP}"
    if kind == "clash":
        return f"📅 {_count(count, 'clash', 'clashes')} in your calendar. {OPEN_APP}"
    if kind == "event":
        return f"📅 {_count(count, 'event')} soon. {OPEN_APP}"
    if kind == "life":
        return f"📌 {_count(count, 'home and life reminder')}. {OPEN_APP}"
    if kind == "updates":
        return f"📄 {_count(count, 'new grade or document', 'new grades or documents')}. {OPEN_APP}"
    return f"{_count(count, 'update')}. {OPEN_APP}"


def build_minimal_status(conn: sqlite3.Connection) -> str:
    """Status without source names (they hold sender addresses): state and counts only."""
    sources = repo.list_sources(conn)
    return "\n".join([
        "**Status**",
        "State: ⏸ paused" if repo.is_paused(conn) else "State: ▶️ running",
        f"Sources: {len(sources)}.",
    ])
