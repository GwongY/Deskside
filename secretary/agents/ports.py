"""Concrete port implementations wiring `secretary.agents` into the live pipeline."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, cast
from zoneinfo import ZoneInfo

from secretary.agents.nodes import _iso_day, format_repair_note
from secretary.agents.state import AgentState, ExtractedCandidate, VerificationStatus
from secretary.config import Settings
from secretary.domain import ItemRow, ItemType as GranularItemType
from secretary.llm.client import JsonLLM
from secretary.pipeline.deadlines import same_task
from secretary.pipeline.extract import extract_from_text as _REAL_EXTRACT_FROM_TEXT
from secretary.prefs import Interests
from secretary.safety.allowlist import is_allowed_url
from secretary.store import repo

if TYPE_CHECKING:
    from secretary.pipeline import collect as collect_mod_type

_UNTRUSTED_OPEN_RE = re.compile(r"^<<<UNTRUSTED-[0-9a-f]+\s+source=[^>]+>>>\n?", re.IGNORECASE)
_UNTRUSTED_CLOSE_RE = re.compile(r"\n?<<<END-UNTRUSTED-[0-9a-f]+>>>$", re.IGNORECASE)
_VALID_GRANULAR_TYPES = frozenset({
    "academic_deadline", "admin_action", "schedule_change", "optional_event", "opportunity",
})


def _strip_untrusted_and_headers(wrapped_text: str) -> str:
    """Recover the sanitized title + body text from `make_extract_node`'s wrapped payload."""
    inner = _UNTRUSTED_OPEN_RE.sub("", wrapped_text.strip())
    inner = _UNTRUSTED_CLOSE_RE.sub("", inner).strip()
    if inner.startswith("From: "):
        lines = inner.splitlines()
        if len(lines) >= 2 and lines[1].startswith("Subject: "):
            subject = lines[1][len("Subject: ") :]
            rest = "\n".join(lines[2:]).lstrip("\n")
            return f"{subject}\n\n{rest}".strip()
    return inner


def _fallback_verbatim_quote(clean_text: str) -> str:
    """Return a >=4 char verbatim snippet from `clean_text` for monkeypatched unit-test stubs."""
    for line in clean_text.splitlines():
        s = line.strip()
        if len(s) >= 4:
            return s[:120]
    collapsed = clean_text.strip()
    if len(collapsed) >= 4:
        return collapsed[:120]
    return collapsed


def row_to_candidate(row: ItemRow, tz: ZoneInfo, *, quote: str | None = None) -> ExtractedCandidate | None:
    """Product `ItemRow` -> graph candidate, carrying item_type / is_mandatory / confidence.

    Single implementation shared by the live port and the benchmark extractors.
    """
    title = row.title.strip()
    if len(title) < 2:
        title = (title + " item").strip()
    q = (quote if quote is not None else row.evidence_quote).strip()
    if len(q) < 4:
        return None
    due_iso = row.due_at.astimezone(tz).isoformat() if row.due_at else None
    return ExtractedCandidate(
        type=row.type,  # type: ignore[arg-type]
        title=title[:180],
        course=row.course,
        due_at=due_iso,
        time_known=bool(row.time_known and due_iso is not None),
        weight=row.weight,
        evidence_quote=q[:500],
        suspicious=bool(row.suspicious),
        item_type=row.item_type,
        is_mandatory=bool(row.is_mandatory),
        confidence=max(0.0, min(1.0, float(row.confidence))),
        life_kind=row.life_kind,
    )


class RepairNoteLLM:
    """Wraps a `JsonLLM`: appends the code-generated repair note to the *system* prompt only.

    The user message (the untrusted block) is passed through untouched.
    """

    def __init__(self, inner: JsonLLM, note: str) -> None:
        self._inner = inner
        self._note = note

    def complete_json(self, *, system: str, user: str, **kwargs):
        if self._note:
            system = f"{system}\n\n{self._note}"
        return self._inner.complete_json(system=system, user=user, **kwargs)

    def __getattr__(self, name: str):
        return getattr(self._inner, name)


