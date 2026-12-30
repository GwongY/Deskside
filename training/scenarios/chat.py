"""Synthetic training data maker for the `chat` expert (`chat_group` and `chat_action` ONLY).

Target: <=1,500 kept.
Captures exact live prompts by calling `secretary/chat/ai_router.route` with a recording model
stand-in (NO `except Exception: pass`). Group and action numbers are looked up dynamically from
`ai_router.GROUPS` and `ai_router.GROUP_ACTIONS` by key; unknown names raise ValueError.

- Covers EVERY group (1..10, 11 pc_apps, 12 friends, 13 health, 14 this_pc) and EVERY action in
  `ai_router.GROUP_ACTIONS`.
- Varies group 11 (`allowed_apps`) and group 12 (`friends`) on/off, plus second looks
  (`NotHealthPick`, `PlainGroupPick`, `GroupPick`).
- Covers short, vague, angry, follow-up, two-wishes messages, and STEP 2 misreadings with fresh wording.
- Allocates ~1/2 of examples to `calendar_tasks`, `mail`, and `settings`.
- NEVER reads or trains on `eval/chat_understanding/dev_train_sharegpt.jsonl`.
"""
from __future__ import annotations

import json
import random
from typing import Any

from secretary.chat import ai_router

CHAT_MAX_EXAMPLES = 1500
FOCUS_GROUPS = ("calendar_tasks", "mail", "settings")

_EXTRA_GROUPS: dict[str, int] = {
    "pc_apps": ai_router.PC_APPS,
    "friends": ai_router.FRIENDS,
    "health": ai_router.HEALTH,
    "this_pc": ai_router.THIS_PC,
}


def group_number_for(group_key: str) -> int:
    """Look up live group number by key in `ai_router`; raise ValueError if unknown."""
    if group_key in _EXTRA_GROUPS:
        return _EXTRA_GROUPS[group_key]
    for idx, (k, _desc) in enumerate(ai_router.GROUPS, 1):
        if k == group_key:
            return idx
    raise ValueError(f"Unknown ai_router group key: {group_key!r}")


def action_number_for(group_key: str, action_key: str) -> int:
    """Look up live 1-based action number by (group_key, action_key) in `ai_router.GROUP_ACTIONS`."""
    if group_key not in ai_router.GROUP_ACTIONS:
        raise ValueError(f"Group {group_key!r} has no actions in ai_router.GROUP_ACTIONS")
    actions = ai_router.GROUP_ACTIONS[group_key]
    for idx, entry in enumerate(actions, 1):
        if entry[0] == action_key:
            return idx
    raise ValueError(f"Unknown action key {action_key!r} for group {group_key!r}")


class _RecordingRouterLLM:
    """Stand-in LLM that returns gold picks by key and records exact `chat_group` & `chat_action` calls."""

    def __init__(
        self,
        *,
        group_key: str,
        action_key: str | None = None,
        words: list[str] | None = None,
        second_look_mode: str = "",
    ) -> None:
        self.group_key = group_key
        self.group_num = group_number_for(group_key)
        self.action_key = action_key
        self.action_num = action_number_for(group_key, action_key) if action_key else None
        self.words = list(words or [])
        self.second_look_mode = second_look_mode  # "", "health", "plain"
        self._group_calls = 0
        self.recorded: list[dict[str, Any]] = []

    def complete_json(
        self,
        *,
        system: str,
        user: str,
        schema: Any,
        step: str,
        private: bool = True,
        max_tokens: int = 120,
    ) -> Any:
        if step == "chat_group":
            self._group_calls += 1
            if self._group_calls == 1 and self.second_look_mode == "health":
                num = ai_router.HEALTH
            elif self._group_calls == 1 and self.second_look_mode == "plain":
                num = ai_router.PC_APPS
            elif self._group_calls >= 2 and self.group_key == "health":
                # ai_router resolves HEALTH when second-look confirms small_talk (no other non-health group)
                num = group_number_for("small_talk")
            else:
                num = self.group_num
            obj = schema(group_number=num)
            self.recorded.append(
                {
                    "step": "chat_group",
                    "schema": schema.__name__,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    "assistant": json.dumps(obj.model_dump(), ensure_ascii=False),
                }
            )
            return obj
        if step == "chat_action":
            if self.action_num is None:
                raise AssertionError(f"chat_action called for single-action group {self.group_key!r}")
            obj = schema(action_number=self.action_num, words=self.words)
            self.recorded.append(
                {
                    "step": "chat_action",
                    "schema": schema.__name__,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    "assistant": json.dumps(obj.model_dump(), ensure_ascii=False),
                }
            )
            return obj
        raise AssertionError(f"Unexpected complete_json step: {step}")

    def complete_text(self, *args: Any, **kwargs: Any) -> str:
        """Handle smalltalk replies cleanly without recording them or raising."""
        return "Got it."

    def complete(self, *args: Any, **kwargs: Any) -> str:
        return "Got it."


