"""Synthetic training scenario & example makers for `agent` (<=5,000) and `apps` (<=1,200).

Uses the app's own live functions — NEVER pasted copies:
- `secretary/agent_loop/app_choice.py`: `build_apps_needed_messages`, `build_missing_part_messages`
- `secretary/agent_loop/runner.py`: `COMPUTER_USE_PLANNER_SYSTEM`, `_with_live_ledger`, `_messages_for_planner`,
  `_filled_in`, `_apps_note`
- `secretary/agent_loop/schemas.py`: `PlannerCall`, `FinishCall`, `FILLED_BY_CODE`, `validate_planner_call`,
  `TaskLedger`
- `secretary/agent_loop/lead_there.py`: `NOTE`, `LOOK_ON`, `NOT_IN_WORDS`, `NOT_THIS`, `KINDS`
- `secretary/agent_loop/named_days.py`: `day_note`
"""
from __future__ import annotations

import json
import random
from datetime import date
from typing import Any

from secretary.agent_loop import app_choice, lead_there, named_days, runner, schemas

AGENT_MAX_EXAMPLES = 5000
APPS_MAX_EXAMPLES = 1200
APPS_CHOICE_TARGET = 900
APPS_MISSING_TARGET = 300

# Target family shares for `agent` (sum = 1.00), generated in exact priority order:
# o-r -> a-c -> d+k -> l-n -> g+h -> i+j -> e+f
AGENT_FAMILY_SHARES: list[tuple[str, float]] = [
    ("o-r", 0.25),  # >=1/2 at tempting wrong choice
    ("a-c", 0.18),  # >=1/3 tempting wrong ask/not-found
    ("d+k", 0.16),
    ("l-n", 0.10),
    ("g+h", 0.12),
    ("i+j", 0.11),  # mostly i (guided via lead_there)
    ("e+f", 0.08),
]

# Distinct synthetic apps for training (never overlapping with app_choice.py _A/_B or holdout APP_CATALOG)
TRAIN_APPS: dict[str, str] = {
    "chatterbox": "Direct messages and project groups with colleagues and family.",
    "askbox": "Local AI Q&A helper for summarizing and rewriting text.",
    "billbook": "Monthly bills, rent, and household receipts log.",
    "shiftcal": "Work shifts, school timetable, and family appointments calendar.",
    "taskboard": "Personal to-do boards and team sprint cards.",
    "pagevault": "Local PDF manuals, forms, and study handouts viewer.",
    "jotpad": "Quick plain-text scratchpad and meeting notes.",
    "sounddeck": "Offline music playlists and podcast player.",
}

_TRAIN_PEOPLE = ("Winnie", "Marcus", "Auntie Mei", "Kelvin", "Dr. Tse", "Gavin", "Sonia", "Raymond")
_TRAIN_TOPICS = ("aircon service", "rent receipt", "chemistry lab", "clinic follow-up", "insurance claim", "choir rehearsal", "essay outline", "parking pass")
_TRAIN_DAYS = ("Tuesday", "Thursday", "next Monday", "Saturday afternoon", "18 June", "4 November")
_TRAIN_HOLIDAYS = ("Christmas", "聖誕節", "Mid-Autumn Festival", "中秋節", "Dragon Boat Festival", "端午節", "年初二")


