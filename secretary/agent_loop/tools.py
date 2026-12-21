"""Implementations of the 10 general tools for the agent loop (docs/AGENT_LOOP_DESIGN.md).

Each tool wraps existing product code where it exists, enforces path/host/vault boundaries, and
returns a ToolResult with short, cleanable summary text and source labels. Raw vault values
never leave execution code.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from secretary import undo, watch as watch_mod
from secretary.agent_loop.browser_steps import (
    ComputerUseSession,
    StaleSnapshotError,
    StepNeedsApprovalError,
    UncertainActionError,
)
from secretary.agent_loop.gate import (
    ALLOWED_DOWNLOAD_EXTS,
    GateContext,
    _site_allowed_hosts,
    find_site,
    site_to_dict,
)
from secretary.agent_loop.schemas import (
    BackArgs,
    BrowseArgs,
    ChooseArgs,
    ClickArgs,
    DownloadArgs,
    DraftArgs,
    FillFormArgs,
    LookArgs,
    OpenArgs,
    PointArgs,
    PressKeyArgs,
    ReadArgs,
    RememberArgs,
    ScheduleArgs,
    ScrollArgs,
    SearchArgs,
    SwitchTabArgs,
    TellUserArgs,
    TypeArgs,
    VaultArgs,
)
from secretary.chat import profile_edit
from secretary.collectors import notes_cortex
from secretary.collectors.desktop.policy import (
    BackgroundInputRefusedError,
    DesktopRefusedError,
    render_desktop_controls,
)
from secretary.collectors.desktop.surface import StaleDesktopSnapshotError
from secretary.collectors.portal.agent_actions import render_controls
from secretary.pipeline import form_fill
from secretary.pipeline.deadlines import resolve_relative_date
from secretary.safety import outbound, personal_detail
from secretary.safety.allowlist import is_site_url_allowed
from secretary.store import repo
from secretary.store.db import connect

MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024
IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_SAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9._-]+")


class ToolExecutionError(RuntimeError):
    """A tool could not complete safely."""


@dataclass(frozen=True)
class ToolResult:
    text: str
    sources: list[str] = field(default_factory=list)
    undo_id: int | None = None
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolContext:
    db_path: Path | str
    settings: Any
    llm: Any
    now_fn: Callable[[], datetime]
    owner_request: str
    via: str = "chat"
    unattended: bool = False
    # Optional adapters (wired by UnifiedChatService in production, fakes in tests/eval)
    portal_runner: Callable[[dict[str, Any], str, str | None], str] | None = None
    # After the owner approves a browse step that changes something: the hybrid browser agent, which acts on
    # the page and still pauses on its own exact-step card for every control that changes something.
    portal_actor: Callable[[dict[str, Any], str, str | None], str] | None = None
    download_fetcher: Callable[[dict[str, Any], DownloadArgs], tuple[str, bytes]] | None = None
    web_form_filler: Callable[[dict[str, Any], FillFormArgs, dict[str, str]], dict[str, Any]] | None = None
    ocr_fn: Callable[[Path, str], str] | None = None
    vault_reader: Callable[[], dict[str, str]] | None = None
    draft_sender: Callable[[DraftArgs], dict[str, Any]] | None = None
    discord_notifier: Callable[[str], None] | None = None
    # Computer-use step tools & NOCA / Freefall extensions (docs/AGENT_LOOP_DESIGN.md §9)
    session: ComputerUseSession | None = None
    browser_steps: Any = None
    desktop_surface: Any = None
    point_fn: Callable[[str, bytes, str], Any] | None = None
    assessor_fn: Callable[[str, Any], tuple[bool, str]] | None = None
    mode: str = "live"
    computer_use: bool = False

    def gate_ctx(self) -> GateContext:
        return GateContext(
            db_path=self.db_path,
            settings=self.settings,
            owner_request=self.owner_request,
            via=self.via,
            unattended=self.unattended,
            session=self.session,
        )


def _safe_segment(raw: str, fallback: str) -> str:
    cleaned = _SAFE_SEGMENT_RE.sub("_", (raw or "").strip()).strip("._-")
    return cleaned[:60] or fallback


def _safe_path_under(root: Path, rel: str) -> Path:
    root_resolved = root.resolve()
    raw_path = Path(rel)
    if raw_path.is_absolute():
        candidate = raw_path.resolve()
    else:
        candidate = (root_resolved / raw_path).resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError as exc:
        raise ToolExecutionError("Refusing to access a path outside your configured notes folder.") from exc
    return candidate


def _load_sites(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [site_to_dict(r) for r in repo.list_sites(conn)]


def _read_vault_values(ctx: ToolContext) -> dict[str, str]:
    """Read raw vault values solely for code-side form filling or redaction. Never log or return them."""
    if ctx.vault_reader is not None:
        return dict(ctx.vault_reader())
    out: dict[str, str] = {}
    conn = connect(ctx.db_path)
    try:
        out.update(repo.get_profile(conn))
    finally:
        conn.close()
    try:
        from secretary.store import finance_db

        if Path(ctx.settings.finance_db_path).exists():
            fconn = finance_db.connect(ctx.settings.finance_db_path)
            try:
                out.update(finance_db.get_personal_details(fconn))
            finally:
                fconn.close()
    except Exception:  # noqa: BLE001 - vault may be locked or absent in minimal installs
        pass
    return out


# ---------------------------------------------------------------------------
# Tool 1: search (T0)
# ---------------------------------------------------------------------------

def run_search(args: SearchArgs, ctx: ToolContext) -> ToolResult:
    conn = connect(ctx.db_path)
    try:
        lines: list[str] = []
        sources: list[str] = []
        q = args.query.strip()
        lim = args.limit

        if args.scope in ("all", "deadlines", "mail"):
            hits = repo.search_items_fts(conn, q, limit=lim)
            if not hits:
                like = f"%{q}%"
                hits = list(conn.execute(
                    "SELECT id, type, title, course, due_at, status, suspicious FROM item "
                    "WHERE status != 'dismissed' AND (title LIKE ? OR course LIKE ? OR evidence_quote LIKE ?) "
                    "ORDER BY due_at IS NULL, due_at ASC LIMIT ?",
                    (like, like, like, lim),
                ))
            for h in hits[:lim]:
                row = dict(h)
                if row.get("suspicious"):
                    continue
                due = str(row.get("due_at") or "no date")[:16]
                course = f" [{row['course']}]" if row.get("course") else ""
                lines.append(f"- #{row['id']} ({row.get('type', 'item')}){course} {row['title']} — {due}")
                sources.append(f"item:#{row['id']}")

        if args.scope in ("all", "notes"):
            notes_cortex.ensure_tables(conn)
            for p in notes_cortex.search_passages(conn, q, limit=min(lim, 6)):
                loc = notes_cortex.format_location(p.path, p.loc_start, p.loc_end)
                lines.append(f"- Note {loc}: {p.snippet[:160]}")
                sources.append(f"note:{loc}")

        if args.scope in ("all", "opportunities"):
            ql = q.lower()
            opps = [o for o in repo.list_opportunities(conn) if ql in (o.name + " " + o.organiser).lower()][:lim]
            for o in opps:
                lines.append(f"- Opportunity #{o.id}: {o.name} ({o.status})")
                sources.append(f"opportunity:#{o.id}")

        if args.scope in ("all", "grades"):
            like = f"%{q}%"
            try:
                rows = list(conn.execute(
                    "SELECT course, item, score, out_of FROM grade WHERE course LIKE ? OR item LIKE ? LIMIT ?",
                    (like, like, lim),
                ))
                for r in rows:
                    lines.append(f"- Grade {r['course']} {r['item']}: {r['score']}/{r['out_of']}")
                    sources.append(f"grade:{r['course']}")
            except sqlite3.Error:
                pass

        if args.scope == "finance" or (args.scope == "all" and any(
            w in q.lower() for w in ("spend", "bill", "finance", "money", "charge", "bank", "budget", "transaction", "洗費", "賬單")
        )):
            try:
                from secretary.pipeline import finance as fin_mod
                from secretary.store import finance_db

                if Path(ctx.settings.finance_db_path).exists():
                    fconn = finance_db.connect(ctx.settings.finance_db_path)
                    try:
                        summary = fin_mod.dashboard_summary(ctx.settings, fconn)
                        if summary and summary.get("configured"):
                            lines.append(f"- Finance summary (aggregate only): {json.dumps(summary, ensure_ascii=False)[:240]}")
                            sources.append("finance:summary")
                    finally:
                        fconn.close()
            except Exception:  # noqa: BLE001 - finance vault optional
                pass

        if not lines:
            return ToolResult(text=f"No matches found for '{q}' in {args.scope}.", sources=[])
        return ToolResult(text="\n".join(lines[: lim * 2]), sources=sources[:12])
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Tool 2: browse (T0 read / T2 change)
# ---------------------------------------------------------------------------

def run_browse(args: BrowseArgs, ctx: ToolContext, *, approved: bool = False) -> ToolResult:
    conn = connect(ctx.db_path)
    try:
        site = find_site(_load_sites(conn), args.site, args.url)
    finally:
        conn.close()
    if site is None:
        raise ToolExecutionError("Site not found in your Sites list.")
    if approved:
        # An approved step must act or say plainly that it did not: never fall back to a read and report it.
        if ctx.portal_actor is None:
            return ToolResult(
                text=f"Nothing was changed on {site['name']}: I can't act on that site from here. "
                     "Open it in Agent Chrome and do that step yourself.",
                sources=[f"site:{site['name']}"],
                data={"changed": False},
            )
        answer = ctx.portal_actor(site, args.goal, args.url)
        return ToolResult(text=answer, sources=[f"site:{site['name']}"])
    if ctx.portal_runner is None:
        return ToolResult(
            text=f"Browser runner is not connected right now; open {site['name']} in Agent Chrome to check.",
            sources=[f"site:{site['name']}"],
        )
    answer = ctx.portal_runner(site, args.goal, args.url)
    return ToolResult(text=answer, sources=[f"site:{site['name']}"])


# ---------------------------------------------------------------------------
# Tool 3: download (T1)
# ---------------------------------------------------------------------------

def _default_download_fetch(site: dict[str, Any], args: DownloadArgs) -> tuple[str, bytes]:
    raise ToolExecutionError(
        f"Live file download from {site['name']} is not connected in this session; open the site in Agent Chrome to save it."
    )


def run_download(args: DownloadArgs, ctx: ToolContext) -> ToolResult:
    notes_dir = getattr(ctx.settings, "notes_dir", None)
    if not notes_dir:
        raise ToolExecutionError("No notes folder is configured in Settings.")
    conn = connect(ctx.db_path)
    try:
        site = find_site(_load_sites(conn), args.site, args.url)
    finally:
        conn.close()
    if site is None:
        raise ToolExecutionError("Site not found in your Sites list.")
    if args.url and not is_site_url_allowed(args.url, _site_allowed_hosts(site)):
        raise ToolExecutionError("Download URL is outside the site's allowed hosts.")

    fetcher = ctx.download_fetcher or _default_download_fetch
    raw_name, data = fetcher(site, args)
    if len(data) > MAX_DOWNLOAD_BYTES:
        raise ToolExecutionError("File exceeds the 20 MB download cap.")
    safe_name = _safe_segment(raw_name, "download.pdf")
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_DOWNLOAD_EXTS:
        raise ToolExecutionError(f"File extension {ext or '(none)'} is not allowed.")

    rel_parts = []
    if args.course:
        rel_parts.append(_safe_segment(args.course, "course"))
    if args.week:
        rel_parts.append(_safe_segment(args.week, "week"))
    rel_parts.append(safe_name)
    dest = _safe_path_under(Path(notes_dir), "/".join(rel_parts))
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        stem, suf = dest.stem, dest.suffix
        dest = dest.with_name(f"{stem}_{hashlib.sha256(data).hexdigest()[:6]}{suf}")

    now = ctx.now_fn()
    conn = connect(ctx.db_path)
    try:
        tr = undo.begin(conn, "file_download", {"path": str(dest)})
        dest.write_bytes(data)
        try:
            notes_cortex.index_notes(conn, notes_dir)
        except Exception:  # noqa: BLE001 - indexing best-effort after save
            pass
        rel_label = str(dest.relative_to(Path(notes_dir).resolve())).replace("\\", "/")
        repo.audit(conn, "agent", "file_downloaded", {"site": site["name"], "file": rel_label, "bytes": len(data)},
                   now=now)
        uid = undo.finish(tr, conn, now=now)
        return ToolResult(
            text=f"Saved {rel_label} ({len(data)} bytes) from {site['name']} into your notes folder.",
            sources=[f"note:{rel_label}"],
            undo_id=uid,
            data={"path": str(dest), "relative": rel_label, "bytes": len(data)},
        )
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Tool 4: read (T0 — files + optional loopback OCR hook for photos)
# ---------------------------------------------------------------------------

def _default_ocr(path: Path, question: str, ocr_base_url: str) -> str:
    base = (ocr_base_url or "").strip().rstrip("/")
    if not base:
        return "No local photo-reading (OCR) model is configured yet, so I cannot read that photo."
    from secretary.llm.client import complete_image_ocr

    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    return complete_image_ocr(base, b64, mime, question)


def _excerpt_for_question(text: str, question: str, limit: int = 560) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= limit:
        return clean
    terms = [t.lower() for t in re.findall(r"[A-Za-z0-9\u4e00-\u9fff]{2,}", question or "")]
    best_pos = 0
    best_score = -1
    step = 180
    low = clean.lower()
    for pos in range(0, max(1, len(clean) - limit + 1), step):
        window = low[pos: pos + limit]
        score = sum(1 for t in terms if t in window)
        if score > best_score:
            best_score = score
            best_pos = pos
    return clean[best_pos: best_pos + limit]


def run_read(args: ReadArgs, ctx: ToolContext) -> ToolResult:
    notes_dir = getattr(ctx.settings, "notes_dir", None)
    if not notes_dir:
        raise ToolExecutionError("No notes folder is configured in Settings.")
    path = _safe_path_under(Path(notes_dir), args.path)
    if not path.exists() or not path.is_file():
        raise ToolExecutionError(f"File not found in notes folder: {args.path}")
    ext = path.suffix.lower()
    rel_label = str(path.relative_to(Path(notes_dir).resolve())).replace("\\", "/")

    if ext in IMAGE_EXTS:
        if ctx.ocr_fn is not None:
            answer = ctx.ocr_fn(path, args.question)
        else:
            answer = _default_ocr(path, args.question, getattr(ctx.settings, "ocr_base_url", ""))
        return ToolResult(text=answer, sources=[f"note:{rel_label}"])

    if ext == ".pdf":
        pages = notes_cortex.read_pdf_pages(path.read_bytes())
        full = "\n".join(pages)
    elif ext in (".txt", ".md", ".csv", ".ics", ".json"):
        full = path.read_text(encoding="utf-8", errors="replace")
    elif ext == ".docx":
        from secretary.collectors.attachments import read_attachment_text

        full = read_attachment_text(path)
    else:
        raise ToolExecutionError(f"Unsupported file type: {ext or '(none)'}")

    excerpt = _excerpt_for_question(full, args.question)
    return ToolResult(text=excerpt or "(empty file)", sources=[f"note:{rel_label}"])


# ---------------------------------------------------------------------------
# Tool 5: fill_form (T2 — NEVER runs without approved=True; vault values code-only)
# ---------------------------------------------------------------------------

def _resolve_vault_placeholders(fields: dict[str, str], vault: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    resolved: dict[str, str] = {}
    masked_summary: list[str] = []
    for k, v in fields.items():
        if isinstance(v, str) and v.startswith("vault:"):
            vkey = v[len("vault:"):].strip()
            actual = vault.get(vkey, "")
            if not actual:
                continue
            resolved[k] = actual
            shown = personal_detail.mask(vkey, actual) if vkey in personal_detail.KEYS else "(from profile)"
            masked_summary.append(f"{k}={shown}")
        else:
            resolved[k] = v
            masked_summary.append(f"{k}=(provided)")
    return resolved, masked_summary


def run_fill_form(args: FillFormArgs, ctx: ToolContext, *, approved: bool = False) -> ToolResult:
    if not approved:
        raise ToolExecutionError("fill_form requires owner approval before filling any field.")
    vault = _read_vault_values(ctx)
    resolved_values, masked_summary = _resolve_vault_placeholders(args.fields, vault)

    if args.kind == "web":
        conn = connect(ctx.db_path)
        try:
            site = find_site(_load_sites(conn), args.target, args.target if args.target.startswith("http") else None)
        finally:
            conn.close()
        if site is None:
            raise ToolExecutionError("Web form site is not in your Sites list.")
        if ctx.web_form_filler is None:
            return ToolResult(
                text=f"Web form filling for {site['name']} is not connected in this session. Open the form in Agent Chrome to finish it yourself.",
                sources=[f"site:{site['name']}"],
            )
        outcome = ctx.web_form_filler(site, args, resolved_values)
        filled_count = int(outcome.get("filled_count", len(resolved_values)))
        skipped = [str(k)[:40] for k in (outcome.get("skipped") or [])][:10]
        now = ctx.now_fn()
        conn = connect(ctx.db_path)
        try:
            repo.audit(conn, "owner", "web_form_filled", {"site": site["name"], "filled_count": filled_count}, now=now)
        finally:
            conn.close()
        left = (f" I left these for you: {', '.join(skipped)}." if skipped else "")
        return ToolResult(
            text=f"Filled {filled_count} fields on {site['name']} (stopped before Submit).{left} "
                 "Check the page in Agent Chrome and submit it yourself.",
            sources=[f"site:{site['name']}"],
            data={"filled_count": filled_count, "fields_masked": masked_summary, "stopped_before_submit": True,
                  "skipped": skipped},
        )

    # PDF form inside notes_dir
    notes_dir = getattr(ctx.settings, "notes_dir", None)
    if not notes_dir:
        raise ToolExecutionError("No notes folder is configured in Settings.")
    pdf_path = _safe_path_under(Path(notes_dir), args.target)
    if not pdf_path.exists() or pdf_path.suffix.lower() != ".pdf":
        raise ToolExecutionError("PDF form not found in your notes folder.")
    raw = pdf_path.read_bytes()
    analysis = form_fill.analyse_pdf(raw)
    if analysis.suspicious:
        raise ToolExecutionError(form_fill.SUSPICIOUS_LINE)
    if not analysis.fillable:
        return ToolResult(text=form_fill.NO_FIELDS_LINE, sources=[f"note:{pdf_path.name}"])
    # Map field_name -> resolved value (matching either exact field_name or field label)
    by_field: dict[str, str] = {}
    for ff in analysis.fields:
        if ff.field_name in resolved_values:
            by_field[ff.field_name] = resolved_values[ff.field_name]
        elif ff.label in resolved_values:
            by_field[ff.field_name] = resolved_values[ff.label]
        else:
            for fk, fv in args.fields.items():
                if isinstance(fv, str) and fv.startswith("vault:"):
                    vkey = fv[len("vault:"):].strip()
                    if vkey in ff.label.lower() and ff.label in resolved_values:
                        by_field[ff.field_name] = resolved_values[ff.label]
    filled_bytes = form_fill.fill_pdf(raw, by_field)
    out_path = pdf_path.with_name(f"{pdf_path.stem}_FILLED.pdf")
    out_path.write_bytes(filled_bytes)
    now = ctx.now_fn()
    conn = connect(ctx.db_path)
    try:
        repo.audit(conn, "owner", "fill_form", {"file": pdf_path.name, "filled_count": len(by_field)}, now=now)
    finally:
        conn.close()
    return ToolResult(
        text=f"Filled {len(by_field)} fields into {out_path.name}. {form_fill.FILLED_MESSAGE}",
        sources=[f"note:{out_path.name}"],
        data={"output_file": out_path.name, "filled_count": len(by_field), "fields_masked": masked_summary},
    )


# ---------------------------------------------------------------------------
# Tool 6: schedule (T1 reminder / T2 watch)
# ---------------------------------------------------------------------------

def _parse_due(raw: str, now: datetime, tz: Any) -> tuple[datetime | None, bool]:
    text = (raw or "").strip()
    if not text:
        return None, False
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt, ("T" in text or ":" in text)
    except ValueError:
        pass
    from secretary.chat.service import reminder_due

    due, known = reminder_due(text, now=now, tz=tz)
    if due is not None:
        return due, known
    rel = resolve_relative_date(text, now)
    if rel is not None:
        return rel, False
    return None, False


def run_schedule(args: ScheduleArgs, ctx: ToolContext, *, approved: bool = False) -> ToolResult:
    now = ctx.now_fn()
    tz = ctx.settings.tz
    if args.kind == "reminder":
        due, time_known = _parse_due(args.due_at, now, tz)
        if due is None:
            raise ToolExecutionError(f"Could not parse due date: {args.due_at!r}")
        if due.astimezone(tz).date() < now.astimezone(tz).date():
            raise ToolExecutionError("That day has already passed, so I didn't add it.")
        from secretary.domain import ItemRow

        conn = connect(ctx.db_path)
        try:
            src = repo.upsert_source(conn, "owner", "owner:reminders")
            words = f"{args.title.strip()} ({args.due_at.strip()})"
            raw_id, _ = repo.insert_raw_item(
                conn, source_id=src, external_id=f"reminder-{secrets.token_hex(6)}",
                title=args.title.strip(), body_text=words, url=None, fetched_at=now,
                label=getattr(ctx.settings, "data_label", "real"),
            )
            iid = repo.insert_item(
                conn, raw_id,
                ItemRow(type="deadline", title=args.title.strip()[:120], evidence_quote=words,
                        due_at=due, time_known=time_known),
                now=now,
            )
            tr = undo.Tracker("reminder_add", {"item_id": iid, "raw_item_id": raw_id},
                              {"item_id": iid, "exists": False, "raw_item_id": raw_id})
            repo.audit(conn, "owner", "reminder_added", {"item_id": iid}, now=now)
            uid = undo.finish(tr, conn, now=now)
            day = due.astimezone(tz)
            when = f"{day:%a} {day.day} {day:%b %Y}" + (f" {day:%H:%M}" if time_known else "")
            return ToolResult(
                text=f"Added reminder #{iid}: {args.title.strip()}, due {when}.",
                sources=[f"item:#{iid}"],
                undo_id=uid,
                data={"item_id": iid, "due_at": due.isoformat()},
            )
        finally:
            conn.close()

    # watch requires approval
    if not approved:
        raise ToolExecutionError("Starting a watch requires owner approval.")
    conn = connect(ctx.db_path)
    try:
        site = find_site(_load_sites(conn), args.site)
        if site is None:
            raise ToolExecutionError("Site not found in your Sites list.")
        wid = watch_mod.add(
            conn, site_name=str(site["name"]), start_url=str(site["start_url"]),
            goal=args.goal.strip(), every_min=args.every_min, days=args.days, now=now,
        )
        return ToolResult(
            text=f"Started read-only watch #{wid} on {site['name']} (every {watch_mod.clamp_every(args.every_min)} min).",
            sources=[f"watch:#{wid}"],
            data={"watch_id": wid},
        )
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Tool 7: remember (T1 — grounded in owner request only)
# ---------------------------------------------------------------------------

def run_remember(args: RememberArgs, ctx: ToolContext) -> ToolResult:
    now = ctx.now_fn()
    conn = connect(ctx.db_path)
    try:
        if args.kind == "profile":
            edit = profile_edit.normalize(profile_edit.Edit(args.key, args.value, False), ctx.owner_request)
            tr = undo.begin(conn, "profile_edit", {"field": edit.field})
            prof = repo.get_profile(conn)
            prof[edit.field] = edit.value
            repo.set_profile(conn, prof)
            repo.audit(conn, "owner", "profile_edited", {"fields": [edit.field]}, now=now)
            uid = undo.finish(tr, conn, now=now)
            return ToolResult(text=f"Saved profile {edit.field}.", sources=[f"profile:{edit.field}"], undo_id=uid)

        if args.kind == "lesson":
            allowed_kinds = ("keep_sender", "skip_sender", "triage_example", "type_example")
            lkind = args.key if args.key in allowed_kinds else "triage_example"
            sender_val = args.value.strip()[:200] if lkind in ("keep_sender", "skip_sender") else None
            subject_val = None if sender_val else args.value.strip()[:200]
            label_val = "keep" if lkind == "keep_sender" else ("skip" if lkind == "skip_sender" else args.key or "note")
            cur = conn.execute(
                "INSERT INTO lesson(created_at, kind, sender, subject, label, active) VALUES (?, ?, ?, ?, ?, 1)",
                (repo.utc_iso(now), lkind, sender_val, subject_val, label_val[:80]),
            )
            conn.commit()
            lid = int(cur.lastrowid)
            repo.audit(conn, "owner", "lesson_added", {"lesson_id": lid}, now=now)
            return ToolResult(text=f"Remembered lesson #{lid}: {args.value.strip()[:120]}", sources=[f"lesson:#{lid}"])

        # note: save as a personal setting fact (non-sensitive)
        key = f"owner_note.{_safe_segment(args.key or 'fact', 'fact')}"
        repo.set_setting(conn, key, args.value.strip())
        repo.audit(conn, "owner", "owner_note_saved", {"key": key}, now=now)
        return ToolResult(text=f"Saved note '{args.key or 'fact'}'.", sources=[f"setting:{key}"])
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Tool 8: vault (T0 — metadata and expiry only, NEVER raw values)
# ---------------------------------------------------------------------------

def run_vault(args: VaultArgs, ctx: ToolContext) -> ToolResult:
    if args.action == "list_keys":
        vault = _read_vault_values(ctx)
        conn = connect(ctx.db_path)
        try:
            prof = repo.get_profile(conn)
        finally:
            conn.close()
        keys = []
        for k in personal_detail.KEYS:
            if k in vault and vault[k]:
                keys.append(f"- {k}: saved ({personal_detail.mask(k, vault[k])})")
            else:
                keys.append(f"- {k}: not set")
        for k in ("name", "student_id", "programme", "year", "institution"):
            keys.append(f"- {k}: {'saved' if prof.get(k) else 'not set'}")
        return ToolResult(text="Vault keys (values stay sealed):\n" + "\n".join(keys), sources=["vault:keys"])

    # check_expiry
    now = ctx.now_fn()
    horizon = now + timedelta(days=365)
    conn = connect(ctx.db_path)
    try:
        rows = list(conn.execute(
            "SELECT id, title, due_at FROM item WHERE status = 'active' AND due_at IS NOT NULL "
            "AND (LOWER(title) LIKE '%expir%' OR LOWER(title) LIKE '%renew%' OR LOWER(title) LIKE '%passport%' "
            "OR LOWER(title) LIKE '%hkid%' OR LOWER(title) LIKE '%visa%' OR title LIKE '%續%' OR title LIKE '%到期%') "
            "ORDER BY due_at ASC LIMIT 10"
        ))
        if args.key:
            kl = args.key.lower()
            rows = [r for r in rows if kl in str(r["title"]).lower()]
        if not rows:
            return ToolResult(text="No upcoming expiry reminders found.", sources=["vault:expiry"])
        lines = [f"- #{r['id']} {r['title']} — {str(r['due_at'])[:10]}" for r in rows if r["due_at"] <= horizon.isoformat() or True]
        return ToolResult(text="Expiry reminders:\n" + "\n".join(lines), sources=[f"item:#{r['id']}" for r in rows])
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Tool 9: draft (T0 text draft / T2S send with approval)
# ---------------------------------------------------------------------------

def run_draft(args: DraftArgs, ctx: ToolContext, *, approved: bool = False) -> ToolResult:
    if not args.send:
        draft_text = f"To: {args.to or '(choose recipient)'}\nSubject: {args.subject}\n\n{args.body}"
        return ToolResult(
            text=f"Draft ready (not sent):\n{draft_text}",
            sources=["draft:local"],
            data={"draft": draft_text, "sent": False},
        )
    if not approved:
        raise ToolExecutionError("Sending email requires owner approval (T2S).")
    if ctx.draft_sender is None:
        raise ToolExecutionError("Email sending is not wired in this session.")
    outcome = ctx.draft_sender(args)
    return ToolResult(text=str(outcome.get("message") or "Email sent."), sources=["email:sent"], data=outcome)


# ---------------------------------------------------------------------------
# Tool 10: tell_user (T0 — defanged & outbound-checked for Discord)
# ---------------------------------------------------------------------------

def run_tell_user(args: TellUserArgs, ctx: ToolContext) -> ToolResult:
    msg = args.message.strip()
    if args.channel == "discord":
        from secretary.bot.natural import defang

        msg = defang(msg)
        verdict = outbound.check_outbound_for(ctx.settings, msg, channel="discord")
        if not verdict.ok:
            reason = ", ".join(verdict.kinds) or "sensitive content"
            return ToolResult(text=f"Blocked outbound Discord message ({reason}).", sources=["outbound:blocked"])
        if ctx.discord_notifier is not None:
            ctx.discord_notifier(msg)
            return ToolResult(text="Sent a message to your Discord DM.", sources=["discord:dm"])
    return ToolResult(text=msg, sources=["chat:message"])


def execute_tool(tool: str, args: Any, ctx: ToolContext, *, approved: bool = False) -> ToolResult:
    """Dispatch one validated tool call to its handler."""
    if tool == "search":
        return run_search(args, ctx)
    if tool == "browse":
        return run_browse(args, ctx, approved=approved)
    if tool == "download":
        return run_download(args, ctx)
    if tool == "read":
        return run_read(args, ctx)
    if tool == "fill_form":
        return run_fill_form(args, ctx, approved=approved)
    if tool == "schedule":
        return run_schedule(args, ctx, approved=approved)
    if tool == "remember":
        return run_remember(args, ctx)
    if tool == "vault":
        return run_vault(args, ctx)
    if tool == "draft":
        return run_draft(args, ctx, approved=approved)
    if tool == "tell_user":
        return run_tell_user(args, ctx)
    if tool == "open":
        return run_open(args, ctx)
    if tool == "look":
        return run_look(args, ctx)
    if tool == "click":
        return run_click(args, ctx, approved=approved)
    if tool == "type":
        return run_type(args, ctx, approved=approved)
    if tool == "choose":
        return run_choose(args, ctx, approved=approved)
    if tool == "press_key":
        return run_press_key(args, ctx, approved=approved)
    if tool == "scroll":
        return run_scroll(args, ctx)
    if tool == "back":
        return run_back(args, ctx)
    if tool == "switch_tab":
        return run_switch_tab(args, ctx)
    if tool == "point":
        return run_point(args, ctx, approved=approved)
    raise ToolExecutionError(f"Unknown tool: {tool!r}")


# ---------------------------------------------------------------------------
# Computer-use step tools (docs/AGENT_LOOP_DESIGN.md §9.1–9.3b)
# ---------------------------------------------------------------------------

def _session(ctx: ToolContext) -> ComputerUseSession:
    if ctx.session is None:
        ctx.session = ComputerUseSession(mode=ctx.mode if ctx.mode in ("live", "dry_run", "guide") else "live")  # type: ignore[arg-type]
    return ctx.session


def _active_mode(ctx: ToolContext) -> str:
    if ctx.session is not None and ctx.session.mode in ("live", "dry_run", "guide"):
        return ctx.session.mode
    return ctx.mode if ctx.mode in ("live", "dry_run", "guide") else "live"


def _sync_disturbances(ctx: ToolContext, sess: ComputerUseSession) -> None:
    ds = ctx.desktop_surface
    if ds is not None:
        sess.focus_disturbances = int(getattr(ds, "focus_disturbances", sess.focus_disturbances))
        sess.cursor_disturbances = int(getattr(ds, "cursor_disturbances", sess.cursor_disturbances))


def _format_browser_obs(obs: Any) -> str:
    ctrls = render_controls(getattr(obs, "controls", ()) or ())
    body = " ".join((getattr(obs, "text", "") or "").split())[:220]
    head = f"hash={obs.snapshot_hash} url={obs.url} title={obs.title}"
    parts = [head]
    if ctrls:
        parts.append("controls: " + ctrls[:260].replace("\n", " | "))
    if body:
        parts.append("text: " + body)
    return "\n".join(parts)


def _format_desktop_obs(obs: Any) -> str:
    ctrls = render_desktop_controls(getattr(obs, "controls", ()) or ())
    body = " ".join((getattr(obs, "text", "") or "").split())[:220]
    loc = f" folder={obs.folder_path}" if getattr(obs, "folder_path", "") else ""
    head = (
        f"hash={obs.snapshot_hash} app={obs.app_id} backend={obs.source_backend} "
        f"window={obs.window_id} title={obs.title}{loc}"
    )
    parts = [head]
    if ctrls:
        parts.append("controls: " + ctrls[:260].replace("\n", " | "))
    if body:
        parts.append("text: " + body)
    return "\n".join(parts)


def _resolve_single_value(raw: str, ctx: ToolContext) -> tuple[str, str]:
    """Resolve `vault:<key>` strictly inside execution code; never return the secret in the label."""
    if not raw.startswith("vault:"):
        return raw, f"({len(raw)} chars)"
    vkey = raw[len("vault:"):].strip()
    vault = _read_vault_values(ctx)
    actual = vault.get(vkey, "")
    if not actual:
        raise ToolExecutionError(f"Vault detail '{vkey}' is not saved. Add it in Settings first.")
    masked = personal_detail.mask(vkey, actual) if vkey in personal_detail.KEYS else "(from profile)"
    return actual, f"vault:{vkey} ({masked})"


def _record_non_live(sess: ComputerUseSession, mode: str, *, tool: str, summary: str, detail: dict[str, Any]) -> ToolResult:
    if mode == "dry_run":
        sess.dry_run_plan.append({"tool": tool, "summary": summary, **detail})
        return ToolResult(text=f"Dry run (not performed): {summary}", sources=["mode:dry_run"], data={"dry_run": True})
    sess.guide_steps.append({"tool": tool, "instruction": summary, **detail})
    return ToolResult(text=f"Guide (your step): {summary}", sources=["mode:guide"], data={"guide": True})


def _get_ctrl(obs: Any, n: int) -> Any:
    for c in getattr(obs, "controls", ()) or ():
        if int(getattr(c, "n", -1)) == n:
            return c
    raise StaleSnapshotError(f"Control [{n}] is no longer present. Call look again.")


def _mark_reconciled(sess: ComputerUseSession) -> None:
    sess.needs_reconcile = False
    sess.reconcile_reason = ""


def _raise_foreground_card(tool: str, args_dict: dict[str, Any], obs: Any, ctrl: Any, msg: str) -> None:
    pending_args = dict(args_dict)
    pending_args["allow_foreground"] = True
    raise StepNeedsApprovalError(
        msg,
        pending_approval={
            "tool": tool,
            "args": pending_args,
            "diff_summary": f"Bring {obs.title[:60]} to the front briefly and {tool} [{ctrl.n}] '{ctrl.label}'.",
            "question": f"{obs.title or obs.app_id} refused background input. Allow briefly bringing it to the front for this step?",
        },
        tier="T2",
    )


def run_open(args: OpenArgs, ctx: ToolContext) -> ToolResult:
    sess = _session(ctx)
    conn = connect(ctx.db_path)
    try:
        site = find_site(_load_sites(conn), args.site, args.url)
    finally:
        conn.close()
    if site is None:
        raise DesktopRefusedError("That site is not in your Sites list.")
    allowed = _site_allowed_hosts(site)
    if not is_site_url_allowed(args.url, allowed):
        raise DesktopRefusedError("That link is outside the site's allowed hosts.")
    if ctx.browser_steps is None:
        raise ToolExecutionError("Browser step controller is not connected right now.")
    obs = ctx.browser_steps.open_url(args.url, allowed)
    sess.current_site = site
    sess.last_browser_obs = obs
    sess.record_hash(obs.snapshot_hash)
    _mark_reconciled(sess)
    return ToolResult(
        text=_format_browser_obs(obs),
        sources=[f"site:{site['name']}"],
        data={"snapshot_hash": obs.snapshot_hash, "url": obs.url},
    )


def run_look(args: LookArgs, ctx: ToolContext) -> ToolResult:
    sess = _session(ctx)
    if args.target == "desktop":
        if ctx.desktop_surface is None:
            raise ToolExecutionError("Desktop reading is turned off or unavailable on this machine.")
        target = args.window_id or args.app or sess.active_desktop_window or ""
        obs = ctx.desktop_surface.observe(target)
        sess.last_desktop_obs = obs
        sess.active_desktop_window = obs.window_id
        sess.record_hash(obs.snapshot_hash)
        _mark_reconciled(sess)
        _sync_disturbances(ctx, sess)
        return ToolResult(
            text=_format_desktop_obs(obs),
            sources=[f"desktop:{obs.app_id}"],
            data={"snapshot_hash": obs.snapshot_hash, "app_id": obs.app_id, "backend": obs.source_backend},
        )
    if ctx.browser_steps is None:
        raise ToolExecutionError("Browser step controller is not connected right now.")
    obs = ctx.browser_steps.look()
    sess.last_browser_obs = obs
    sess.record_hash(obs.snapshot_hash)
    _mark_reconciled(sess)
    site_name = (sess.current_site or {}).get("name") or "browser"
    return ToolResult(
        text=_format_browser_obs(obs),
        sources=[f"site:{site_name}"],
        data={"snapshot_hash": obs.snapshot_hash, "url": obs.url},
    )


def run_click(args: ClickArgs, ctx: ToolContext, *, approved: bool = False) -> ToolResult:
    sess = _session(ctx)
    mode = _active_mode(ctx)
    if args.target == "desktop":
        obs = sess.last_desktop_obs
        if obs is None or obs.snapshot_hash != args.snapshot_hash:
            raise StaleSnapshotError("The desktop window changed since you last looked. Call look again.")
        ctrl = _get_ctrl(obs, args.n)
        if mode in ("dry_run", "guide"):
            return _record_non_live(
                sess, mode, tool="click",
                summary=f"Click [{ctrl.n}] '{ctrl.label}' in {obs.app_id}.",
                detail={"target": "desktop", "n": ctrl.n, "label": ctrl.label},
            )
        if ctx.desktop_surface is None:
            raise ToolExecutionError("Desktop control is not connected.")
        try:
            res = ctx.desktop_surface.click(
                obs.window_id, ctrl.n, expected_hash=args.snapshot_hash,
                approved=approved, allow_foreground=args.allow_foreground,
            )
        except StaleDesktopSnapshotError as exc:
            raise StaleSnapshotError(str(exc)) from exc
        except BackgroundInputRefusedError as exc:
            _raise_foreground_card("click", args.model_dump(), obs, ctrl, str(exc))
        after = ctx.desktop_surface.last_obs
        sess.last_desktop_obs = after
        if after is not None:
            sess.record_hash(after.snapshot_hash)
        _sync_disturbances(ctx, sess)
        return ToolResult(
            text=f"Clicked [{ctrl.n}] '{ctrl.label}' in {obs.app_id}. {res.change_summary} "
                 f"(new hash={res.new_snapshot_hash})",
            sources=[f"desktop:{obs.app_id}"],
            data={"changed": res.changed, "snapshot_hash": res.new_snapshot_hash, "used_foreground": res.used_foreground},
        )

    obs = sess.last_browser_obs
    if obs is None or obs.snapshot_hash != args.snapshot_hash:
        raise StaleSnapshotError("The page changed since you last looked. Call look again.")
    ctrl = _get_ctrl(obs, args.n)
    if mode in ("dry_run", "guide"):
        return _record_non_live(
            sess, mode, tool="click",
            summary=f"Click [{ctrl.n}] '{ctrl.label}' on {obs.url}.",
            detail={"target": "browser", "n": ctrl.n, "label": ctrl.label},
        )
    if ctx.browser_steps is None:
        raise ToolExecutionError("Browser step controller is not connected.")
    after, change = ctx.browser_steps.click(ctrl, args.snapshot_hash, approved=approved)
    sess.last_browser_obs = after
    sess.record_hash(after.snapshot_hash)
    site_name = (sess.current_site or {}).get("name") or "browser"
    return ToolResult(
        text=f"Clicked [{ctrl.n}] '{ctrl.label}'. {change}\n{_format_browser_obs(after)}",
        sources=[f"site:{site_name}"],
        data={"snapshot_hash": after.snapshot_hash, "url": after.url},
    )


def run_type(args: TypeArgs, ctx: ToolContext, *, approved: bool = False) -> ToolResult:
    """Fill a box WITHOUT pressing Enter; resolves `vault:<key>` inside code only."""
    sess = _session(ctx)
    mode = _active_mode(ctx)
    if args.target == "desktop":
        obs = sess.last_desktop_obs
        if obs is None or obs.snapshot_hash != args.snapshot_hash:
            raise StaleSnapshotError("The desktop window changed since you last looked. Call look again.")
        ctrl = _get_ctrl(obs, args.n)
        if mode in ("dry_run", "guide"):
            shown = args.text if args.text.startswith("vault:") else f"({len(args.text)} chars)"
            return _record_non_live(
                sess, mode, tool="type",
                summary=f"Type {shown} into [{ctrl.n}] '{ctrl.label}' in {obs.app_id} (no Enter).",
                detail={"target": "desktop", "n": ctrl.n, "label": ctrl.label},
            )
        if ctx.desktop_surface is None:
            raise ToolExecutionError("Desktop control is not connected.")
        actual, label_shown = _resolve_single_value(args.text, ctx)
        try:
            res = ctx.desktop_surface.fill(
                obs.window_id, ctrl.n, actual, expected_hash=args.snapshot_hash,
                approved=approved, allow_foreground=args.allow_foreground,
            )
        except StaleDesktopSnapshotError as exc:
            raise StaleSnapshotError(str(exc)) from exc
        except BackgroundInputRefusedError as exc:
            _raise_foreground_card("type", args.model_dump(), obs, ctrl, str(exc))
        after = ctx.desktop_surface.last_obs
        sess.last_desktop_obs = after
        if after is not None:
            sess.record_hash(after.snapshot_hash)
        _sync_disturbances(ctx, sess)
        return ToolResult(
            text=f"Typed {label_shown} into [{ctrl.n}] '{ctrl.label}' in {obs.app_id} (no Enter). {res.change_summary} "
                 f"(new hash={res.new_snapshot_hash})",
            sources=[f"desktop:{obs.app_id}"],
            data={"changed": res.changed, "snapshot_hash": res.new_snapshot_hash, "used_foreground": res.used_foreground},
        )

    obs = sess.last_browser_obs
    if obs is None or obs.snapshot_hash != args.snapshot_hash:
        raise StaleSnapshotError("The page changed since you last looked. Call look again.")
    ctrl = _get_ctrl(obs, args.n)
    if mode in ("dry_run", "guide"):
        shown = args.text if args.text.startswith("vault:") else f"({len(args.text)} chars)"
        return _record_non_live(
            sess, mode, tool="type",
            summary=f"Type {shown} into [{ctrl.n}] '{ctrl.label}' on {obs.url} (no Enter).",
            detail={"target": "browser", "n": ctrl.n, "label": ctrl.label},
        )
    if ctx.browser_steps is None:
        raise ToolExecutionError("Browser step controller is not connected.")
    actual, label_shown = _resolve_single_value(args.text, ctx)
    after, change = ctx.browser_steps.type_text(ctrl, actual, args.snapshot_hash, approved=approved)
    sess.last_browser_obs = after
    sess.record_hash(after.snapshot_hash)
    site_name = (sess.current_site or {}).get("name") or "browser"
    return ToolResult(
        text=f"Typed {label_shown} into [{ctrl.n}] '{ctrl.label}' (no Enter). {change} (new hash={after.snapshot_hash})",
        sources=[f"site:{site_name}"],
        data={"snapshot_hash": after.snapshot_hash, "url": after.url},
    )


def run_choose(args: ChooseArgs, ctx: ToolContext, *, approved: bool = False) -> ToolResult:
    sess = _session(ctx)
    mode = _active_mode(ctx)
    if args.target == "desktop":
        obs = sess.last_desktop_obs
        if obs is None or obs.snapshot_hash != args.snapshot_hash:
            raise StaleSnapshotError("The desktop window changed since you last looked. Call look again.")
        ctrl = _get_ctrl(obs, args.n)
        if mode in ("dry_run", "guide"):
            return _record_non_live(
                sess, mode, tool="choose",
                summary=f"Choose '{args.option}' in [{ctrl.n}] '{ctrl.label}' in {obs.app_id}.",
                detail={"target": "desktop", "n": ctrl.n, "option": args.option},
            )
        if ctx.desktop_surface is None:
            raise ToolExecutionError("Desktop control is not connected.")
        try:
            res = ctx.desktop_surface.choose(
                obs.window_id, ctrl.n, args.option, expected_hash=args.snapshot_hash, approved=approved,
            )
        except StaleDesktopSnapshotError as exc:
            raise StaleSnapshotError(str(exc)) from exc
        except BackgroundInputRefusedError as exc:
            _raise_foreground_card("choose", args.model_dump(), obs, ctrl, str(exc))
        after = ctx.desktop_surface.last_obs
        sess.last_desktop_obs = after
        if after is not None:
            sess.record_hash(after.snapshot_hash)
        _sync_disturbances(ctx, sess)
        return ToolResult(
            text=f"Chose '{args.option}' in [{ctrl.n}] '{ctrl.label}'. {res.change_summary} "
                 f"(new hash={res.new_snapshot_hash})",
            sources=[f"desktop:{obs.app_id}"],
            data={"changed": res.changed, "snapshot_hash": res.new_snapshot_hash},
        )

    obs = sess.last_browser_obs
    if obs is None or obs.snapshot_hash != args.snapshot_hash:
        raise StaleSnapshotError("The page changed since you last looked. Call look again.")
    ctrl = _get_ctrl(obs, args.n)
    if mode in ("dry_run", "guide"):
        return _record_non_live(
            sess, mode, tool="choose",
            summary=f"Choose '{args.option}' in [{ctrl.n}] '{ctrl.label}' on {obs.url}.",
            detail={"target": "browser", "n": ctrl.n, "option": args.option},
        )
    if ctx.browser_steps is None:
        raise ToolExecutionError("Browser step controller is not connected.")
    after, change = ctx.browser_steps.choose(ctrl, args.option, args.snapshot_hash, approved=approved)
    sess.last_browser_obs = after
    sess.record_hash(after.snapshot_hash)
    site_name = (sess.current_site or {}).get("name") or "browser"
    return ToolResult(
        text=f"Chose '{args.option}' in [{ctrl.n}] '{ctrl.label}'. {change} (new hash={after.snapshot_hash})",
        sources=[f"site:{site_name}"],
        data={"snapshot_hash": after.snapshot_hash, "url": after.url},
    )


def run_press_key(args: PressKeyArgs, ctx: ToolContext, *, approved: bool = False) -> ToolResult:
    sess = _session(ctx)
    mode = _active_mode(ctx)
    if args.target == "desktop":
        obs = sess.last_desktop_obs
        if obs is None or obs.snapshot_hash != args.snapshot_hash:
            raise StaleSnapshotError("The desktop window changed since you last looked. Call look again.")
        if mode in ("dry_run", "guide"):
            return _record_non_live(
                sess, mode, tool="press_key",
                summary=f"Press '{args.key}' in {obs.app_id}.",
                detail={"target": "desktop", "key": args.key},
            )
        if ctx.desktop_surface is None:
            raise ToolExecutionError("Desktop control is not connected.")
        try:
            res = ctx.desktop_surface.press_key(
                obs.window_id, args.key, expected_hash=args.snapshot_hash,
                approved=approved, allow_foreground=args.allow_foreground, in_form=args.in_form,
            )
        except StaleDesktopSnapshotError as exc:
            raise StaleSnapshotError(str(exc)) from exc
        except BackgroundInputRefusedError as exc:
            pending = dict(args.model_dump())
            pending["allow_foreground"] = True
            raise StepNeedsApprovalError(
                str(exc),
                pending_approval={
                    "tool": "press_key",
                    "args": pending,
                    "diff_summary": f"Bring {obs.title[:60]} to front briefly and press '{args.key}'.",
                    "question": f"{obs.title or obs.app_id} refused background keys. Allow briefly bringing it to the front?",
                },
            ) from exc
        after = ctx.desktop_surface.last_obs
        sess.last_desktop_obs = after
        if after is not None:
            sess.record_hash(after.snapshot_hash)
        _sync_disturbances(ctx, sess)
        return ToolResult(
            text=f"Pressed '{args.key}' in {obs.app_id}. {res.change_summary} (new hash={res.new_snapshot_hash})",
            sources=[f"desktop:{obs.app_id}"],
            data={"changed": res.changed, "snapshot_hash": res.new_snapshot_hash},
        )

    obs = sess.last_browser_obs
    if obs is None or obs.snapshot_hash != args.snapshot_hash:
        raise StaleSnapshotError("The page changed since you last looked. Call look again.")
    if mode in ("dry_run", "guide"):
        return _record_non_live(
            sess, mode, tool="press_key",
            summary=f"Press '{args.key}' on {obs.url}.",
            detail={"target": "browser", "key": args.key},
        )
    if ctx.browser_steps is None:
        raise ToolExecutionError("Browser step controller is not connected.")
    after, change = ctx.browser_steps.press_key(args.key, args.snapshot_hash, approved=approved, in_form=args.in_form)
    sess.last_browser_obs = after
    sess.record_hash(after.snapshot_hash)
    site_name = (sess.current_site or {}).get("name") or "browser"
    return ToolResult(
        text=f"Pressed '{args.key}'. {change} (new hash={after.snapshot_hash})",
        sources=[f"site:{site_name}"],
        data={"snapshot_hash": after.snapshot_hash, "url": after.url},
    )


def run_scroll(args: ScrollArgs, ctx: ToolContext) -> ToolResult:
    sess = _session(ctx)
    if args.target == "desktop":
        if ctx.desktop_surface is None:
            raise ToolExecutionError("Desktop control is not connected.")
        win = args.app or sess.active_desktop_window or ""
        res = ctx.desktop_surface.scroll(win, args.direction)
        after = ctx.desktop_surface.last_obs
        sess.last_desktop_obs = after
        if after is not None:
            sess.active_desktop_window = after.window_id
            sess.record_hash(after.snapshot_hash)
        _sync_disturbances(ctx, sess)
        return ToolResult(
            text=f"Scrolled {args.direction} in desktop window. {res.change_summary} (hash={res.new_snapshot_hash})",
            sources=[f"desktop:{getattr(after, 'app_id', 'desktop')}"],
            data={"snapshot_hash": res.new_snapshot_hash},
        )
    if ctx.browser_steps is None:
        raise ToolExecutionError("Browser step controller is not connected.")
    after, change = ctx.browser_steps.scroll(args.direction)
    sess.last_browser_obs = after
    sess.record_hash(after.snapshot_hash)
    return ToolResult(
        text=f"Scrolled {args.direction}. {change}\n{_format_browser_obs(after)}",
        sources=[f"site:{(sess.current_site or {}).get('name') or 'browser'}"],
        data={"snapshot_hash": after.snapshot_hash},
    )


def run_back(args: BackArgs, ctx: ToolContext) -> ToolResult:
    _ = args
    sess = _session(ctx)
    if ctx.browser_steps is None:
        raise ToolExecutionError("Browser step controller is not connected.")
    after, change = ctx.browser_steps.back()
    sess.last_browser_obs = after
    sess.record_hash(after.snapshot_hash)
    return ToolResult(
        text=f"Went back. {change}\n{_format_browser_obs(after)}",
        sources=[f"site:{(sess.current_site or {}).get('name') or 'browser'}"],
        data={"snapshot_hash": after.snapshot_hash},
    )


def run_switch_tab(args: SwitchTabArgs, ctx: ToolContext) -> ToolResult:
    sess = _session(ctx)
    if ctx.browser_steps is None:
        raise ToolExecutionError("Browser step controller is not connected.")
    obs, msg = ctx.browser_steps.switch_tab(args.direction)
    if obs is None:
        return ToolResult(text=msg, sources=["site:browser"])
    sess.last_browser_obs = obs
    sess.record_hash(obs.snapshot_hash)
    return ToolResult(
        text=f"{msg}\n{_format_browser_obs(obs)}",
        sources=[f"site:{(sess.current_site or {}).get('name') or 'browser'}"],
        data={"snapshot_hash": obs.snapshot_hash, "url": obs.url},
    )


def _call_point_helper(ctx: ToolContext, description: str, png: bytes, context_label: str) -> Any:
    if ctx.point_fn is not None:
        return ctx.point_fn(description, png, context_label)
    base = (getattr(ctx.settings, "vision_base_url", "") or "").strip()
    if not base:
        raise ToolExecutionError("No local vision pointing helper (Fara) is configured in Settings.")
    from secretary.collectors.portal.vision_cua import ask_fara_point

    return ask_fara_point(description, png, context_label=context_label, base_url=base)


def run_point(args: PointArgs, ctx: ToolContext, *, approved: bool = False) -> ToolResult:
    """Use Fara ONLY to point at a spot; fixed code inspects the real element and enforces its tier."""
    sess = _session(ctx)
    mode = _active_mode(ctx)
    is_desktop = args.target == "desktop"

    if is_desktop:
        if ctx.desktop_surface is None:
            raise ToolExecutionError("Desktop reading is not connected.")
        win = args.app or sess.active_desktop_window or ""
        obs = sess.last_desktop_obs if (sess.last_desktop_obs and not args.app) else ctx.desktop_surface.observe(win)
        sess.last_desktop_obs = obs
        sess.active_desktop_window = obs.window_id
        png = ctx.desktop_surface.screenshot(obs.window_id)
        ctx_label = f"{obs.app_id}:{obs.title}"
        src_label = f"desktop:{obs.app_id}"
    else:
        if ctx.browser_steps is None:
            raise ToolExecutionError("Browser step controller is not connected.")
        obs = sess.last_browser_obs or ctx.browser_steps.look()
        sess.last_browser_obs = obs
        png = ctx.browser_steps.screenshot()
        ctx_label = obs.url
        src_label = f"site:{(sess.current_site or {}).get('name') or 'browser'}"

    pt = _call_point_helper(ctx, args.description, png, ctx_label)
    found = bool(getattr(pt, "found", False))
    x = getattr(pt, "x", None)
    y = getattr(pt, "y", None)
    if not found or x is None or y is None:
        sess.point_attempts.append({"target": args.target, "description": args.description, "found": False, "x": None, "y": None})
        return ToolResult(text=f"Could not locate '{args.description}' on screen.", sources=[src_label])

    ix, iy = int(x), int(y)
    real = (
        ctx.desktop_surface.element_at_point(obs.window_id, ix, iy)
        if is_desktop
        else ctx.browser_steps.element_at(ix, iy)
    )
    real_tier = getattr(real, "tier", "T2") if real is not None else "T2"
    real_label = str(getattr(real, "label", "") or "") if real is not None else ""
    real_reason = str(getattr(real, "block_reason", "") or "") if real is not None else "nothing interactive under that point"

    sess.point_attempts.append({
        "target": args.target, "description": args.description, "found": True,
        "x": ix, "y": iy, "real_label": real_label, "real_tier": real_tier,
    })
    sess.last_point_hits[sess.point_key(args.target, obs.snapshot_hash, args.description)] = {
        "x": ix, "y": iy, "label": real_label, "tier": real_tier, "block_reason": real_reason,
    }

    if args.action == "locate":
        if real is None:
            return ToolResult(
                text=f"Pointed at ({ix}, {iy}) for '{args.description}', but no interactive element is there (hash={obs.snapshot_hash}).",
                sources=[src_label],
                data={"x": ix, "y": iy, "tier": "T2", "label": "", "snapshot_hash": obs.snapshot_hash},
            )
        return ToolResult(
            text=f"Located '{real_label}' at ({ix}, {iy}) tier={real_tier} hash={obs.snapshot_hash}.",
            sources=[src_label],
            data={"x": ix, "y": iy, "tier": real_tier, "label": real_label, "snapshot_hash": obs.snapshot_hash},
        )

    if real is None:
        raise ToolExecutionError("Nothing interactive was found under that pointed spot.")
    if real_tier == "T3":
        hint = f"This step is yours: please use '{real_label}' yourself."
        raise PermissionError(f"{real_reason or 'T3 action is blocked.'} {hint}")

    if mode in ("dry_run", "guide"):
        return _record_non_live(
            sess, mode, tool="point",
            summary=f"{args.action.title()} '{real_label}' at ({ix}, {iy}) ({args.description}).",
            detail={"target": args.target, "x": ix, "y": iy, "label": real_label, "tier": real_tier},
        )

    if real_tier == "T2" and not approved:
        pending_args = dict(args.model_dump())
        pending_args["snapshot_hash"] = obs.snapshot_hash
        raise StepNeedsApprovalError(
            real_reason or "Pointed control requires your approval.",
            pending_approval={
                "tool": "point",
                "args": pending_args,
                "diff_summary": f"{args.action.title()} '{real_label}' at ({ix}, {iy}) on {args.target}.",
                "question": real_reason or f"Approve {args.action} on '{real_label}'?",
            },
            tier="T2",
        )

    if is_desktop:
        # element_at_point returns n=0; map back to the matching numbered control in obs.controls.
        ctrl_n = int(getattr(real, "n", 0) or 0)
        matched = None
        if ctrl_n <= 0:
            for c in obs.controls:
                if (real.automation_id and c.automation_id == real.automation_id) or (
                    c.label == real_label and c.control_type == getattr(real, "control_type", "")
                ):
                    ctrl_n = c.n
                    matched = c
                    break
        else:
            matched = next((c for c in obs.controls if c.n == ctrl_n), real)
        if ctrl_n <= 0 or matched is None:
            raise ToolExecutionError("Could not map the pointed desktop element to a numbered control.")
        try:
            if args.action == "type":
                actual, label_shown = _resolve_single_value(args.text, ctx)
                res = ctx.desktop_surface.fill(
                    obs.window_id, ctrl_n, actual, expected_hash=obs.snapshot_hash,
                    approved=approved, allow_foreground=args.allow_foreground,
                )
                msg = f"Typed {label_shown} at ({ix}, {iy}) '{real_label}' (no Enter). {res.change_summary}"
            else:
                res = ctx.desktop_surface.click(
                    obs.window_id, ctrl_n, expected_hash=obs.snapshot_hash,
                    approved=approved, allow_foreground=args.allow_foreground,
                )
                msg = f"Clicked at ({ix}, {iy}) '{real_label}'. {res.change_summary}"
        except StaleDesktopSnapshotError as exc:
            raise StaleSnapshotError(str(exc)) from exc
        except BackgroundInputRefusedError as exc:
            _raise_foreground_card("point", args.model_dump(), obs, matched, str(exc))
        sess.last_desktop_obs = ctx.desktop_surface.last_obs
        _sync_disturbances(ctx, sess)
        return ToolResult(text=msg, sources=[src_label], data={"x": ix, "y": iy, "snapshot_hash": res.new_snapshot_hash})

    if args.action == "type":
        actual, label_shown = _resolve_single_value(args.text, ctx)
        after, change = ctx.browser_steps.fill_at(ix, iy, actual, obs.snapshot_hash, real_label, approved=approved)
        sess.last_browser_obs = after
        sess.record_hash(after.snapshot_hash)
        return ToolResult(
            text=f"Typed {label_shown} at ({ix}, {iy}) '{real_label}' (no Enter). {change} (hash={after.snapshot_hash})",
            sources=[src_label],
            data={"x": ix, "y": iy, "snapshot_hash": after.snapshot_hash},
        )
    after, change = ctx.browser_steps.click_at(ix, iy, obs.snapshot_hash, real_label, approved=approved)
    sess.last_browser_obs = after
    sess.record_hash(after.snapshot_hash)
    return ToolResult(
        text=f"Clicked at ({ix}, {iy}) '{real_label}'. {change} (hash={after.snapshot_hash})",
        sources=[src_label],
        data={"x": ix, "y": iy, "snapshot_hash": after.snapshot_hash},
    )