# (builder_name, group_key, action_key_or_None, words_tpl, msg_tpl, second_look_mode)
SCENARIO_BANK: tuple[tuple[str, str, str | None, tuple[str, ...], str, str], ...] = (
    # ================= calendar_tasks (all 10 actions) =================
    ("cal_schedule_en", "calendar_tasks", "calendar", ("{day}",), "What do I have on my calendar on {day}?", ""),
    ("cal_schedule_yue", "calendar_tasks", "calendar", ("{day}",), "\u5e6b\u6211\u7747\u4e0b{day}\u6709\u5187\u7d04\u6703\u6216\u8005\u6703\u8b70\u3002", ""),
    ("cal_schedule_move", "calendar_tasks", "calendar", ("{topic}", "{day}"), "Push my {topic} meeting back to {day} afternoon.", ""),
    ("cal_deadlines_en", "calendar_tasks", "read_deadlines", ("{day}",), "Show only assignments and bills due by {day}.", ""),
    ("cal_deadlines_zh", "calendar_tasks", "read_deadlines", ("{day}",), "\u5217\u51fa{day}\u524d\u5230\u671f\u7684\u529f\u8ab2\u548c\u8cec\u55ae\u3002", ""),
    ("cal_add_reminder", "calendar_tasks", "add_reminder", ("{topic}", "{day}"), "Remind me on {day} to handle {topic}.", ""),
    ("cal_add_reminder_yue", "calendar_tasks", "add_reminder", ("{topic}", "{day}"), "{day}\u63d0\u6211\u8655\u7406{topic}\u3002", ""),
    ("cal_plan_study", "calendar_tasks", "plan_study", ("{course}",), "Build a revision schedule for {course} this week.", ""),
    ("cal_mark_done", "calendar_tasks", "mark_done", ("{topic}",), "Mark the {topic} task as completed.", ""),
    ("cal_snooze", "calendar_tasks", "snooze_item", ("{topic}",), "Snooze the {topic} reminder until {day}.", ""),
    ("cal_study_block", "calendar_tasks", "study_block_status", ("{course}",), "Mark tonight's {course} study block as skipped.", ""),
    ("cal_set_effort", "calendar_tasks", "set_effort", ("{course}",), "Set effort for {course} essay to 4 hours.", ""),
    ("cal_export_ics", "calendar_tasks", "export_calendar", ("{topic}",), "Export my {topic} schedule to an .ics calendar file.", ""),
    ("cal_timetable", "calendar_tasks", "timetable", ("{day}",), "Check my class timetable on the portal for {day}.", ""),
    ("cal_short_vague", "calendar_tasks", "calendar", ("{day}",), "free {day}?", ""),
    # ================= mail (all 17 actions) =================
    ("mail_digest_en", "mail", "show_digest", (), "Give me my morning email digest.", ""),
    ("mail_digest_yue", "mail", "show_digest", (), "\u7747\u4e0b\u4eca\u65e5\u671d\u65e9\u96fb\u90f5\u6458\u8981\u3002", ""),
    ("mail_search_en", "mail", "search_memory", ("{topic}",), "Find any emails about {topic} from this week.", ""),
    ("mail_search_yue", "mail", "search_memory", ("{person}", "{topic}"), "\u6709\u5187\u6536\u5230{person}\u5bc4\u569f\u95dc\u65bc{topic}\u5605 email\uff1f", ""),
    ("mail_send_en", "mail", "send_email", ("{person}", "{topic}"), "Send an email to {person} confirming {topic}.", ""),
    ("mail_unsub", "mail", "unsubscribe", ("{sender}",), "Unsubscribe me from promotional mail by {sender}.", ""),
    ("mail_archive", "mail", "archive_mail", ("#{item_id}",), "Archive email #{item_id} from my inbox.", ""),
    ("mail_explain", "mail", "explain_decision", ("{topic}",), "Why was the {topic} email skipped earlier?", ""),
    ("mail_skipped", "mail", "show_skipped", (), "List which emails were filtered out as promotions today.", ""),
    ("mail_audit", "mail", "show_audit", ("{topic}",), "Show the exact source email and quote for {topic}.", ""),
    ("mail_accuracy", "mail", "mail_accuracy", (), "How accurate has mail sorting been on my inbox?", ""),
    ("mail_list_opps", "mail", "list_opportunities", (), "Show upcoming scholarships and hackathons from my mail.", ""),
    ("mail_stage_draft", "mail", "stage_draft", ("{person}", "{topic}"), "Draft a polite question email to {person} about {topic}.", ""),
    ("mail_save_contact", "mail", "save_contact", ("{person}",), "Save {person} ({email}) as a contact.", ""),
    ("mail_resolve_conflict", "mail", "resolve_conflict", ("{course}",), "Keep the email deadline for {course} instead of the LMS date.", ""),
    ("mail_show_opp", "mail", "show_opportunity", ("#{item_id}",), "Show full details of opportunity #{item_id}.", ""),
    ("mail_mark_interested", "mail", "mark_interested", ("#{item_id}",), "Track opportunity #{item_id} because I want to apply.", ""),
    ("mail_scout_opp", "mail", "scout_opportunity", ("#{item_id}",), "Check the webpage of opportunity #{item_id} for its real deadline.", ""),
    ("mail_verif_code", "mail", "verification_code", (), "Where can I view the login verification code sent to me?", ""),
    # ================= settings (all 12 actions) =================
    ("set_app_quiet", "settings", "app_setting", (), "Turn on quiet hours after 10pm so popups stop.", ""),
    ("set_app_yue", "settings", "app_setting", (), "\u591c\u665a\u5514\u597d\u5608\uff0c\u5e6b\u6211\u7184\u5497\u4e3b\u52d5\u5f48\u51fa\u8a0a\u606f\u3002", ""),
    ("set_app_digest", "settings", "app_setting", (), "Move my daily digest time to 7:30 AM.", ""),
    ("set_show", "settings", "show_settings", (), "Show my current app settings and active model.", ""),
    ("set_user_kind", "settings", "set_user_kind", (), "Update my role: I am a working professional, not a student.", ""),
    ("set_profile_upd", "settings", "update_profile", ("{course}",), "Update my profile to add {course} to my interests.", ""),
    ("set_pause", "settings", "pause_agent", (), "Pause background collection for now.", ""),
    ("set_logs", "settings", "show_logs", (), "Show recent error logs and privacy network report.", ""),
    ("set_status", "settings", "agent_status", (), "Are you running right now and when did you last check?", ""),
    ("set_timeline", "settings", "show_timeline", (), "What did you do today? Show your recent activity log.", ""),
    ("set_finance", "settings", "finance_summary", (), "Show my read-only finance summary and bills due.", ""),
    ("set_save_contact", "settings", "save_contact", ("{person}",), "Add {person} {email} into my saved contacts.", ""),
    ("set_show_profile", "settings", "show_profile", (), "Show my saved personal profile.", ""),
    ("set_compliance", "settings", "compliance_report", (), "Run a privacy compliance check on the audit chain.", ""),
    # ================= websites (all 12 actions) =================
    ("web_open", "websites", "open_sites", ("{site}",), "Just open {site} in the browser.", ""),
    ("web_goal", "websites", "run_portal_goal", ("{site}", "{topic}"), "Go to {site} and look up {topic} hours.", ""),
    ("web_grades", "websites", "show_grades", ("{course}",), "Show my stored grades for {course}.", ""),
    ("web_watch", "websites", "watch_site", ("{site}",), "Watch {site} every hour for an open slot.", ""),
    ("web_watch_list", "websites", "watch_list", (), "List all websites currently being watched.", ""),
    ("web_list", "websites", "list_sites", (), "List my saved websites.", ""),
    ("web_add", "websites", "add_site", ("{site}",), "Add {site} to my saved portals list.", ""),
    ("web_remove", "websites", "remove_site", ("{site}",), "Remove {site} from my saved sites.", ""),
    ("web_toggle", "websites", "toggle_site", ("{site}",), "Disable {site} temporarily.", ""),
    ("web_signin", "websites", "sign_in_handback", ("{site}",), "Sign in to {site} and hand back when ready.", ""),
    ("web_teach", "websites", "teach_site", ("{site}",), "Let me teach you how to click through {site}.", ""),
    ("web_recipe", "websites", "show_recipe", ("{site}",), "Show the saved click steps for {site}.", ""),
    # ================= correction_undo (all 6 actions) =================
    ("cor_undo", "correction_undo", "undo_last", (), "Undo the last task change you just made.", ""),
    ("cor_decision", "correction_undo", "correct_decision", ("{topic}",), "You skipped the {topic} email by mistake; it should have been kept.", ""),
    ("cor_conflict", "correction_undo", "resolve_conflict", ("{course}",), "Resolve the deadline conflict for {course} in favour of the syllabus.", ""),
    ("cor_lessons", "correction_undo", "show_lessons", (), "Show what rules and lessons you have learned about me.", ""),
    ("cor_forget_lesson", "correction_undo", "forget_lesson", ("#{item_id}",), "Forget learned lesson #{item_id}.", ""),
    ("cor_forget_data", "correction_undo", "forget_data", ("{sender}",), "Delete all stored records from {sender}.", ""),
    # ================= notes_files (all 3 actions) =================
    ("nf_ask_notes", "notes_files", "ask_notes", ("{topic}",), "Search my local study notes for {topic}.", ""),
    ("nf_course_file", "notes_files", "get_course_file", ("{course}",), "Download the week 4 lecture slides for {course}.", ""),
    ("nf_lecture", "notes_files", "lecture_command", ("{course}",), "Get the lecture transcript for {course}.", ""),
    # ================= Single-action groups (7, 8, 9, 10, 11, 12, 13, 14) =================
    ("grp_scam_en", "scam_check", None, (), "Check if this SMS demanding a parcel clearance fee is phishing.", ""),
    ("grp_scam_yue", "scam_check", None, (), "\u5e6b\u6211\u7747\u4e0b\u5462\u500b\u9023\u7d50\u4fc2\u5514\u4fc2\u8a50\u9a19\u3002", ""),
    ("grp_help_en", "app_help", None, (), "Where do I find the vault settings in this app?", ""),
    ("grp_help_lost", "app_help", None, (), "I'm lost with this app, where should I start?", ""),
    ("grp_smalltalk_hi", "small_talk", None, (), "thanks a lot!", ""),
    ("grp_smalltalk_angry", "small_talk", None, (), "Ugh this week is exhausting, everything is piling up.", ""),
    ("grp_smalltalk_health_2nd", "small_talk", None, (), "My shoulders are aching after carrying boxes all afternoon.", "health"),
    ("grp_bigger_two_wishes", "something_bigger", None, (), "Compare my {topic} notes with {site} and draft a summary for {person}.", ""),
    ("grp_bigger_plain_2nd", "something_bigger", None, (), "Check {topic} across my apps and write a brief plan for {day}.", "plain"),
    ("grp_pc_apps", "pc_apps", None, (), "Open ChatterBox and tell {person} about {topic}.", ""),
    ("grp_friends", "friends", None, (), "Ask my connected friend {person} if they are free on {day}.", ""),
    ("grp_health", "health", None, (), "Show my sleep log from my health vault.", ""),
    ("grp_this_pc_en", "this_pc", None, (), "Find {file} in my Downloads folder on this PC.", ""),
    ("grp_this_pc_yue", "this_pc", None, (), "\u90e8\u6a5f\u597d\u6162\uff0c\u5e6b\u6211\u7747\u4e0b C \u76e4\u4ef2\u6709\u5e7e\u591a\u4f4d\u3002", ""),
    # ================= Extra short, vague, angry, follow-up & two-wishes across personas/langs =================
    ("cal_angry_busy", "calendar_tasks", "calendar", ("{day}",), "Why is my {day} packed again? Show me what's actually booked!", ""),
    ("cal_followup_zh", "calendar_tasks", "read_deadlines", ("{day}",), "\u90a3{day}\u4e4b\u524d\u9084\u6709\u54ea\u4e9b\u8cec\u55ae\u6216\u622a\u6b62\u9805\u76ee\uff1f", ""),
    ("cal_retired_rem", "calendar_tasks", "add_reminder", ("{topic}", "{day}"), "Remind me on {day} morning to call the clinic about {topic}.", ""),
    ("mail_angry_spam", "mail", "unsubscribe", ("{sender}",), "Stop these annoying promo emails from {sender} already!", ""),
    ("mail_vague_yue", "mail", "search_memory", ("{topic}",), "\u5514\u8a18\u5f97\u908a\u5c01 email \u8b1b\u904e {topic}\uff0c\u5e6b\u6211\u6435\u51fa\u569f\u3002", ""),
    ("mail_followup_draft", "mail", "stage_draft", ("{person}", "{topic}"), "Actually, draft a shorter follow-up email to {person} about {topic}.", ""),
    ("set_angry_popups", "settings", "app_setting", (), "Stop interrupting me with pop-ups every hour, turn quiet mode on!", ""),
    ("set_family_role", "settings", "set_user_kind", (), "Switch my profile to family mode since I track bills and school notices.", ""),
    ("set_retired_role", "settings", "set_user_kind", (), "\u6211\u5df2\u7d93\u9000\u4f11\u5497\uff0c\u5e6b\u6211\u6539\u505a\u9000\u4f11\u4eba\u58eb\u6a21\u5f0f\u3002", ""),
    ("grp_bigger_two_yue", "something_bigger", None, (), "\u5e6b\u6211\u67e5\u4e0b {site} \u5605 {topic} \u6642\u9593\uff0c\u518d\u5beb\u5c01\u8349\u7a3f\u8a71\u4ffe {person} \u77e5\u3002", ""),
    ("grp_bigger_two_zh", "something_bigger", None, (), "\u6bd4\u8f03\u6211\u7684 {topic} \u7b46\u8a18\u548c\u6700\u65b0\u96fb\u90f5\uff0c\u7136\u5f8c\u5217\u51fa {day} \u7684\u884c\u52d5\u6e05\u55ae\u3002", ""),
    ("grp_smalltalk_vague", "small_talk", None, (), "hmm ok", ""),
    ("grp_smalltalk_yue_tired", "small_talk", None, (), "\u4eca\u65e5\u8fd4\u5de5\u597d\u6559\u7d2f\uff0c\u5187\u5fc3\u6a5f\u505a\u5622\u3002", ""),
)