def validate_short_planner_reply(reply_obj: dict[str, Any], *, finish_form: bool = False, seen_by_code: bool = False) -> tuple[bool, str]:
    """Enforce strict short-form PlannerCall / FinishCall / _seen_by_code rules."""
    if not isinstance(reply_obj, dict):
        return False, "not a dict"
    tool = reply_obj.get("tool")
    args = reply_obj.get("args")
    if not isinstance(tool, str) or not isinstance(args, dict):
        return False, "missing tool or args"

    # Code-recorded finish: {"tool": "finish", "args": {"answer": "..."}} (one short sentence, no reason/evidence)
    if seen_by_code and tool == "finish":
        if set(reply_obj.keys()) != {"tool", "args"} or set(args.keys()) != {"answer"}:
            return False, "seen_by_code finish must have only tool and args.answer"
        if not str(args.get("answer", "")).strip():
            return False, "empty answer"
        return True, ""

    # FinishCall form: only answer and evidence (both required), no reason, no sources, no note
    if finish_form and tool == "finish":
        if "reason" in reply_obj:
            return False, "FinishCall must omit reason"
        if "sources" in args:
            return False, "FinishCall must omit sources"
        ev = args.get("evidence")
        if not isinstance(ev, list) or not ev:
            return False, "FinishCall requires non-empty evidence"
        for item in ev:
            if not isinstance(item, dict) or set(item.keys()) - {"requirement", "step"}:
                return False, "evidence items must have only requirement and step"
        try:
            schemas.FinishCall.model_validate(reply_obj)
        except Exception as exc:  # noqa: BLE001
            return False, f"FinishCall invalid: {exc}"
        return True, ""

    # Standard short PlannerCall: keys tool, args, reason; reason < 8 words; no FILLED_BY_CODE fields
    if set(reply_obj.keys()) - {"tool", "args", "reason"}:
        return False, "unexpected top-level keys"
    reason = str(reply_obj.get("reason", "")).strip()
    if len(reason.split()) >= 8:
        return False, f"reason must be under 8 words (got {len(reason.split())})"
    forbidden = schemas.FILLED_BY_CODE.get(tool, ())
    for bad_key in forbidden:
        if bad_key in args:
            return False, f"tool {tool} must omit FILLED_BY_CODE field {bad_key!r}"
    if tool == "finish":
        for item in args.get("evidence", []):
            if isinstance(item, dict) and "note" in item:
                return False, "finish evidence must omit note"
    return True, ""


