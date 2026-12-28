"""Synthetic training data maker for the `chat` expert (`chat_group` and `chat_action` ONLY).

Target: <=1,500 kept.
Captures exact live prompts by calling `secretary/chat/ai_router.route` with a recording model
stand-in so every system prompt, canary, group numbering (1-10, conditional 11/12, 14, 13 last),
and second-look schema (`NotHealthPick`, `PlainGroupPick`, `GroupPick`) matches live code 100%.

- Allocates ~1/2 of examples to the 3 non-passing groups: `calendar_and_tasks`, `mail`, `settings`.
- Varies `allowed_apps` (group 11) and `friends` (group 12) on/off, plus second looks.
- NEVER reads or trains on `eval/chat_understanding/dev_train_sharegpt.jsonl`.
"""
from __future__ import annotations

import json
import random
from typing import Any

from secretary.chat import ai_router

CHAT_MAX_EXAMPLES = 1500
FOCUS_GROUPS = ("calendar_and_tasks", "mail", "settings")


def _group_number_for(group_key: str) -> int:
    if group_key == "pc_apps":
        return ai_router.PC_APPS
    if group_key == "friends":
        return ai_router.FRIENDS
    if group_key == "health":
        return ai_router.HEALTH
    if group_key == "this_pc":
        return ai_router.THIS_PC
    for idx, (k, _desc) in enumerate(ai_router.GROUPS, 1):
        if k == group_key:
            return idx
    return len(ai_router.GROUPS)  # something_bigger


class _RecordingRouterLLM:
    """Stand-in LLM that returns the scripted gold pick and records exact `chat_group` & `chat_action` calls."""

    def __init__(self, *, group_key: str, action_number: int = 1, words: list[str] | None = None, trigger_health_second_look: bool = False) -> None:
        self.group_key = group_key
        self.action_number = action_number
        self.words = list(words or [])
        self.trigger_health_second_look = trigger_health_second_look
        self._group_calls = 0
        self.recorded: list[dict[str, Any]] = []

    def complete_json(self, *, system: str, user: str, schema: Any, step: str, private: bool = True, max_tokens: int = 120):
        if step == "chat_group":
            self._group_calls += 1
            if self._group_calls == 1 and self.trigger_health_second_look:
                num = ai_router.HEALTH
            else:
                num = _group_number_for(self.group_key)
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
            obj = schema(action_number=self.action_number, words=self.words)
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
        raise AssertionError(f"Unexpected step during chat recording: {step}")


def _scenario_bank() -> list[tuple[str, int, list[str], str, bool]]:
    """(group_key, action_number, words, template, trigger_health_second_look)."""
    return [
        # --- ~1/2 focus groups: calendar_and_tasks, mail, settings ---
        ("calendar_and_tasks", 1, ["{day}"], "What do I have scheduled on {day}?", False),
        ("calendar_and_tasks", 1, ["{day}"], "幫我睇下{day}有冇預約或者會議。", False),
        ("calendar_and_tasks", 2, ["{topic}"], "Add a reminder for {day} to finish {topic}.", False),
        ("calendar_and_tasks", 2, ["{topic}"], "下個禮拜{day}提我處理{topic}。", False),
        ("calendar_and_tasks", 1, ["{day}"], "Check if {day} afternoon is free on my timetable.", False),
        ("mail", 1, ["{topic}"], "Find any emails about {topic} from this week.", False),
        ("mail", 1, ["{topic}"], "幫我搜尋有關{topic}嘅最新電郵。", False),
        ("mail", 2, ["{person}"], "Draft a short reply email to {person} about {topic}.", False),
        ("mail", 1, ["{topic}"], "Check my inbox for {topic} receipts.", False),
        ("mail", 1, ["{person}"], "有冇收到{person}寄嚟關於{topic}嘅 email？", False),
        ("settings", 1, ["digest"], "Change my morning digest time to 8:00 AM.", False),
        ("settings", 1, ["offline"], "Turn on offline mode for now.", False),
        ("settings", 1, ["語言"], "把助理回覆語言改為繁體中文。", False),
        ("settings", 1, ["語音"], "幫我熄咗語音回覆功能。", False),
        # --- other groups (11, 12, 13, 14, remaining) ---
        ("this_pc", 1, ["{file}"], "Find {file} in my Downloads folder on this PC.", False),
        ("this_pc", 1, ["{file}"], "幫我睇下電腦桌面個 {file} 喺邊。", False),
        ("pc_apps", 1, ["{person}"], "Open ChatterBox and tell {person} about {topic}.", False),
        ("friends", 1, ["{person}"], "Ask my connected friend {person} if they are free on {day}.", False),
        ("health", 1, ["sleep"], "Show my sleep log from my health vault.", False),
        ("small_talk", 1, [], "My shoulders are aching after carrying boxes all afternoon.", True),
        ("notes_files", 1, ["{topic}"], "Search my study notes for {topic}.", False),
        ("website", 1, ["{topic}"], "Open synth-u.edu.example and check {topic} hours.", False),
        ("scam_check", 1, ["SMS"], "Check if this SMS asking for a parcel fee is a scam.", False),
        ("correction_undo", 1, ["undo"], "Undo the last task you created.", False),
        ("app_help", 1, ["help"], "How does the privacy mode work in this assistant?", False),
        ("something_bigger", 1, ["{topic}"], "Compare my {topic} notes with the portal timetable.", False),
    ]