@dataclass
class PipelinePersonalizationPort:
    """Adapter over `mail_skip_decision` and `triage_skips` for `make_triage_node`."""

    conn: sqlite3.Connection
    llm: JsonLLM
    settings: Settings
    row: sqlite3.Row
    interests: Interests
    muted: frozenset[str] | set[str]
    profile: dict[str, str]
    now: datetime
    filtered_reason: str | None = None
    triaged_out: bool = False
    filtered_detail: str | None = None  # the model's triage reason (untrusted), stored as a quote only
    lessons: list = field(default_factory=list)  # approved LessonExample rows, loaded once per ingest
    owner_kind: str = "student"

    def score_relevance(self, text: str, sender: str) -> tuple[float, float]:
        from secretary.pipeline import collect as collect_mod
        from secretary.store import repo as repo_mod

        if repo_mod.has_high_mail_warning(self.conn, int(self.row["id"])):
            return 1.0, 1.0

        skip, reason = collect_mod.mail_skip_decision(
            self.row, self.interests, self.muted, use_model=self.settings.llm_triage
        )
        if reason == collect_mod.MODEL:
            skipped, detail = collect_mod.triage_outcome(
                self.conn, self.llm, self.row, self.interests, self.profile, now=self.now,
                lessons=self.lessons, owner_kind=self.owner_kind,
            )
            if skipped:
                self.filtered_reason = collect_mod.TRIAGE_REASON
                self.filtered_detail = detail
                self.triaged_out = True
                return 0.0, 0.0
            return 1.0, 1.0
        if skip:
            self.filtered_reason = reason
            if reason.startswith("offline:"):
                self.filtered_detail = "Not read by the AI yet"
            return 0.0, 0.0
        return 1.0, 1.0


@dataclass
class PipelineExtractorPort:
    """Adapter over `pipeline.collect.extract_from_text` preserving full `ItemRow` metadata."""

    llm: JsonLLM
    settings: Settings
    row: sqlite3.Row
    received: datetime
    now: datetime
    items_by_key: dict[tuple[str, str, str | None], ItemRow] = field(default_factory=dict)
    # (type, title) -> ItemRow, for when a repair pass changed the date; None = title seen on two items
    items_by_title: dict[tuple[str, str], ItemRow | None] = field(default_factory=dict)
    dropped: int = 0
    lessons: list = field(default_factory=list)  # approved LessonExample rows (type examples go into the user message)
    owner_kind: str = "student"

    def extract(self, wrapped_untrusted_text: str, sent_at: str,
                repair_feedback: list[dict[str, str]] | None = None) -> list[ExtractedCandidate]:
        """`repair_feedback` is code-generated error codes only; it reaches the model as a system-prompt
        note, never inside (or appended to) the untrusted mail block."""
        from secretary.pipeline import collect as collect_mod

        clean_text = _strip_untrusted_and_headers(wrapped_untrusted_text)
        extract_fn = collect_mod.extract_from_text
        using_stub = extract_fn is not _REAL_EXTRACT_FROM_TEXT
        source = f"{self.row['kind']}:{self.row['name']}"
        llm = RepairNoteLLM(self.llm, format_repair_note(repair_feedback or []))

        extra: dict[str, object] = {}
        if self.lessons:
            extra["lessons"] = self.lessons
        if not using_stub:
            extra["owner_kind"] = self.owner_kind
        items, dropped = extract_fn(
            llm,
            text=clean_text,
            source=source,
            received=self.received,
            now=self.now,
            tz=self.settings.tz,
            chunk_tokens=self.settings.chunk_tokens,
            **extra,
        )
        if repair_feedback:
            # Repair pass: the graph keeps the valid first-pass items, so keep their ItemRow metadata too.
            self.dropped += dropped
        else:
            self.dropped = dropped
            self.items_by_key.clear()
            self.items_by_title.clear()

        candidates: list[ExtractedCandidate] = []
        this_pass: dict[tuple[str, str], ItemRow | None] = {}
        for item in items:
            quote = item.evidence_quote.strip()
            if using_stub and (len(quote) < 4 or quote not in clean_text):
                quote = _fallback_verbatim_quote(clean_text)

            cand = row_to_candidate(item, self.settings.tz, quote=quote)
            if cand is None:
                continue
            title_norm = cand.title.lower().strip()
            self.items_by_key[(cand.type, title_norm, _iso_day(cand.due_at))] = item
            tkey = (cand.type, title_norm)
            # two items in one pass share this title: the title alone cannot say which one is meant
            this_pass[tkey] = item if tkey not in this_pass else None
            candidates.append(cand)
        # the latest pass wins for its titles (a repair pass re-reads the whole message)
        self.items_by_title.update(this_pass)
        return candidates