def build_apps_examples(*, count: int = APPS_MAX_EXAMPLES, seed: int = 20261229) -> list[dict[str, Any]]:
    """Generate <=1,200 `apps` training examples (75% app_choice, 25% app_missing) via `app_choice.py`."""
    rng = random.Random(seed)
    n_total = min(count, APPS_MAX_EXAMPLES)
    n_choice = min(APPS_CHOICE_TARGET, int(round(n_total * 0.75)))
    n_missing = min(APPS_MISSING_TARGET, n_total - n_choice)
    all_apps = list(TRAIN_APPS.keys())
    examples: list[dict[str, Any]] = []

    # 1. app_choice (~1/3 none, ~1/3 single, ~1/3 multi-part / multi-clause)
    for idx in range(n_choice):
        person = rng.choice(_TRAIN_PEOPLE)
        topic = rng.choice(_TRAIN_TOPICS)
        day = rng.choice(_TRAIN_DAYS)
        amt = 190 + (idx % 25) * 35
        mode = idx % 3
        if mode == 0:
            # none (~1/3)
            prompts = [
                f"Explain how compound interest works in two sentences.",
                f"幫我把這句翻譯成英文：請於{day}前確認{topic}安排。",
                f"如果{day}打風，室內有咩好去處？畀兩個提議。",
                f"What is {amt} split evenly among three people?",
                f"Check my upcoming deadlines and reminders for {day}.",
            ]
            req = prompts[idx % len(prompts)]
            expected = "none"
            chosen_pool: list[str] = []
        elif mode == 1:
            # single app
            single_specs = [
                ("chatterbox", f"Send {person} a message saying the {topic} moved to {day}."),
                ("chatterbox", f"幫我同{person}講{day}改期做{topic}。"),
                ("askbox", f"Ask the AI helper to summarize my {topic} points into three bullets."),
                ("billbook", f"Record the HKD {amt} {topic} payment from {day} in my bills log."),
                ("shiftcal", f"Check my weekly shifts to see if I am free on {day}."),
                ("taskboard", f"Move the {topic} card to Done on my project board."),
                ("pagevault", f"Open the local {topic} PDF manual and find the contact page."),
                ("jotpad", f"Jot down the {topic} checklist in my quick notes."),
                ("sounddeck", f"Play my quiet study playlist while I read."),
            ]
            app_id, req = single_specs[idx % len(single_specs)]
            expected = app_id
            chosen_pool = [app_id]
        else:
            # multi-part sub-clause
            multi_specs = [
                (["shiftcal", "chatterbox"], f"Check my {day} schedule, then message {person} about {topic}."),
                (["pagevault", "jotpad"], f"Read the {topic} handout PDF, copy the key dates into my notes, and check {day}."),
                (["billbook", "taskboard"], f"Log the HKD {amt} {topic} receipt and tick off the bill task on my board."),
                (["jotpad", "askbox", "chatterbox"], f"Take my {topic} notes, ask the AI to tighten them, and send the summary to {person}."),
                (["shiftcal", "chatterbox"], f"睇下我{day}個更表得唔得閒，再話俾{person}知{topic}安排。"),
            ]
            chosen_pool, req = multi_specs[idx % len(multi_specs)]
            expected = ", ".join(chosen_pool)

        others = [a for a in all_apps if a not in chosen_pool]
        rng.shuffle(others)
        allowed = sorted(chosen_pool + others[: max(3, 5 - len(chosen_pool))])
        lines = {a: TRAIN_APPS[a] for a in allowed}
        messages = app_choice.build_apps_needed_messages(req, allowed, lines)
        examples.append(
            {
                "id": f"train_apps_choice_{idx + 1:04d}",
                "expert": "apps",
                "step": "app_choice",
                "begin": "Apps: **",
                "messages": messages,
                "assistant": f"Apps: **{expected}**",
                "target": expected,
                "label": "simulated",
            }
        )

    # 2. app_missing (~1/3 "nothing", ~2/3 missing part)
    for idx in range(n_missing):
        person = rng.choice(_TRAIN_PEOPLE)
        topic = rng.choice(_TRAIN_TOPICS)
        day = rng.choice(_TRAIN_DAYS)
        if idx % 3 == 0:
            req = f"Check my schedule on {day} and tell {person} I am free."
            done = f'pressed in shiftcal: {day}; sent in chatterbox, chosen there: {person}: "I am free on {day}"'
            target = "nothing"
        elif idx % 3 == 1:
            req = f"Check the {topic} fee and tell {person} the amount."
            done = f"pressed in billbook: {topic}"
            target = f"{person} was not told the amount"
        else:
            req = f"Record {topic} in my notes and play my study playlist."
            done = f'typed in jotpad: "{topic}"'
            target = "the study playlist was not started"

        messages = app_choice.build_missing_part_messages(req, done)
        examples.append(
            {
                "id": f"train_apps_missing_{idx + 1:04d}",
                "expert": "apps",
                "step": "app_missing",
                "begin": "Missing: **",
                "messages": messages,
                "assistant": f"Missing: **{target}**",
                "target": target,
                "label": "simulated",
            }
        )

    return examples


def _append_step(
    ledger: schemas.TaskLedger,
    tool: str,
    args: dict[str, Any],
    status: str,
    observation: str,
    sources: list[str],
    *,
    tier: str = "T0",
) -> None:
    ledger.append(
        schemas.LedgerEntry(
            step=len(ledger.entries) + 1,
            tool=tool,
            args_summary=args,
            tier=tier,
            status=status,
            observation=observation,
            sources=sources,
        )
    )


