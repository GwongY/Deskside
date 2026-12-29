"""The owner's own records: private vault, form fill, explanations, corrections, conflicts, reminders and watches.

A part of `UnifiedChatService` (chat/service.py), which holds the shared state these methods use.
"""
from __future__ import annotations

import base64
import hashlib
import re
import secrets
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from secretary import corrections, explain, undo, watch as watch_mod
from secretary.bot import commands, messages
from secretary.chat import profile_edit
from secretary.chat.agui_stream import IntentExecutionResult
from secretary.chat.intents import (
    AddReminderIntent, AskNotesIntent, CorrectionIntent, ExplainDecisionIntent, IntentUnion,
    ResolveConflictIntent, RunPortalGoalIntent, SavePersonalDetailIntent, StudyBlockStatusIntent,
    UpdateProfileIntent, WatchSiteIntent, detect_portal_goal,
)
from secretary.chat.local_answers import reminder_due
from secretary.chat.portal_answers import _portal_reply
from secretary.chat.routing import _DETAILS_CHANGED, _VAULT_CLOSED, resolve_conflict_group, resolve_item_id
from secretary.collectors import notes_cortex
from secretary.collectors.cdp import connect_cdp, quiet_tab
from secretary.collectors.portal.browser_surface import PlaywrightBrowserSurface
from secretary.collectors.portal.links import danger_words_from
from secretary.domain import ItemRow
from secretary.email_address import is_plain_address
from secretary.pipeline import deadlines, form_fill, notes_answer, reminders, study_flow
from secretary.pipeline.opportunities import rescore_all
from secretary.safety import outbound_preview, personal_detail, phishing
from secretary.safety.allowlist import is_site_url_allowed
from secretary.safety.approval_token import ApprovalBroker
from secretary.store import finance_db, repo
from secretary.store.db import connect