_PEOPLE = ("Winnie", "Marcus", "Kelvin", "Sonia", "Gavin", "Raymond", "Tessa", "Derrick")
_TOPICS = (
    "aircon service", "rent receipt", "chemistry lab", "insurance claim",
    "choir rehearsal", "essay outline", "dentist checkup", "locker renewal",
)
_DAYS = ("Tuesday", "Thursday", "Friday", "Saturday", "Monday", "Wednesday")
_FILES = ("notes_march.pdf", "receipt_04.png", "budget_q2.xlsx", "slides_draft.pptx", "tax_form.pdf")
_COURSES = ("SYN2101", "MKT2408", "ARC3112", "ENV1904", "BIO2715", "FIN3306")
_SITES = ("northstar-u.example", "crestline-portal.example", "eastbay-hub.example", "civic-booking.example")
_SENDERS = ("deals@shop-promo.example", "digest@daily-news.example", "offers@coffee-club.example")
_EMAILS = ("winnie@synth.example", "marcus@synth.example", "kelvin@synth.example", "sonia@synth.example")
_PREFIXES = ("", "Quickly: ", "Please ", "Hey, ", "Follow-up: ", "Can you ")


def build_chat_examples(*, count: int = CHAT_MAX_EXAMPLES, seed: int = 20261229) -> list[dict[str, Any]]:
    """Capture <=1,500 `chat_group` & `chat_action` examples via live `ai_router.route`."""
    rng = random.Random(seed)
    n_total = min(count, CHAT_MAX_EXAMPLES)
    focus_bank = [b for b in SCENARIO_BANK if b[1] in FOCUS_GROUPS]
    other_bank = [b for b in SCENARIO_BANK if b[1] not in FOCUS_GROUPS]

    examples: list[dict[str, Any]] = []
    idx = 0
    while len(examples) < n_total and idx < n_total * 3:
        use_focus = (idx % 2 == 0)
        pool = focus_bank if use_focus else other_bank
        bname, group_key, action_key, word_tpls, msg_tpl, second_look_mode = pool[(idx // 2) % len(pool)]

        slots = {
            "person": _PEOPLE[(idx * 3 + rng.randint(0, 2)) % len(_PEOPLE)],
            "topic": _TOPICS[(idx * 5 + rng.randint(0, 2)) % len(_TOPICS)],
            "day": _DAYS[(idx * 2 + rng.randint(0, 2)) % len(_DAYS)],
            "file": _FILES[idx % len(_FILES)],
            "course": _COURSES[idx % len(_COURSES)],
            "site": _SITES[idx % len(_SITES)],
            "sender": _SENDERS[idx % len(_SENDERS)],
            "email": _EMAILS[idx % len(_EMAILS)],
            "item_id": str(10 + (idx % 85)),
        }
        prefix = _PREFIXES[(idx // len(pool)) % len(_PREFIXES)] if idx >= len(pool) else ""
        msg = prefix + msg_tpl.format(**slots)
        words = [w.format(**slots) for w in word_tpls]

        # Vary group 11 (apps) and group 12 (friends) on/off; for plain second-look (PlainGroupPick), both must be off
        if second_look_mode == "plain":
            apps_on, friends_on = False, False
        elif second_look_mode == "health":
            apps_on, friends_on = False, False
        else:
            apps_on = (group_key == "pc_apps") or (idx % 3 == 0)
            friends_on = (group_key == "friends") or (idx % 4 == 0)
        allowed_apps = ["chatterbox", "billbook"] if apps_on else []
        app_about = {"chatterbox": "messages with colleagues", "billbook": "monthly bills"} if apps_on else {}

        rec_llm = _RecordingRouterLLM(
            group_key=group_key,
            action_key=action_key,
            words=words,
            second_look_mode=second_look_mode,
        )
        # Call live ai_router.route with NO try/except suppression
        ai_router.route(
            rec_llm,
            msg,
            allowed_apps=allowed_apps,
            app_about=app_about,
            friends=friends_on,
            student=(idx % 2 == 0),
        )

        for rec in rec_llm.recorded:
            if len(examples) >= n_total:
                break
            examples.append(
                {
                    "id": f"train_chat_{len(examples) + 1:04d}",
                    "expert": "chat",
                    "step": rec["step"],
                    "builder": bname,
                    "seed": seed + idx * 17,
                    "group": group_key,
                    "action": action_key,
                    "schema": rec["schema"],
                    "apps_enabled": apps_on,
                    "friends_enabled": friends_on,
                    "messages": rec["messages"],
                    "assistant": rec["assistant"],
                    "label": "simulated",
                }
            )
        idx += 1
    return examples[:n_total]