@dataclass
class SqliteLmsLookupPort:
    """Checks Canvas/Blackboard/Moodle/ICS items in SQLite for corroboration or conflict."""

    conn: sqlite3.Connection
    tz: ZoneInfo

    def find_matching_lms_deadline(self, course: str, title: str) -> tuple[int, str | None] | None:
        rows = self.conn.execute(
            """SELECT i.id, i.title, i.course, i.due_at
               FROM item i
               JOIN raw_item r ON r.id = i.raw_item_id
               JOIN source s ON s.id = r.source_id
               WHERE i.status = 'active'
                 AND i.suspicious = 0
                 AND s.kind IN ('canvas', 'blackboard', 'moodle', 'ics')
                 AND i.type IN ('deadline', 'event')
                 AND i.due_at IS NOT NULL
                 AND UPPER(i.course) = UPPER(?)
               ORDER BY i.id DESC""",
            (course.strip(),),
        ).fetchall()
        for row in rows:
            if not same_task(title, course, row["title"], row["course"]):
                continue
            due_iso = row["due_at"]
            if due_iso:
                try:
                    due_iso = datetime.fromisoformat(due_iso).astimezone(self.tz).isoformat()
                except ValueError:
                    pass
            return int(row["id"]), due_iso
        return None


class AllowlistAdapter:
    """Wraps `secretary.safety.allowlist.is_allowed_url`."""

    def is_allowed(self, url: str) -> bool:
        return is_allowed_url(url)


def _granular_item_type(raw: str | None, fallback_db_type: str) -> GranularItemType:
    if raw in _VALID_GRANULAR_TYPES:
        return cast(GranularItemType, raw)
    if fallback_db_type == "opportunity":
        return "opportunity"
    if fallback_db_type == "event":
        return "optional_event"
    if fallback_db_type == "announcement":
        return "admin_action"
    return "academic_deadline"