class RecordsMixin:
    # -- sensitive personal details (docs/FORM_FILL_SPEC.md section 3) --

    def open_vault(self) -> Any:
        """The private vault (data/finance.db), or None when this server must not hold personal
        details (public sandbox) or the file cannot be opened."""
        if not self.allow_network:  # False only in the public judge sandbox
            return None
        try:
            return finance_db.connect(self.settings.finance_db_path)
        except Exception:  # noqa: BLE001 - never surface paths or key errors
            return None

    def _save_personal_detail(self, conn: sqlite3.Connection, intent: SavePersonalDetailIntent,
                              now: datetime) -> str:
        """Save one detail the owner typed. The reply and the audit row hold the key and a masked
        value only; an invalid value gets a fixed sentence that does not repeat it."""
        vault = self.open_vault()
        if vault is None:
            return "Personal details are off in the public sandbox." if not self.allow_network else _VAULT_CLOSED
        try:
            masked = finance_db.set_personal_detail(vault, intent.key, intent.value, now)
        except personal_detail.PersonalDetailError as exc:
            return str(exc)
        finally:
            vault.close()
        repo.audit(conn, "owner", "personal_detail", {"key": intent.key}, now=now)
        title = personal_detail.TITLES.get(intent.key, intent.key).lower()
        msg = (f"Saved your {title} as {masked}. It stays in the private vault on this PC; "
               "only the masked form is ever shown.")
        if intent.extra:
            msg += " I took the first detail only; send the others one at a time."
        return msg

    def personal_details_view(self) -> list[dict[str, Any]]:
        """Every key with its masked value (or None). Safe for an API response."""
        vault = self.open_vault()
        saved: dict[str, dict[str, str]] = {}
        if vault is not None:
            try:
                saved = finance_db.masked_personal_details(vault)
            finally:
                vault.close()
        return [{"key": k, "label": personal_detail.TITLES[k], "hint": personal_detail.HINTS[k],
                 "saved": k in saved, "masked": saved[k]["masked"] if k in saved else None,
                 "updated_at": saved[k]["updated_at"] if k in saved else None}
                for k in personal_detail.KEYS]

    def set_personal_detail_value(self, key: str, value: str) -> str:
        """Save from Settings. Returns the masked value; raises PersonalDetailError (fixed text)."""
        vault = self.open_vault()
        if vault is None:
            raise personal_detail.PersonalDetailError(_VAULT_CLOSED)
        now = self._now()
        try:
            masked = finance_db.set_personal_detail(vault, key, value, now)
        finally:
            vault.close()
        conn = connect(self.db_path)
        try:
            repo.audit(conn, "owner", "personal_detail", {"key": key}, now=now)
        finally:
            conn.close()
        return masked

    def delete_personal_detail_value(self, key: str) -> bool:
        vault = self.open_vault()
        if vault is None:
            return False
        now = self._now()
        try:
            gone = finance_db.delete_personal_detail(vault, key)
        finally:
            vault.close()
        if gone:
            conn = connect(self.db_path)
            try:
                repo.audit(conn, "owner", "personal_detail_delete", {"key": key}, now=now)
            finally:
                conn.close()
        return gone

    # -- fill an uploaded PDF form (docs/FORM_FILL_SPEC.md sections 1, 2 and 4) --

    def _form_values(self, conn: sqlite3.Connection) -> dict[str, str]:
        """RAW values by key: the profile table plus the vault. In-process only; callers must never
        return, log or prompt with this dict."""
        profile = repo.get_profile(conn)
        values = {k: str(profile[k]).strip() for k in form_fill.PLAIN_KEYS if str(profile.get(k) or "").strip()}
        vault = self.open_vault()
        if vault is not None:
            try:
                values.update({k: v for k, v in finance_db.get_personal_details(vault).items() if v.strip()})
            except Exception:  # noqa: BLE001 - the sensitive boxes simply stay blank
                pass
            finally:
                vault.close()
        return values

    def stage_form_upload(self, data: bytes, filename: str, broker: ApprovalBroker) -> dict[str, Any]:
        """Analyse an uploaded PDF and, when something can be filled, stage one signed T2 card.

        Raises ValueError (an owner-facing reason) for a file that must be refused. The result holds
        labels and masked values only; the PDF is stored blank and the filled copy is never stored."""
        now = self._now()
        name = form_fill.sanitize_upload_name(filename)
        analysis = form_fill.analyse_pdf(data)
        if analysis.suspicious:
            return {"ok": False, "reason": "suspicious", "message": form_fill.SUSPICIOUS_LINE, "card": None}
        if not analysis.fillable:
            return {"ok": True, "reason": "no_fields", "message": form_fill.checklist_text(analysis),
                    "checklist": analysis.checklist, "secret_warning": bool(analysis.secret_labels), "card": None}
        conn = connect(self.db_path)
        try:
            repo.purge_form_uploads(conn, now=now)
            values = self._form_values(conn)
            plan = form_fill.build_plan(analysis, form_fill.map_fields(analysis, self.llm), values)
            summary = form_fill.public_summary(analysis, plan)
            if not plan.items:
                msg = (f"This form has {analysis.total_fields} fields, but I have none of your saved details "
                       "that fit them. Add them in Settings, Personal details, or tell me in chat "
                       "(for example \"my name is ...\").")
                if plan.blank:
                    msg += "\nLeft blank (you fill these): " + ", ".join(plan.blank[:25])
                if analysis.secret_labels:
                    msg += "\n" + form_fill.SECRET_WARNING
                return {"ok": True, "reason": "nothing_to_fill", "message": msg, "card": None, "summary": summary}
            sha = hashlib.sha256(data).hexdigest()
            form_id = repo.insert_form_upload(conn, sha256=sha, filename=name, pdf=data, now=now)
            proposal = broker.propose(
                action_type="fill_form", target=str(form_id),
                arguments={"sha256": sha, "plan": plan.args(), "values_hash": form_fill.values_hash(plan.items)},
                diff_summary=form_fill.card_text(analysis, plan, model_used=self.llm is not None))
            shown = [(i.label, i.display) for i in plan.items]
            prev = outbound_preview.preview("fill_form", proposal.arguments, self.settings, fields=shown)
            return {
                "ok": True, "reason": "staged", "form_id": form_id, "summary": summary,
                "message": "I staged this form for your approval. Review the card and click Approve to continue.",
                "card": {"tier": "T2", "token_id": proposal.token_id, "signature": proposal.signature,
                         "action_type": proposal.action_type, "target": proposal.target,
                         "arguments": proposal.arguments, "diff_summary": proposal.diff_summary,
                         "preview": prev,
                         "expires_at": proposal.expires_at, "require_diff_ack": proposal.require_diff_ack},
            }
        finally:
            conn.close()

    def _execute_fill_form(self, conn: sqlite3.Connection, tid: int, arguments: dict[str, Any],
                           now: datetime) -> dict[str, Any]:
        """Runs only after a verified, single-use approval. Re-checks the upload, the form and the
        stored details, writes the copy in memory and returns it; it is never stored."""
        def refuse(msg: str) -> dict[str, Any]:
            return {"ok": False, "form_id": tid, "message": msg}

        row = repo.get_form_upload(conn, tid)
        if row is None:
            return refuse("I no longer have that form. Upload it again.")
        if row["sha256"] != arguments.get("sha256"):
            return refuse("The approval does not match this form. Upload it again.")
        if row["status"] != "analysed":
            return refuse("That form was already filled or has expired. Upload it again.")
        if datetime.fromisoformat(row["uploaded_at"]) < now - timedelta(days=repo.FORM_UPLOAD_KEEP_DAYS):
            repo.claim_form_upload(conn, tid, from_status="analysed", to_status="expired")
            return refuse("That upload has expired. Upload it again.")
        pdf = bytes(row["pdf"])
        if hashlib.sha256(pdf).hexdigest() != row["sha256"]:
            return refuse("The stored form no longer matches. Upload it again.")
        try:
            analysis = form_fill.analyse_pdf(pdf)
        except ValueError as exc:
            return refuse(str(exc))
        if analysis.suspicious or not analysis.fillable:
            return refuse("This form can't be filled safely. Nothing was written.")

        by_name = {f.field_name: f for f in analysis.fields}
        values = self._form_values(conn)
        items: list[form_fill.PlanItem] = []
        for entry in arguments.get("plan") or []:
            if not (isinstance(entry, (list, tuple)) and len(entry) == 2):
                return refuse("The approval does not match this form. Upload it again.")
            fname, key = str(entry[0]), str(entry[1])
            ff = by_name.get(fname)
            if ff is None or ff.secret or key not in form_fill.ALLOWED_KEYS:
                return refuse("The approval does not match this form. Upload it again.")
            stored = (values.get(key) or "").strip()
            written = form_fill.format_value(key, stored, ff) if stored else None
            if written is None:
                return refuse(_DETAILS_CHANGED)
            items.append(form_fill.PlanItem(field_name=fname, label=ff.label, key=key, value=written))
        if not items or form_fill.values_hash(items) != arguments.get("values_hash"):
            return refuse(_DETAILS_CHANGED)

        try:
            filled = form_fill.fill_pdf(pdf, {i.field_name: i.value for i in items})
        except Exception:  # noqa: BLE001 - never echo library errors
            return refuse("I could not write into that PDF. Nothing was changed.")
        if not repo.claim_form_upload(conn, tid, from_status="analysed", to_status="filled"):
            return refuse("That form was already filled. Upload it again.")
        token_id = str(arguments.get("approval_token_id") or "")
        action_id = repo.create_action(conn, kind="fill_form", payload={
            "form_id": tid, "sha256": row["sha256"], "approval_token_id": token_id,
            "fields": [{"field": i.field_name, "key": i.key} for i in items],  # names and keys, never values
        }, proposed_at=now)
        repo.decide_action(conn, action_id, "approved", decided_at=now, result=f"filled {len(items)} fields")
        repo.append_audit_chain(conn, run_id=token_id or f"action-{action_id}", node_name="fill_form", tier="T2",
                                status="ok", now=now)
        return {"ok": True, "form_id": tid, "action_id": action_id, "filled_count": len(items),
                "filename": form_fill.output_filename(row["filename"]),
                "pdf_base64": base64.b64encode(filled).decode("ascii"),
                "message": form_fill.FILLED_MESSAGE}

    def _explain_decision(self, conn: sqlite3.Connection, intent: ExplainDecisionIntent,
                          now: datetime) -> IntentExecutionResult:
        """T0: why the agent decided what it did, from stored facts (secretary/explain.py, no model).
        Titles and quotes are untrusted: `message` is for the page (textContent); `discord_message` is defanged;
        `minimal_message` names the rule only (Discord minimal detail)."""
        lang = intent.reply_language
        cands = explain.find_candidates(conn, intent.title_hint, intent.item_id, aspect=intent.aspect)
        zh = lang == "zh-HK"
        if not cands:
            text = explain.not_found_text(lang)
            return self._explain_result(text, text, text)
        if len(cands) > 1:
            head = "我搵到幾個，你指邊個？" if zh else "I found several. Which one do you mean?"
            def line(c: explain.Candidate, safe: bool) -> str:
                label = ("skipped mail" if c[0] == "skipped_mail" else "item") + f" #{c[1]}"
                title = phishing.defang_text(c[2]) if safe else c[2]
                return f"- {label}: “{title}”"
            tail = ("講「點解 skip 咗 #編號」就得。" if zh else 'Say for example "why did you skip #' + str(cands[0][1]) + '".')
            minimal = ("有幾個符合，請打開桌面版揀。" if zh else "Several match. Open the desktop app to choose.")
            return self._explain_result("\n".join([head, *(line(c, False) for c in cands), tail]),
                                        "\n".join([head, *(line(c, True) for c in cands), tail]), minimal)
        e = explain.explain_candidate(conn, cands[0], now=now, tz=self.settings.tz, aspect=intent.aspect)
        if e.target_kind == "not_found" or e.target_id is None:
            text = explain.not_found_text(lang)
            return self._explain_result(text, text, text)
        explain.remember(conn, e.target_kind, e.target_id, now=now)
        return self._explain_result(explain.explanation_text(e, lang=lang, hint=True),
                                    explain.explanation_text(e, lang=lang, safe=True, hint=True),
                                    explain.explanation_text(e, lang=lang, minimal=True))

    def _correct(self, conn: sqlite3.Connection, intent: CorrectionIntent, now: datetime) -> IntentExecutionResult:
        """T1: one correction about one message (secretary/corrections.py). If it makes a lesson worth asking about,
        `offer` carries it and the AG-UI router signs a card; nothing is saved until the owner approves that card."""
        out = corrections.apply(conn, intent, now=now, own=corrections.own_addresses(self.settings, conn))
        offer = None
        if out.offer is not None and out.correction_id is not None:
            lang = intent.reply_language
            offer = {"correction_id": out.correction_id, "arguments": out.offer.args(),
                     "question": out.offer.question(lang), "diff_summary": out.offer.diff_summary(lang)}
        return IntentExecutionResult(
            summary_text=out.message, card_tool_name="render_status_pill",
            card_payload={"action": "correction", "message": out.message, "discord_message": out.discord_message,
                          "minimal_message": out.minimal_message, "correction_id": out.correction_id},
            offer=offer)

    @staticmethod
    def _explain_result(message: str, discord_message: str, minimal_message: str) -> IntentExecutionResult:
        return IntentExecutionResult(summary_text=message, card_tool_name="render_status_pill",
                                     card_payload={"action": "explain", "message": message,
                                                   "discord_message": discord_message,
                                                   "minimal_message": minimal_message})

    def _lead_item(self, conn: sqlite3.Connection, title_hint: str | None) -> int | None:
        """The item a "why is this due ...?" question is about. If several sources disagree about the
        task, the one the agent trusts most (highest authority, then lowest id): the card lists the rest."""
        group = resolve_conflict_group(conn, None, title_hint)
        if group:
            return min(group, key=lambda i: (-(repo.item_provenance(conn, i) or {"authority": 0})["authority"], i))
        return resolve_item_id(conn, None, title_hint)

    def _resolve_conflict(self, conn: sqlite3.Connection, intent: ResolveConflictIntent, now: datetime) -> str:
        """T1. Keep one of the ids that really conflict; the rest become done (never deleted)."""
        tz = self.settings.tz
        base = resolve_conflict_group(conn, intent.item_id, intent.title_hint)
        if not base:
            return "Which deadline do you mean? Give its #number, or its course code and title."
        ids = set(base)
        for i in base:
            ids |= {c.other_item_id for c in deadlines.find_conflicts(conn, i, tz=tz)}
        if len(ids) < 2:
            return "No sources disagree about that item, so there is nothing to choose."
        keep: int | None = None
        if intent.keep_item_id and str(intent.keep_item_id).strip().lstrip("#").isdigit():
            keep = int(str(intent.keep_item_id).strip().lstrip("#"))
            if keep not in ids:
                return "That is not one of the items whose dates disagree. Say \"why\" to see them."
        elif intent.keep_source:
            matches = [i for i in sorted(ids)
                       if (repo.item_provenance(conn, i) or {}).get("source_group") == intent.keep_source]
            if len(matches) != 1:
                return ("I could not tell which date you mean from that. Say \"why\" to see both, "
                        "then \"use #<number>\".")
            keep = matches[0]
        if keep is None:
            return "Which date should I keep? Say \"use the email date\", or \"use #<number>\"."
        return commands.cmd_resolve_conflict(conn, keep, keep, now=now, tz=tz)

    def _resolve_watch(self, parts: dict[str, Any], lang: str) -> IntentUnion | None:
        """The site of "watch <site> for <goal>", found the same way as "open <site> and <goal>" (the owner's Sites,
        PolyU portals by name, or an address he typed). None when it names no site of his."""
        site, goal = parts["site"], parts["goal"]
        found = detect_portal_goal(f"open {site} and find {goal}")
        if found is None:
            found = self._named_site_goal(f"open {site} and find {goal}", lang)
        if found is None:
            return None
        if not isinstance(found, RunPortalGoalIntent):
            return found  # "eStudent is not in your Sites yet": the same answer as a one-off read
        from secretary.collectors import sites as site_profiles

        name = site
        conn = connect(self.db_path)
        try:
            host = site_profiles.host_of(found.url)
            for x in repo.list_sites(conn):
                if x.enabled and site_profiles.host_of(x.start_url) == host:
                    name = x.name
                    break
        finally:
            conn.close()
        return WatchSiteIntent(url=found.url, site_name=name[:60], goal=goal[:300],
                               every_min=watch_mod.clamp_every(parts.get("every")),
                               days=watch_mod.clamp_days(parts.get("days")),
                               reply_language="zh-HK" if lang == "zh-HK" else "en")

    def watch_read(self, w: Any) -> str:
        """One scheduled check of a watch: open its page in Agent Chrome, read with the usual limits, close the tab.
        A step that needs a card ends the run (no card is made: nobody is there to approve it)."""
        if not self.allow_network:
            return "Live browser reads are off here."
        now = self._now()
        conn = connect(self.db_path)
        try:
            allowed_hosts = self._portal_hosts(conn, now)
        finally:
            conn.close()
        if not is_site_url_allowed(w.start_url, allowed_hosts):
            return "This site is no longer in your Sites, so I did not open it."
        extra_danger = danger_words_from(self.settings.portal_danger_words)
        with connect_cdp(self.settings.chrome_cdp_url) as browser:
            ctx = browser.contexts[0] if browser.contexts else browser.new_context()
            page = quiet_tab(ctx)
            try:
                surface = PlaywrightBrowserSurface(page, allowed_hosts=allowed_hosts, extra_danger=extra_danger,
                                                   sso_auto=bool(getattr(self.settings, "polyu_sso_auto", True)))
                surface.goto(w.start_url)
                res = self._drive_portal(page, surface, w.goal, allowed_hosts, max_steps=12)
            finally:
                try:
                    page.close()
                except Exception:  # noqa: BLE001
                    pass
        if res.status == "signed_out":
            return "You are signed out of this site, so I could not check. Sign in once in Agent Chrome."
        return _portal_reply(res, zh=False, card=False)

    def _add_reminder(self, conn: sqlite3.Connection, intent: AddReminderIntent, now: datetime) -> str:
        """Store the owner's own reminder as a deadline (source "You"), so the digest, alerts and Discord show it."""
        zh = intent.reply_language == "zh-HK"
        due, time_known = reminder_due(intent.when_text, now=now, tz=self.settings.tz)
        if due is None:
            return ("我睇唔明幾時。講個日子，例如「提醒我 2027-03-01 續護照」。" if zh else
                    "I couldn't tell which day. Say it with a date, like \"remind me to renew my passport on "
                    "1 March 2027\" or \"remind me on Friday to pay the rent\".")
        if due.astimezone(self.settings.tz).date() < now.astimezone(self.settings.tz).date():
            return "嗰日已經過咗。" if zh else "That day has already passed, so I didn't add it."
        src = repo.upsert_source(conn, "owner", "owner:reminders")
        words = f"{intent.what} ({intent.when_text})"
        raw_id, _new = repo.insert_raw_item(conn, source_id=src, external_id=f"reminder-{secrets.token_hex(6)}",
                                            title=intent.what, body_text=words, url=None, fetched_at=now,
                                            label=getattr(self.settings, "data_label", "real"))
        iid = repo.insert_item(conn, raw_id, ItemRow(type="deadline", title=intent.what[:120], evidence_quote=words,
                                                     due_at=due, time_known=time_known), now=now)
        reminders.ring_then(conn, iid)
        repo.audit(conn, "owner", "reminder_added", {"item_id": iid}, now=now)
        day = due.astimezone(self.settings.tz)
        when = f"{day:%a} {day.day} {day:%b %Y}" + (f" {day:%H:%M}" if time_known else "")  # no %-d on Windows
        if zh:
            when = f"{day.month}月{day.day}日（星期{'一二三四五六日'[day.weekday()]}）" + (f" {day:%H:%M}" if time_known else "")
            return f"加咗提醒 #{iid}：{intent.what}，{when}。會同其他死線一齊提你；做完講「done #{iid}」。"
        return (f"Added reminder #{iid}: {intent.what}, due {when}. It shows with your deadlines and alerts "
                f"(Discord too); say \"done #{iid}\" when it's done.")

    def _connect_calendar(self, conn: sqlite3.Connection, link: str, now: datetime) -> IntentExecutionResult:
        from secretary.pipeline import calendar_sync
        from secretary.pipeline.calendar_book import CalendarError

        try:
            url = calendar_sync.clean_link(link)
            if not calendar_sync.is_known(url):
                return self._text_result("I only connect Google, Apple and Outlook calendar links from the chat. For another one, "
                                         "open Schedule and press Connect a calendar.", "connect_calendar")
            got = calendar_sync.connect(conn, self.settings, url, now=now)
        except CalendarError as exc:
            return self._text_result(str(exc), "connect_calendar")
        return self._text_result(f"{got['name']} is connected: {got['events']} events. I only read it, and I check it for changes "
                                 "by myself. The link works like a key, so I keep it locked on this PC.", "connect_calendar")

    @staticmethod
    def _text_result(text: str, action: str) -> IntentExecutionResult:
        """A ready-made text answer (the same text the slash command sends)."""
        return IntentExecutionResult(summary_text=text, card_tool_name="render_status_pill",
                                     card_payload={"action": action, "message": text})

    def _apply_profile_edits(self, conn: sqlite3.Connection, intent: UpdateProfileIntent, now: datetime) -> str:
        """Validate every edit first, then write all (or none). The audit row names the fields only."""
        try:
            edits = [profile_edit.normalize(profile_edit.Edit(e.field, e.value, e.add), None, email_ok=is_plain_address)
                     for e in (intent, *intent.more)]
        except profile_edit.ProfileEditError as exc:
            return str(exc)
        current = repo.get_profile(conn)
        updates: dict[str, str] = {}
        for e in edits:
            updates[e.field] = (profile_edit.merge_interests(current.get("interests", ""), e.value, e.add)
                                if e.field == "interests" else e.value)
        trs = {field: undo.begin(conn, "profile_edit", {"field": field}) for field in updates}
        repo.set_profile(conn, updates)
        rescore_all(conn)
        for field in updates:
            repo.audit(conn, "owner", "profile", {"field": field}, now=now)
            undo.finish(trs[field], conn, now=now)
        saved = ", ".join(f"{k} = {v}" for k, v in updates.items())
        return f"Saved: {saved}. Opportunity fit scores updated."

    def _ask_notes(self, conn: sqlite3.Connection, intent: AskNotesIntent) -> IntentExecutionResult:
        """Answer from the notes index: passages found by code, an answer only if the model's text is grounded
        in the passages it cites (pipeline/notes_answer.py). Locations are file names relative to the notes
        folder, never absolute paths."""
        reply = notes_answer.ask_notes(conn, self.settings.notes_dir is not None, self.llm, intent.question)
        if self.settings.notes_dir is None or getattr(reply, "status", "") == "not_configured":
            self._note_session_skipped("Notes check skipped (no notes folder is set up).")
            self._note_session_waiting("Set up NOTES_DIR in .env if you want your notes checked.")
        return IntentExecutionResult(
            summary_text=reply.message, card_tool_name="render_notes_card",
            card_payload={"question": intent.question, "status": reply.status, "answer": reply.answer,
                          "passages": reply.passages, "reason": reply.reason},
            state_snapshot={"note_passages": len(reply.passages)})

    def notes_locations_text(self, question: str) -> str:
        """Discord with NOTES_IN_DISCORD=true: file name and location only. No snippet, no answer, no model."""
        conn = connect(self.db_path)
        try:
            if self.settings.notes_dir is None:
                return notes_answer.NOT_SET_UP
            found = notes_cortex.search_passages(conn, question, notes_answer.TOP_K)
        finally:
            conn.close()
        if not found:
            return notes_answer.NOTHING_FOUND
        lines = ["Matches in your notes (open the desktop app to read them):"]
        lines += [f"\u2022 {messages.esc(p.file_name)} \u2014 {p.location}" for p in found]
        return "\n".join(lines)

    def _note_hits(self, conn: sqlite3.Connection, query: str) -> list[dict[str, str]] | None:
        """Notes matches as plain data (title, file name, snippet), or None when notes are not set up.

        Only the file name is returned, never a path. Nothing here goes to a model."""
        if self.settings.notes_dir is None:
            return None
        has = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'note_meta'").fetchone()
        if not has or not conn.execute("SELECT 1 FROM note_meta LIMIT 1").fetchone():
            return None
        from secretary.collectors.notes_cortex import search_notes
        return [{"title": h.title, "name": Path(h.path).name, "snippet": h.snippet}
                for h in search_notes(conn, query, limit=5)]

    def _block_status(self, conn: sqlite3.Connection, intent: StudyBlockStatusIntent, now: datetime) -> str:
        """Tick off one block: the #number given, else today's open block (for the course, if named)."""
        if intent.block_id is not None:
            block_id = intent.block_id
        else:
            open_today = [b for b in study_flow.today_blocks(conn, self.settings, now=now)
                          if b["status"] in ("planned", "stale")
                          and (not intent.course_code
                               or re.sub(r"\s+", "", b["course"] or "").upper() == intent.course_code)]
            if not open_today:
                return "No open study block today" + (f" for {intent.course_code}" if intent.course_code else "") + "."
            started = [b for b in open_today if b["start"] <= now]
            block_id = (started[-1] if started else open_today[0])["id"]
        row = repo.get_study_block(conn, block_id)
        if row is None:
            return f"No study block #{block_id}."
        tr = undo.begin(conn, "study_block_status", {"block_id": block_id})
        if not repo.set_study_block_status(conn, block_id, intent.status, now=now):
            return f"Study block #{block_id} is already {row['status']}."
        undo.finish(tr, conn, now=now)
        label = (f"[{row['course']}] " if row["course"] else "") + row["title"]
        if intent.status == "done":
            return f"Nice. Block #{block_id} ({label}) is done."
        return f"Skipped block #{block_id} ({label}). Say \"plan my week\" to fit the time back in."

    # -- T2, after a verified approval token --

    def _execute_watch(self, target: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Store an approved watch. The card was signed over the page, the question, how often and how long."""
        now = self._now()
        conn = connect(self.db_path)
        try:
            url = str(arguments.get("url") or "")
            if not is_site_url_allowed(url, self._portal_hosts(conn, now)):
                return {"ok": False, "message": "That site is no longer in your Sites, so nothing was set up."}
            try:
                wid = watch_mod.add(conn, site_name=str(arguments.get("site_name") or "site"), start_url=url,
                                    goal=str(arguments.get("goal") or ""),
                                    every_min=int(arguments.get("every_min") or 30),
                                    days=int(arguments.get("days") or 7), now=now)
            except ValueError as exc:
                return {"ok": False, "message": str(exc)}
            from secretary.bot import process as bot_process

            runner = ("The Discord bot checks it and messages you." if bot_process.discord_running(self.settings)
                      else "The dashboard checks it while it is open; start the Discord bot (Settings -> Discord "
                           "bot) to get a message on your phone.")
            return {"ok": True, "watch_id": wid,
                    "message": f"Watching #{wid}: {arguments.get('site_name')} every {arguments.get('every_min')} "
                               f"minutes for {arguments.get('days')} days. {runner} The first check runs within "
                               "5 minutes."}
        finally:
            conn.close()
