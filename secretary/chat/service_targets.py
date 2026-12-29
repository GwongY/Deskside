"""T2 cards: resolve the exact target, bind the signed arguments, preview and describe them.

A part of `UnifiedChatService` (chat/service.py), which holds the shared state these methods use.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from secretary import mydata, recipe_admin, settings_edit, site_admin
from secretary.bot import messages
from secretary.chat.admin_intents import ADMIN_CARD_INTENTS
from secretary.chat.intents import (
    AddSiteIntent, ArchiveMailIntent, ChangeSettingIntent, DeleteRecipeIntent, EditSiteIntent,
    ExportCalendarIntent, ExportStudyPlanIntent, ForgetDataIntent, GeneralHelpIntent, IntentUnion,
    RemoveSiteIntent, SaveRecipeIntent, ScoutOpportunityIntent, SendEmailIntent, StageDraftIntent,
    WatchSiteIntent,
)
from secretary.chat.local_answers import CALENDAR_LIST_MAX, _site_changes
from secretary.chat.routing import _hint_tokens, _pick_unique, resolve_item_id, resolve_opp_id
from secretary.collectors.portal import teach as portal_teach
from secretary.collectors.portal.links import danger_words_from
from secretary.collectors.sites import SiteError
from secretary.pipeline import study_flow
from secretary.pipeline.collect import MUTE_AFTER
from secretary.safety import outbound, outbound_preview
from secretary.safety.allowlist import is_allowed_url, is_site_url_allowed, normalize_url, read_url
from secretary.store import repo
from secretary.store.db import connect


class T2TargetsMixin:
    # -- T2 target binding (called by the AG-UI router before signing) --

    async def resolve_t2_target(self, intent: IntentUnion) -> str | None:
        return await asyncio.to_thread(self._resolve_t2_sync, intent)

    async def clarify_t2_target(
        self,
        intent: IntentUnion,
        user_text: str = "",
        recent_context: str = "",
    ) -> str | None:
        if self._talk_text is not None:
            recent_context = self._talk_text
        return await asyncio.to_thread(self._clarify_t2_sync, intent, user_text, recent_context)

    def _clarify_t2_sync(self, intent: IntentUnion, user_text: str, recent_context: str) -> str | None:
        if not isinstance(intent, ExportCalendarIntent):
            return None
        from secretary.agent_loop.read_only import wants_preview_first
        from secretary.agent_loop.tools import _format_due_local

        plural_or_preview = wants_preview_first(user_text) or bool(
            re.search(r"\b(?:ones|them|those|these|all|confirmed|items|deadlines|events|obligations)\b", user_text or "", re.I)
        )
        if not plural_or_preview:
            return None
        tz = self.settings.tz
        now = self._now()
        ctx_text = "\n".join([recent_context or "", *(a for _, a in self._recent_turns)])
        mentioned_ids = list(dict.fromkeys(int(m) for m in re.findall(r"#(\d+)", ctx_text)))
        conn = connect(self.db_path)
        try:
            # every saved item still ahead, plus the ones talked about by number; never one whose day has passed
            rows: list[sqlite3.Row] = list(repo.items_due_between(conn, now, now + timedelta(days=14)))
            if mentioned_ids:
                marks = ",".join("?" for _ in mentioned_ids)
                fetched = conn.execute(
                    f"SELECT id, type, title, course, due_at, time_known, status, suspicious FROM item "
                    f"WHERE id IN ({marks}) AND status NOT IN ('dismissed', 'superseded') AND suspicious = 0",
                    mentioned_ids,
                ).fetchall()
                today = repo.utc_iso(now.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0))
                have = {int(r["id"]) for r in rows}
                rows += [r for r in fetched if int(r["id"]) not in have and r["due_at"] and r["due_at"] >= today]
            rows = messages.dedupe_reminder_clones(conn, rows, tz=tz, check_all_saved=True)
            rows = sorted(rows, key=lambda r: (r["due_at"], r["id"]))
            more, rows = max(0, len(rows) - CALENDAR_LIST_MAX), rows[:CALENDAR_LIST_MAX]
        finally:
            conn.close()
        if not rows:
            return None
        lines: list[str] = []
        for r in rows:
            course = f" [{r['course']}]" if r["course"] else ""
            tk = r["time_known"] if "time_known" in r.keys() else 1
            due = _format_due_local(r["due_at"], tk, tz)
            lines.append(f"- #{r['id']} ({r['type']}){course} {r['title']} — {due}")
        reply = (
            "Nothing has been written or staged yet. Calendar export stages one item at a time on an approval card.\n\n"
            "Confirmed saved items you can preview for your calendar:\n"
            + "\n".join(lines)
            + (f"\n(and {more} later ones)" if more else "")
            + "\n\nWhich one should I preview on a calendar approval card? Reply with its #number, course code, or exact title."
        )
        self._remember_turn(user_text, reply)
        self._note_session_waiting("Choose one confirmed saved item to preview for calendar export.")
        return reply

    def _resolve_t2_sync(self, intent: IntentUnion) -> str | None:
        conn = connect(self.db_path)
        try:
            if isinstance(intent, ExportStudyPlanIntent):
                pid = intent.plan_id or study_flow.latest_proposed_plan_id(conn, now=self._now())
                plan = repo.get_study_plan(conn, pid) if pid else None
                return str(pid) if plan is not None and plan["status"] == "proposed" else None
            if isinstance(intent, ForgetDataIntent):
                plan = self._forget_plan(conn, intent)
                return plan.target() if plan is not None else None
            if isinstance(intent, ADMIN_CARD_INTENTS):
                try:
                    return self._admin_plan(conn, intent)[0]
                except (settings_edit.SettingEditError, SiteError):
                    return None
            if isinstance(intent, ArchiveMailIntent):
                return intent.item_id if self._archive_source(conn, int(intent.item_id)) else None
            if isinstance(intent, WatchSiteIntent):
                if not is_site_url_allowed(intent.url, self._portal_hosts(conn, self._now())):
                    return None
                return "watch-" + hashlib.sha256(
                    f"{intent.url}|{intent.goal}|{intent.every_min}|{intent.days}".encode("utf-8")).hexdigest()[:16]
            if isinstance(intent, ScoutOpportunityIntent):
                oid = resolve_opp_id(conn, intent.opp_id, intent.title_hint)
            elif isinstance(intent, (ExportCalendarIntent, StageDraftIntent, SendEmailIntent)):
                oid = resolve_item_id(conn, intent.item_id, intent.title_hint)
            else:
                return None
            return str(oid) if oid is not None else None
        finally:
            conn.close()

    async def bind_t2_arguments(self, intent: IntentUnion, target: str) -> dict[str, Any]:
        """Facts signed into the approval token; re-checked before the action runs."""
        if isinstance(intent, ExportStudyPlanIntent):
            return await asyncio.to_thread(self._bind_study_plan, target)
        if isinstance(intent, ForgetDataIntent):
            return await asyncio.to_thread(self._bind_forget, target)
        if isinstance(intent, ADMIN_CARD_INTENTS):
            return await asyncio.to_thread(self._bind_admin, intent, target)
        if isinstance(intent, ArchiveMailIntent):
            return await asyncio.to_thread(self._bind_archive, target)
        if isinstance(intent, WatchSiteIntent):
            return {"url": intent.url, "site_name": intent.site_name, "goal": intent.goal,
                    "every_min": intent.every_min, "days": intent.days}
        if not isinstance(intent, ScoutOpportunityIntent):
            return {}
        return await asyncio.to_thread(self._bind_scout_url, target)

    # -- archive one mail in Gmail (T2): the Inbox label comes off, nothing is deleted --

    def _archive_source(self, conn: sqlite3.Connection, item_id: int) -> dict[str, Any] | None:
        """The mail an item came from, when it came from Gmail and carries its own Message-ID."""
        row = conn.execute("SELECT r.title AS subject, r.meta_json AS meta, s.kind AS kind FROM item i "
                           "JOIN raw_item r ON r.id = i.raw_item_id JOIN source s ON s.id = r.source_id "
                           "WHERE i.id = ?", (item_id,)).fetchone()
        if row is None or row["kind"] != "outlook":
            return None
        try:
            meta = json.loads(row["meta"] or "{}") or {}
        except ValueError:
            meta = {}
        mid = meta.get("message_id")
        account = meta.get("account") if isinstance(meta.get("account"), int) else 0
        return ({"subject": str(row["subject"] or "")[:200], "message_id": str(mid), "account": account}
                if mid else None)

    def _archive_problem(self, intent: ArchiveMailIntent) -> str | None:
        zh = intent.reply_language == "zh-HK"
        if not self.settings.gmail_configured:
            return ("未有郵箱。喺 Settings → Mail account 加你嘅 Gmail。" if zh else
                    "No mail account yet. Add your Gmail in Settings -> Mail account first.")
        conn = connect(self.db_path)
        try:
            if conn.execute("SELECT 1 FROM item WHERE id = ?", (int(intent.item_id),)).fetchone() is None:
                return (f"搵唔到 #{intent.item_id}。" if zh else f"There is no item #{intent.item_id}.")
            if self._archive_source(conn, int(intent.item_id)) is None:
                return ("呢項唔係由 Gmail 嚟，或者係加入封存功能之前讀嘅，所以搵唔到嗰封信。" if zh else
                        f"#{intent.item_id} did not come from your Gmail, or it was read before archiving was "
                        "added, so I cannot find that exact mail. Mail collected from now on can be archived.")
        finally:
            conn.close()
        return None

    def _bind_archive(self, target: str) -> dict[str, Any]:
        conn = connect(self.db_path)
        try:
            src = self._archive_source(conn, int(target)) or {}
        finally:
            conn.close()
        return {"message_id": src.get("message_id", ""), "subject": src.get("subject", "")}

    # -- settings and sites by chat (secretary/settings_edit.py, secretary/site_admin.py) --

    def _chat_sites(self) -> list:
        conn = connect(self.db_path)
        try:
            return repo.list_sites(conn)
        except sqlite3.Error:
            return []
        finally:
            conn.close()

    def _admin_plan(self, conn: sqlite3.Connection, intent: IntentUnion) -> tuple[str, dict[str, Any], str]:
        """(target, signed arguments, card text) for one settings or site change. Raises SettingEditError or
        SiteError with an owner-facing sentence. Values come from the owner's words and stored rows only."""
        if isinstance(intent, ChangeSettingIntent):
            planned = settings_edit.plan_change(conn, self.settings, intent.name, intent.value)
            return f"setting:{planned.key}", planned.arguments(), settings_edit.describe_change(planned)
        if isinstance(intent, AddSiteIntent):
            repo.ensure_default_sites(conn, now=self._now())
            site = site_admin.plan_add(conn, name=intent.name, url=intent.url, preset_code=intent.preset,
                                       extra_hosts=intent.hosts)
            return site_admin.add_target(site), site_admin.add_arguments(site), site_admin.describe_add(site)
        if isinstance(intent, (EditSiteIntent, RemoveSiteIntent)):
            repo.ensure_default_sites(conn, now=self._now())
            site = site_admin.find_site(conn, intent.name)
            if site is None:
                raise SiteError(site_admin.unknown_site_text(conn, intent.name))
            if isinstance(intent, RemoveSiteIntent):
                return f"site:{site.id}", site_admin.remove_arguments(site), site_admin.describe_remove(conn, site)
            plan = site_admin.plan_edit(conn, site, _site_changes(site, intent))
            return f"site:{site.id}", plan.arguments(), site_admin.describe_edit(plan)
        if isinstance(intent, (SaveRecipeIntent, DeleteRecipeIntent)):
            repo.ensure_default_sites(conn, now=self._now())
            site = site_admin.find_site(conn, intent.name)
            if site is None:
                raise SiteError(site_admin.unknown_site_text(conn, intent.name))
            if isinstance(intent, DeleteRecipeIntent):
                if not site.recipe:
                    raise SiteError(f"{site.name} has no taught steps to delete.")
                return (f"site:{site.id}", recipe_admin.delete_arguments(site), recipe_admin.describe_delete(site))
            plan = recipe_admin.plan_save(conn, site, db_key=str(self.db_path), keep=intent.keep, now=self._now(),
                                          extra_danger=danger_words_from(self.settings.portal_danger_words))
            return plan.target, plan.arguments(), recipe_admin.describe_save(site, plan)
        raise SiteError("That is not a settings or site change.")

    def _tab_add(self, intent: AddSiteIntent, lang: str) -> IntentUnion:
        """"add this tab as eStudent": the address of the page the owner opened in Agent Chrome. The owner did
        not type it, so it is always shown on a card first."""
        from secretary.collectors import cdp as cdp_mod

        zh = lang == "zh-HK"
        try:
            tabs = cdp_mod.open_tabs(self.settings.chrome_cdp_url)
        except cdp_mod.CDPConnectionError:
            return GeneralHelpIntent(reply_language=lang, clarification_prompt=(
                "Agent Chrome 未開。喺 Settings → Agent Chrome 開佢，打開個頁，再講一次。" if zh else
                "Agent Chrome is not open. Start it in Settings → Agent Chrome, open the page, then say it again."))
        pages = [t for t in tabs if t["url"].startswith("https://")
                 and not cdp_mod.is_identity_host((read_url(t["url"])[1] or "").lower())]
        if not pages:
            return GeneralHelpIntent(reply_language=lang, clarification_prompt=(
                "Agent Chrome 冇開住任何 https 網頁。" if zh else
                "No https page is open in Agent Chrome. Open the site's page there first."))
        return AddSiteIntent(name=intent.name, url=pages[0]["url"][:500])  # Chrome lists the newest tab first

    def _typed_add_ok(self, intent: AddSiteIntent, user_text: str) -> bool:
        conn = connect(self.db_path)
        try:
            repo.ensure_default_sites(conn, now=self._now())
            site = site_admin.plan_add(conn, name=intent.name, url=intent.url, preset_code=None)
            return site_admin.typed_add_ok(site, intent.url or "", user_text)
        except SiteError:
            return False  # the card path then explains what is wrong
        finally:
            conn.close()

    def _is_everyday_setting(self, intent: ChangeSettingIntent) -> bool:
        from secretary.chat import settings_chat

        conn = connect(self.db_path)
        try:
            return settings_chat.is_everyday(settings_edit.plan_change(conn, self.settings, intent.name, intent.value))
        except settings_edit.SettingEditError:
            return False
        finally:
            conn.close()

    def _admin_problem(self, intent: IntentUnion) -> str | None:
        conn = connect(self.db_path)
        try:
            self._admin_plan(conn, intent)
            return None
        except (settings_edit.SettingEditError, SiteError) as exc:
            return str(exc)
        finally:
            conn.close()

    def _bind_admin(self, intent: IntentUnion, target: str) -> dict[str, Any]:
        conn = connect(self.db_path)
        try:
            planned_target, args, _ = self._admin_plan(conn, intent)
        except (settings_edit.SettingEditError, SiteError):
            return {"stale": True}
        finally:
            conn.close()
        return args if planned_target == target else {"stale": True}

    def _plan_for_target(self, conn: sqlite3.Connection, target: str) -> mydata.DeletePlan | None:
        scope, _, key = str(target).partition(":")
        vault = self.open_vault() if scope == "personal_detail" else None
        try:
            return mydata.plan_delete(conn, scope, key, vault=vault)
        finally:
            if vault is not None:
                vault.close()

    def _forget_plan(self, conn: sqlite3.Connection, intent: ForgetDataIntent) -> mydata.DeletePlan | None:
        """Find the ONE thing the owner's words name, or None (the card is then not made). Ids come
        from the stored rows, never from the model."""
        if intent.scope == "notes_index":
            return self._plan_for_target(conn, "notes_index:all")
        if intent.scope == "personal_detail":
            return self._plan_for_target(conn, f"personal_detail:{intent.detail_key or ''}")
        if intent.scope == "item":
            raw = str(intent.item_id or "").strip().lstrip("#")
            iid = int(raw) if raw.isdigit() else resolve_item_id(conn, None, intent.title_hint)
            return self._plan_for_target(conn, f"item:{iid}") if iid is not None else None
        hint = (intent.source_hint if intent.scope == "source" else intent.contact_hint) or ""
        if intent.scope == "contact":
            contacts = repo.list_contacts(conn)
            if "@" in hint:
                addr = hint.strip().strip("<>").lower()
                return self._plan_for_target(conn, f"contact:{addr}") if any(c["address"] == addr for c in contacts) else None
            exact = [c for c in contacts if c["name"].casefold() == hint.strip().casefold()]
            if len(exact) == 1:
                return self._plan_for_target(conn, f"contact:{exact[0]['address']}")
            tokens = _hint_tokens(hint, None)
            hits = [c for c in contacts if tokens and all(t in f"{c['name']} {c['address']}".lower() for t in tokens)]
            return self._plan_for_target(conn, f"contact:{hits[0]['address']}") if len(hits) == 1 else None
        sources = conn.execute("SELECT id, name FROM source WHERE kind != 'decoy' ORDER BY id").fetchall()
        if "@" in hint:
            needle = hint.strip().strip("<>").lower()
            hits = [r for r in sources if needle in r["name"].lower()]
            sid = int(hits[0]["id"]) if len(hits) == 1 else None
        else:
            tokens = _hint_tokens(hint, None)
            sid = _pick_unique(sources, tokens, lambda r: r["name"].lower()) if tokens else None
        return self._plan_for_target(conn, f"source:{sid}") if sid is not None else None

    def _bind_forget(self, target: str) -> dict[str, Any]:
        """The exact ids, signed into the approval token: Approve deletes these and nothing else."""
        conn = connect(self.db_path)
        try:
            plan = self._plan_for_target(conn, target)
            return {"plan": plan.arguments() if plan is not None else {}}
        finally:
            conn.close()

    def _bind_study_plan(self, target: str) -> dict[str, Any]:
        conn = connect(self.db_path)
        try:
            plan = repo.get_study_plan(conn, int(target))
            return {"plan_id": int(target), "inputs_hash": plan["inputs_hash"] if plan else ""}
        finally:
            conn.close()

    def _bind_scout_url(self, target: str) -> dict[str, Any]:
        conn = connect(self.db_path)
        try:
            opp = repo.get_opportunity(conn, int(target))
            return {"bound_url": normalize_url(opp.official_url if opp else None)}
        finally:
            conn.close()

    async def preview_t2(self, action_type: str, target: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """The "Leaves this device" box for an approval card (docs/PRIVACY_PROOF_SPEC.md C1)."""
        return await asyncio.to_thread(self._preview_sync, action_type, target, arguments)

    def _preview_sync(self, action_type: str, target: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Built from the signed arguments; stored rows only fill in lines the arguments do not carry."""
        fields: list[tuple[str, str]] = []
        if action_type in ("export_calendar", "export_study_plan") and str(target).isdigit():
            conn = connect(self.db_path)
            try:
                if action_type == "export_calendar":
                    row = repo.item_with_source(conn, int(target))
                    if row is not None:
                        when = "(no date)"
                        if row["due_at"]:
                            local = datetime.fromisoformat(row["due_at"]).astimezone(self.settings.tz)
                            when = local.strftime("%a %d %b %Y, %H:%M") if row["time_known"] else local.strftime(
                                "%a %d %b %Y (no time given)")
                        fields = [("Event title", f"{row['title']}"), ("When", when)]
                else:
                    try:
                        view = study_flow.plan_view(conn, self.settings, int(target))
                    except study_flow.StudyPlanError:
                        view = {"blocks": []}
                    fields = [("Study block", f"{b['title']}: {b['start']} to {b['end']}")
                              for b in view["blocks"] if b["status"] == "planned"][:50]
            finally:
                conn.close()
        prev = outbound_preview.preview(action_type, arguments, self.settings, fields=fields)
        channel = {"send_email": "email", "scout_url": "scout_url"}.get(action_type)
        if channel and prev["leaves_device"]:
            # the outbound guard over exactly what the box shows (masked hits only, never the values)
            text = "\n".join(f["value"] for f in prev["fields"])
            conn = connect(self.db_path)
            vault = self.open_vault()
            try:
                verdict = outbound.check_outbound(conn, vault, text, channel=channel)
            finally:
                if vault is not None:
                    vault.close()
                conn.close()
            prev["warnings"] = [f"Contains {h}." for h in verdict.hits]
            if not verdict.ok:
                prev["warnings"].append("This will be blocked: it holds a value that must never leave this PC.")
        return prev

    async def describe_t2_target(self, intent: IntentUnion, target: str) -> str:
        return await asyncio.to_thread(self._describe_t2_sync, intent, target)

    def _describe_t2_sync(self, intent: IntentUnion, target: str) -> str:
        """What the approval card says, so the owner sees WHICH item, not just an id."""
        conn = connect(self.db_path)
        try:
            if isinstance(intent, ExportStudyPlanIntent):
                return study_flow.describe_for_approval(conn, self.settings, int(target))
            if isinstance(intent, ForgetDataIntent):
                return self._describe_forget(conn, target)
            if isinstance(intent, ADMIN_CARD_INTENTS):
                try:
                    return self._admin_plan(conn, intent)[2]
                except (settings_edit.SettingEditError, SiteError) as exc:
                    return f"Not possible any more: {exc}"
            if isinstance(intent, ScoutOpportunityIntent):
                opp = repo.get_opportunity(conn, int(target))
                if opp is None:
                    return f"Opportunity #{target}"
                text = f"Open the link for opportunity #{target} {opp.name}: {opp.official_url or '(no link)'}"
                if opp.official_url and not is_allowed_url(opp.official_url):
                    text += (" This link came from an email and has not been checked; "
                             "opening it tells the sender you read the mail.")
                return text
            if isinstance(intent, WatchSiteIntent):
                return (f"Check {intent.site_name} every {intent.every_min} minutes for {intent.days} days for: "
                        f"{intent.goal}. Agent Chrome opens {intent.url} signed in as you and only reads; it never "
                        "presses Add, Confirm, Submit, Pay or any step that needs a card. You get a message when the "
                        "answer changes. Say \"stop watching\" with its number to stop.")
            if isinstance(intent, ArchiveMailIntent):
                src = self._archive_source(conn, int(target)) or {}
                return (f"Archive in Gmail the mail \"{src.get('subject', '')}\" (item #{target}). It leaves your "
                        "Gmail inbox and stays in All Mail; nothing is deleted, sent or marked read. You can move it "
                        "back to the inbox in Gmail.")
            row = repo.item_with_source(conn, int(target))
            label = f"#{target} {('[' + row['course'] + '] ') if row and row['course'] else ''}{row['title'] if row else ''}"
            if isinstance(intent, StageDraftIntent):
                return f"Write a question email draft (not sent) about {label}"
            return f"Make a calendar file (.ics) for {label}"
        finally:
            conn.close()

    def _describe_forget(self, conn: sqlite3.Connection, target: str) -> str:
        """What the approval card says: what goes, how many, and what stays. Mail-derived names are escaped."""
        plan = self._plan_for_target(conn, target)
        if plan is None:
            return "Delete: nothing matches any more."
        esc = messages.esc
        lines = [f"Delete {esc(plan.label)}: {plan.counts_line()}. This cannot be undone."]
        shown = plan.ids.get("item_ids", [])[:5]
        if plan.scope == "source" and shown:
            titles = "; ".join(f"#{r['id']} {esc(r['title'])}" for r in conn.execute(
                f"SELECT id, title FROM item WHERE id IN ({','.join('?' * len(shown))}) ORDER BY id", shown))
            lines.append(f"Items include: {titles}" + (" ..." if len(plan.ids["item_ids"]) > len(shown) else ""))
        if plan.mute:
            lines.append("I will also skip that sender from now on.")
        if plan.scope == "item":
            lines.append("The message body is erased; a blank row stays so the same mail is not read again.")
        if plan.scope == "notes_index":
            lines.append("Your notes files are not touched; the index is rebuilt on the next collect.")
        return "\n".join(lines)

    def _execute_forget(self, conn: sqlite3.Connection, target: str, arguments: dict[str, Any],
                        now: datetime) -> dict[str, Any]:
        """Runs only after a verified, single-use approval, and deletes exactly the signed ids."""
        plan_args = arguments.get("plan")
        if not isinstance(plan_args, dict) or f"{plan_args.get('scope')}:{plan_args.get('key')}" != target:
            return {"ok": False, "message": "The approval does not match this delete. Nothing was deleted."}
        token_id = str(arguments.get("approval_token_id") or "")
        vault = self.open_vault() if plan_args.get("scope") == "personal_detail" else None
        try:
            done = mydata.execute_delete(conn, vault, plan_args, now=now, tier="T2", mute_threshold=MUTE_AFTER,
                                         run_ref=token_id or f"forget-{target}")
        except mydata.DeleteError as exc:
            return {"ok": False, "message": str(exc)}
        finally:
            if vault is not None:
                vault.close()
        action_id = repo.create_action(conn, kind="forget_data", payload={
            "scope": done["scope"], "counts": done["counts"], "approval_token_id": token_id}, proposed_at=now)
        repo.decide_action(conn, action_id, "approved", decided_at=now, result="deleted on owner approval")
        return {"ok": True, "action_id": action_id, "counts": done["counts"],
                "message": mydata.result_text(done["scope"], done["counts"])}

    def _execute_admin(self, conn: sqlite3.Connection, action_type: str, target: str, arguments: dict[str, Any],
                       now: datetime) -> dict[str, Any]:
        """Runs only after a verified, single-use approval, on exactly the signed values."""
        if arguments.get("stale"):
            return {"ok": False, "message": "This changed before the card was made. Nothing changed; ask again."}
        if action_type == "change_setting":
            if target != f"setting:{arguments.get('setting_key')}":
                return {"ok": False, "message": "The approval does not match this setting. Nothing changed."}
            try:
                return {"ok": True, "message": settings_edit.apply_change(conn, self.settings, arguments, now=now)}
            except settings_edit.SettingEditError as exc:
                return {"ok": False, "message": str(exc)}
        if action_type == "add_site":
            return site_admin.execute_add(conn, target, arguments, now=now)
        if action_type == "edit_site":
            if target != f"site:{arguments.get('site_id')}":
                return {"ok": False, "message": "The approval does not match this site. Nothing changed."}
            return site_admin.apply_edit(conn, arguments, now=now, via="chat")
        if action_type in ("save_recipe", "delete_recipe"):
            if target != f"site:{arguments.get('site_id')}":
                return {"ok": False, "message": "The approval does not match this site. Nothing changed."}
            if action_type == "delete_recipe":
                return recipe_admin.apply_delete(conn, arguments, now=now, via="chat")
            result = recipe_admin.apply_save(conn, arguments, now=now, via="chat")
            if result.get("ok"):
                portal_teach.drop_finished(str(self.db_path), int(arguments["site_id"]))
            return result
        return site_admin.execute_remove(conn, target, arguments, now=now)