@dataclass
class PipelineCommitPort:
    """Atomic SQLite commit port for filtered or extracted/verified items and T2 actions."""

    conn: sqlite3.Connection
    settings: Settings
    now: datetime
    personalization: PipelinePersonalizationPort
    extractor: PipelineExtractorPort
    stats: dict[str, int]

    def commit_run(self, state: AgentState) -> None:
        from secretary.pipeline import collect as collect_mod

        if state.filtered_reason:
            reason = self.personalization.filtered_reason or state.filtered_reason
            detail = (self.personalization.filtered_detail
                      if (self.personalization.triaged_out or reason.startswith("offline:")) else None)
            collect_mod.repo.mark_filtered(
                self.conn, state.doc.raw_item_id, reason, detail=detail)
            self.stats["filtered"] += 1
            if self.personalization.triaged_out:
                self.stats["triaged_out"] += 1
            return

        inserted_count = 0
        moved_count = 0
        conflicts: list[dict[str, object]] = []
        vault_bills: list[ItemRow] = []
        try:
            for verified in state.verified_items:
                cand = verified.candidate
                title_norm = cand.title.lower().strip()
                orig = self.extractor.items_by_key.get((cand.type, title_norm, _iso_day(cand.due_at)))
                if orig is None:  # the repair pass changed or cleared the date
                    orig = self.extractor.items_by_title.get((cand.type, title_norm))
                db_type = "announcement" if cand.type == "suspicious" else cand.type
                is_susp = bool(
                    cand.suspicious or verified.status == VerificationStatus.QUARANTINED_SUSPICIOUS
                )
                # Scam / high-warning mail never becomes a bill, renewal, or appointment.
                has_scam_warn = bool(collect_mod.repo.has_high_mail_warning(self.conn, state.doc.raw_item_id))
                eff_life_kind = "none" if (is_susp or has_scam_warn) else cand.life_kind
                # the verified candidate's date wins (verify may have repaired or cleared it)
                parsed_due = datetime.fromisoformat(cand.due_at) if cand.due_at else None
                local_due = parsed_due.astimezone(self.settings.tz) if parsed_due else None
                time_known = bool(cand.time_known and parsed_due is not None)
                due_date_str = local_due.strftime("%Y-%m-%d") if local_due else None
                due_time_str = local_due.strftime("%H:%M") if (local_due and time_known) else None
                if orig is not None:
                    item_row = replace(
                        orig, type=db_type if orig.type == "suspicious" else orig.type,
                        due_at=parsed_due, time_known=time_known, due_date=due_date_str,
                        due_time=due_time_str, suspicious=is_susp,
                        life_kind="none" if (is_susp or has_scam_warn) else orig.life_kind,
                    )
                else:
                    item_row = ItemRow(
                        type=db_type,
                        title=cand.title,
                        evidence_quote=cand.evidence_quote,
                        course=cand.course,
                        due_at=parsed_due,
                        time_known=time_known,
                        weight=cand.weight,
                        confidence=cand.confidence,
                        suspicious=is_susp,
                        item_type=_granular_item_type(cand.item_type, db_type),
                        is_mandatory=cand.is_mandatory,
                        due_date=due_date_str,
                        due_time=due_time_str,
                        life_kind=eff_life_kind,
                    )
                if (item_row.life_kind == "bill" and not item_row.suspicious and not has_scam_warn
                        and item_row.due_date):
                    from secretary.pipeline import bills as bills_mod

                    if item_row.bill_payee:
                        item_row = replace(item_row, title=bills_mod.format_bill_title(item_row.bill_payee))
                    else:
                        item_row = replace(
                            item_row,
                            title=bills_mod.format_bill_title(bills_mod.extract_payee_from_title(item_row.title)),
                        )
                    dup_id = bills_mod.find_duplicate_bill(
                        self.conn,
                        payee=item_row.bill_payee or bills_mod.extract_payee_from_title(item_row.title),
                        title=item_row.title,
                        due_date=item_row.due_date,
                        evidence_quote=item_row.evidence_quote,
                        llm=getattr(self.extractor, "llm", None),
                    )
                    if dup_id is not None:
                        if item_row.bill_amount is not None or item_row.bill_payee:
                            vault_bills.append(item_row)
                        continue
                item_id = collect_mod.repo.insert_item(
                    self.conn, state.doc.raw_item_id, item_row, now=self.now, commit=False
                )
                if (item_row.life_kind == "bill" and not item_row.suspicious and item_row.due_date
                        and (item_row.bill_amount is not None or item_row.bill_payee)):
                    vault_bills.append(item_row)
                inserted_count += 1
                if verified.status == VerificationStatus.CONFLICT_WITH_LMS:
                    conflicts.append(
                        {
                            "raw_item_id": state.doc.raw_item_id,
                            "item_id": item_id,
                            "corroborating_item_id": verified.corroborating_item_id,
                            "course": cand.course,
                        }
                    )
                if collect_mod.record_move_if_any(
                    self.conn,
                    raw_item_id=state.doc.raw_item_id,
                    new_item_id=item_id,
                    item=item_row,
                    now=self.now,
                ):
                    moved_count += 1

            collect_mod.repo.mark_extracted(self.conn, state.doc.raw_item_id, now=self.now, commit=False)
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

        if vault_bills and not collect_mod.repo.has_high_mail_warning(self.conn, state.doc.raw_item_id):  # a scam's "bill" is no bill
            self._store_bills_in_vault(state, vault_bills)

        for conflict in conflicts:
            collect_mod.repo.audit(
                self.conn, "verifier_critic", "conflict_with_lms", conflict, now=self.now
            )

        if state.proposed_actions:
            existing_pending = {
                (a["kind"], a["payload"].get("url"))
                for a in collect_mod.repo.list_actions(self.conn, decision="pending")
            }
            for action in state.proposed_actions:
                action_key = (action.kind, action.payload.get("url"))
                if action_key in existing_pending:
                    continue
                existing_pending.add(action_key)
                collect_mod.repo.create_action(
                    self.conn, kind=action.kind, payload=action.payload, proposed_at=self.now
                )

        self.stats["extracted"] += 1
        self.stats["items"] += inserted_count
        self.stats["dropped"] += self.extractor.dropped
        self.stats["moved"] += moved_count

    def _store_bills_in_vault(self, state: AgentState, vault_bills: list[ItemRow]) -> None:
        """Store extracted bill amounts in the isolated finance vault, never in the item table."""
        try:
            from secretary.collectors import finance_drop
            from secretary.domain import BillDue
            from secretary.store import finance_db

            acct = finance_drop.detect_account(state.doc.body_text)
            bills: list[BillDue] = []
            for it in vault_bills:
                if not it.due_date:
                    continue
                biller = (it.bill_payee or it.title).strip()[:120]
                if it.bill_currency and it.bill_currency != "HKD" and f"({it.bill_currency})" not in biller:
                    biller = f"{biller} ({it.bill_currency})"[:120]
                bills.append(BillDue(
                    biller=biller,
                    amount_hkd=it.bill_amount,
                    due_date=it.due_date,
                    account_masked=acct,
                    evidence_quote=(it.evidence_quote or it.title)[:500],
                ))
            if not bills:
                return
            fconn = finance_db.connect()
            try:
                finance_db.add_bills(fconn, state.doc.content_hash, bills)
            finally:
                fconn.close()
        except Exception:  # noqa: BLE001 - finance vault errors must never break mail collection
            pass