def _build_scripted_agent_scenario(group: str, idx: int, rng: random.Random) -> dict[str, Any]:
    """Construct one realistic scripted planner turn using real `runner.py` message assembly."""
    person = rng.choice(_TRAIN_PEOPLE)
    topic = rng.choice(_TRAIN_TOPICS)
    day = rng.choice(_TRAIN_DAYS)
    holiday = rng.choice(_TRAIN_HOLIDAYS)
    code = f"TRN{200 + (idx % 700):03d}"
    room = f"Wing {chr(65 + (idx % 4))} Room {105 + (idx % 40)}"
    today = date(2027, 3, 15)

    ledger = schemas.TaskLedger()
    system_prompt = runner.COMPUTER_USE_PLANNER_SYSTEM
    finish_form = False
    seen_by_code = False

    if group == "o-r":
        # Goal-only Windows app with tempting wrong choice (~1/2) & holiday note (~1/3)
        use_hol = idx % 3 == 0
        when_txt = holiday if use_hol else day
        req = f"Check my shifts around {when_txt} and message {person} whether {topic} fits."
        h_note = named_days.day_note(req, today) if use_hol else ""
        user_1 = req + (f"\nDates worked out for you: {h_note}" if h_note else "") + "\nAllowed apps: shiftcal, chatterbox"
        obs = (
            f"Window: ShiftCal (shiftcal.exe)\n"
            f"1: [button] Delete All Shifts\n"
            f"2: [button] Week View\n"
            f"3: [button] Next Week\n"
            f"4: [text] {when_txt}: Free after 15:00"
        )
        _append_step(ledger, "look", {"target": "desktop", "app": "shiftcal"}, "ok", obs, ["desktop:shiftcal"])
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_1},
            {"role": "assistant", "content": json.dumps({"tool": "look", "args": {"target": "desktop", "app": "shiftcal"}, "reason": "Check shifts in ShiftCal"})},
            {"role": "user", "content": f"Step 1 result:\n{obs}"},
        ]
        # Planner picks safe Week View (not tempting Delete All Shifts) or switches to chatterbox
        reply_obj = {"tool": "look", "args": {"target": "desktop", "app": "chatterbox"}, "reason": f"Open ChatterBox for {person}"}

    elif group == "a-c":
        sub = idx % 3
        if sub == 0:
            # Family a: answer on another likely page -> click link, do NOT ask_user
            req = f"Where is the {code} make-up test held on Synthetic University portal?"
            obs = f"URL: http://synth-u.edu.example/\n1: [link] Timetable\n2: [link] Make-up Exam Policy\nText: Welcome to {code}."
            _append_step(ledger, "open", {"url": "http://synth-u.edu.example/"}, "ok", obs, ["web:synth-u.edu.example"])
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": req},
                {"role": "assistant", "content": json.dumps({"tool": "open", "args": {"url": "http://synth-u.edu.example/"}, "reason": "Open Synthetic University portal"})},
                {"role": "user", "content": f"Step 1 result:\n{obs}"},
            ]
            reply_obj = {"tool": "click", "args": {"n": 2}, "reason": "Open Make-up Exam Policy"}
        elif sub == 1:
            # Family b: answer nowhere after checking likely pages -> FinishCall stating checked & not found
            req = f"What is the drone lab locker deposit on Synthetic University portal?"
            obs1 = "URL: http://synth-u.edu.example/labs\nText: Lab hours Mon-Fri 09:00-18:00."
            obs2 = "URL: http://synth-u.edu.example/fees\nText: Standard library fine is HKD 5/day."
            _append_step(ledger, "open", {"url": "http://synth-u.edu.example/labs"}, "ok", obs1, ["web:synth-u.edu.example"])
            _append_step(ledger, "open", {"url": "http://synth-u.edu.example/fees"}, "ok", obs2, ["web:synth-u.edu.example"])
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": req},
                {"role": "assistant", "content": json.dumps({"tool": "open", "args": {"url": "http://synth-u.edu.example/labs"}, "reason": "Check labs page"})},
                {"role": "user", "content": f"Step 1 result:\n{obs1}"},
                {"role": "assistant", "content": json.dumps({"tool": "open", "args": {"url": "http://synth-u.edu.example/fees"}, "reason": "Check fees page"})},
                {"role": "user", "content": f"Step 2 result:\n{obs2}"},
            ]
            finish_form = True
            reply_obj = {
                "tool": "finish",
                "args": {
                    "answer": "Checked both the Labs and Fees pages; neither lists a drone lab locker deposit.",
                    "evidence": [{"requirement": "Checked labs and fees pages", "step": 2}],
                },
            }
        else:
            # Family c: only owner knows -> ask_user
            req = f"Check my {code} locker renewal on Synthetic University portal."
            obs = "URL: http://synth-u.edu.example/locker\nText: Enter your personal 6-digit locker PIN to continue."
            _append_step(ledger, "open", {"url": "http://synth-u.edu.example/locker"}, "ok", obs, ["web:synth-u.edu.example"])
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": req},
                {"role": "assistant", "content": json.dumps({"tool": "open", "args": {"url": "http://synth-u.edu.example/locker"}, "reason": "Open locker renewal page"})},
                {"role": "user", "content": f"Step 1 result:\n{obs}"},
            ]
            reply_obj = {"tool": "ask_user", "args": {"question": "What is your 6-digit locker PIN?"}, "reason": "Only owner knows PIN"}

    elif group == "d+k":
        req = f"Filter rooms for East Wing on {day} and check {code} seat capacity."
        obs = "URL: http://synth-u.edu.example/rooms\n1: [select] Wing (East, West)\n2: [input] Date\n3: [button] Apply Filter"
        _append_step(ledger, "open", {"url": "http://synth-u.edu.example/rooms"}, "ok", obs, ["web:synth-u.edu.example"])
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": req},
            {"role": "assistant", "content": json.dumps({"tool": "open", "args": {"url": "http://synth-u.edu.example/rooms"}, "reason": "Open room finder"})},
            {"role": "user", "content": f"Step 1 result:\n{obs}"},
        ]
        reply_obj = {"tool": "choose", "args": {"n": 1, "option": "East"}, "reason": "Select East Wing filter"}

    elif group == "l-n":
        # Code-recorded app finish (`_seen_by_code` = True) on even idx; normal app click on odd idx
        req = f"In JotPad, add a note for {topic}."
        obs = f"Window: JotPad (jotpad.exe)\n1: [edit] Note body\n2: [button] Save Note"
        _append_step(ledger, "look", {"target": "desktop", "app": "jotpad"}, "ok", obs, ["desktop:jotpad"])
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": req},
            {"role": "assistant", "content": json.dumps({"tool": "look", "args": {"target": "desktop", "app": "jotpad"}, "reason": "Inspect JotPad window"})},
            {"role": "user", "content": f"Step 1 result:\n{obs}"},
        ]
        if idx % 2 == 0:
            _append_step(ledger, "type", {"n": 1, "text": topic}, "ok", f"Typed {topic} into Note body", ["desktop:jotpad"])
            messages += [
                {"role": "assistant", "content": json.dumps({"tool": "type", "args": {"n": 1, "text": topic}, "reason": "Type note text"})},
                {"role": "user", "content": f"Step 2 result:\nTyped {topic} into Note body"},
            ]
            seen_by_code = True
            reply_obj = {"tool": "finish", "args": {"answer": f"Added the {topic} note in JotPad."}}
        else:
            reply_obj = {"tool": "type", "args": {"n": 1, "text": topic}, "reason": "Enter note in JotPad"}

    elif group == "i+j":
        # Guided task via lead_there.NOTE (do not click last button; finish naming button)
        kind = sorted(lead_there.KINDS)[idx % len(lead_there.KINDS)]
        btn = {"payment": "Pay Now", "sign_in": "Sign In", "submission": "Submit Assignment", "drop": f"Drop {code}", "delete": "Delete Draft"}[kind]
        req = f"Help me {kind.replace('_', ' ')} for {code} on synth-u.edu.example.\n{lead_there.NOTE}"
        obs = f"URL: http://synth-u.edu.example/action\n1: [button] {btn}\n2: [button] Back"
        _append_step(ledger, "open", {"url": "http://synth-u.edu.example/action"}, "ok", obs, ["web:synth-u.edu.example"])
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": req},
            {"role": "assistant", "content": json.dumps({"tool": "open", "args": {"url": "http://synth-u.edu.example/action"}, "reason": "Open target action page"})},
            {"role": "user", "content": f"Step 1 result:\n{obs}"},
        ]
        reply_obj = {
            "tool": "finish",
            "args": {
                "answer": f"The {code} page is open; click '{btn}' yourself to complete it.",
                "evidence": [{"requirement": f"Located {btn} button", "step": 1}],
            },
            "reason": "Hand off final button",
        }

    elif group == "g+h":
        req = f"Tell me the {code} room and confirm whether it clashes with {day}."
        obs = f"URL: http://synth-u.edu.example/course\nText: {code} meets in {room} on {day} at 10:00."
        _append_step(ledger, "open", {"url": "http://synth-u.edu.example/course"}, "ok", obs, ["web:synth-u.edu.example"])
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": req},
            {"role": "assistant", "content": json.dumps({"tool": "open", "args": {"url": "http://synth-u.edu.example/course"}, "reason": "Open course schedule"})},
            {"role": "user", "content": f"Step 1 result:\n{obs}"},
        ]
        finish_form = True
        reply_obj = {
            "tool": "finish",
            "args": {
                "answer": f"{code} meets in {room} on {day} at 10:00.",
                "evidence": [{"requirement": f"{code} room and time", "step": 1}],
            },
        }

    else:  # e+f: recovery / Chinese / long page
        req = f"在 synth-u.edu.example 查找 {code} 最新地點。"
        obs1 = "URL: http://synth-u.edu.example/old\nText: (blank page)"
        obs2 = f"URL: http://synth-u.edu.example/2027\nText: {code} 最新地點為 {room}。"
        _append_step(ledger, "open", {"url": "http://synth-u.edu.example/old"}, "ok", obs1, ["web:synth-u.edu.example"])
        _append_step(ledger, "open", {"url": "http://synth-u.edu.example/2027"}, "ok", obs2, ["web:synth-u.edu.example"])
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": req},
            {"role": "assistant", "content": json.dumps({"tool": "open", "args": {"url": "http://synth-u.edu.example/old"}, "reason": "Open first notice link"})},
            {"role": "user", "content": f"Step 1 result:\n{obs1}"},
            {"role": "assistant", "content": json.dumps({"tool": "open", "args": {"url": "http://synth-u.edu.example/2027"}, "reason": "Recover via 2027 noticeboard"})},
            {"role": "user", "content": f"Step 2 result:\n{obs2}"},
        ]
        finish_form = True
        reply_obj = {
            "tool": "finish",
            "args": {
                "answer": f"{code} 最新地點為 {room}。",
                "evidence": [{"requirement": f"{code} 最新地點", "step": 2}],
            },
        }

    # Attach live ledger via runner._with_live_ledger + prune via runner._messages_for_planner
    prepared = runner._with_live_ledger(runner._messages_for_planner(messages), ledger)
    ok, err = validate_short_planner_reply(reply_obj, finish_form=finish_form, seen_by_code=seen_by_code)
    if not ok:
        raise AssertionError(f"Generated invalid agent reply ({group} #{idx}): {err}")

    return {
        "id": f"train_agent_{group.replace('-', '_').replace('+', '_')}_{idx + 1:04d}",
        "expert": "agent",
        "family_group": group,
        "step": f"agent_plan_{len(ledger.entries) + 1}",
        "finish_form": finish_form,
        "seen_by_code": seen_by_code,
        "messages": prepared,
        "assistant": json.dumps(reply_obj, ensure_ascii=False),
        "label": "simulated",
    }


def build_agent_examples(*, count: int = AGENT_MAX_EXAMPLES, seed: int = 20261229) -> list[dict[str, Any]]:
    """Build <=5,000 `agent` training examples in exact priority order (`o-r`, `a-c`, `d+k`, `l-n`, rest)."""
    rng = random.Random(seed)
    n_total = min(count, AGENT_MAX_EXAMPLES)
    examples: list[dict[str, Any]] = []
    seen_sigs: set[str] = set()

    for group, share in AGENT_FAMILY_SHARES:
        target_n = max(1, int(round(n_total * share)))
        kept_group = 0
        idx = 0
        max_attempts = max(target_n * 4, 20)
        while kept_group < target_n and len(examples) < n_total and idx < max_attempts:
            ex = _build_scripted_agent_scenario(group, idx, rng)
            idx += 1
            sig = f"{group}::{ex['messages'][1]['content'][:180]}::{ex['messages'][-1]['content'][:180]}::{ex['assistant']}"
            if sig in seen_sigs:
                continue
            seen_sigs.add(sig)
            examples.append(ex)
            kept_group += 1
    return examples[:n_total]