_PEOPLE = ("Winnie", "Marcus", "Kelvin", "Sonia", "Gavin", "Raymond")
_TOPICS = ("aircon service", "rent receipt", "chemistry lab", "insurance claim", "choir rehearsal", "essay outline")
_DAYS = ("Tuesday", "Thursday", "Friday", "Saturday", "Monday")
_FILES = ("notes_march.pdf", "receipt_04.png", "budget_q2.xlsx", "slides_draft.pptx")


def build_chat_examples(*, count: int = CHAT_MAX_EXAMPLES, seed: int = 20261229) -> list[dict[str, Any]]:
    """Capture <=1,500 `chat_group` & `chat_action` examples via live `ai_router.route`."""
    rng = random.Random(seed)
    n_total = min(count, CHAT_MAX_EXAMPLES)
    bank = _scenario_bank()
    focus_bank = [b for b in bank if b[0] in FOCUS_GROUPS]
    other_bank = [b for b in bank if b[0] not in FOCUS_GROUPS]

    examples: list[dict[str, Any]] = []
    idx = 0
    while len(examples) < n_total and idx < n_total * 2:
        # ~1/2 from focus groups (calendar_and_tasks, mail, settings)
        use_focus = (idx % 2 == 0)
        pool = focus_bank if use_focus else other_bank
        group_key, action_num, word_tpls, msg_tpl, second_look = pool[(idx // 2) % len(pool)]
        slots = {
            "person": rng.choice(_PEOPLE),
            "topic": rng.choice(_TOPICS),
            "day": rng.choice(_DAYS),
            "file": rng.choice(_FILES),
        }
        msg = msg_tpl.format(**slots)
        words = [w.format(**slots) for w in word_tpls]

        # Vary group 11 (apps) and group 12 (friends) on/off
        apps_on = (group_key == "pc_apps") or (idx % 3 == 0)
        friends_on = (group_key == "friends") or (idx % 4 == 0)
        allowed_apps = ["chatterbox", "billbook"] if apps_on else []
        app_about = {"chatterbox": "messages with colleagues", "billbook": "monthly bills"} if apps_on else {}

        rec_llm = _RecordingRouterLLM(
            group_key=group_key,
            action_number=action_num,
            words=words,
            trigger_health_second_look=second_look,
        )
        # Skip small_talk LLM reply path by catching only chat_group / chat_action
        try:
            ai_router.route(
                rec_llm,
                msg,
                allowed_apps=allowed_apps,
                app_about=app_about,
                friends=friends_on,
                student=(idx % 2 == 0),
            )
        except Exception:  # noqa: BLE001 - small_talk/follow-up may call chat_smalltalk which is intentionally not recorded
            pass

        for rec in rec_llm.recorded:
            if len(examples) >= n_total:
                break
            examples.append(
                {
                    "id": f"train_chat_{len(examples) + 1:04d}",
                    "expert": "chat",
                    "step": rec["step"],
                    "group": group_key,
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