@dataclass
class SqliteAuditPort:
    """Writes privacy-safe `AgentGraph` transition events to SQLite `audit` and `audit_chain`."""

    conn: sqlite3.Connection
    now: datetime
    model_id: str = ""

    def write_audit(self, actor: str, event: str, detail: str) -> None:
        try:
            parsed = json.loads(detail)
            if not isinstance(parsed, dict):
                parsed = {"detail": parsed}
        except Exception:
            parsed = {"detail": str(detail)}
        repo.audit(self.conn, actor, event, parsed, now=self.now)

    def write_chain_entry(
        self,
        *,
        run_id: str,
        node_name: str,
        tier: str,
        latency_ms: int,
        status: str,
        error_type: str | None = None,
    ) -> str:
        return repo.append_audit_chain(
            self.conn,
            run_id=run_id,
            node_name=node_name,
            tier=tier,
            model_id=self.model_id,
            latency_ms=latency_ms,
            status=status,
            error_type=error_type,
            now=self.now,
        )


@dataclass
class SqliteDeadLetterPort:
    """Records dead-lettered graph runs without leaking exception message bodies."""

    conn: sqlite3.Connection
    now: datetime

    def record_dead_letter(self, raw_item_id: int, stage: str, error_type: str, run_id: str) -> None:
        repo.audit(
            self.conn,
            "agent_graph",
            "dead_letter",
            {
                "raw_item_id": raw_item_id,
                "stage": stage,
                "error_type": error_type,
                "run_id": run_id,
            },
            now=self.now,
        )
        if stage in ("extract", "commit"):
            repo.audit(
                self.conn,
                "collector",
                "extract_error",
                {"raw_item_id": raw_item_id, "error": error_type},
                now=self.now,
            )
