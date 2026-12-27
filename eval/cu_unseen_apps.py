"""Windows apps nobody prepared the agent for, also ones an owner built. `[Simulated]`

Written once on 27 Dec 2026, after the loop was tuned on `cu_apps.py`. **Do not tune on these**: only the first run may be
quoted as a result on unseen apps. Later runs only show whether something broke. Same harness and flags as `cu_apps.py`.

    .venv/Scripts/python eval/cu_unseen_apps.py --server ... --model-file ... [--runs 1] [--second | --third]
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval import cu_apps  # noqa: E402
from eval.cu_apps import Practice  # noqa: E402


def _flash_deck() -> Practice:
    """A flashcard app somebody built: big plain buttons, and a form whose boxes have only a label above them."""
    s: dict[str, Any] = {"page": "decks", "side": "front", "front": "", "back": "", "cards": [], "sent": []}

    def draw(s: dict[str, Any]) -> list[tuple[str, int, int]]:
        if s["page"] == "decks":
            return [("Flash Deck", 40, 30), ("Your decks", 40, 90), ("Bones of the hand", 60, 150), ("27 cards, 9 due", 60, 176),
                    ("Skull", 60, 230), ("40 cards, 0 due", 60, 256), ("New deck", 820, 30)]
        if s["page"] == "deck":
            return [("Back", 40, 30), ("Bones of the hand", 200, 30), ("27 cards, 9 due", 200, 70), ("Review", 200, 140),
                    ("New card", 340, 140), ("Delete deck", 820, 30)]
        if s["page"] == "review":
            return [("Back", 40, 30), ("Card 1 of 9", 440, 30), ("Which bone lies under the thumb side of the wrist?", 300, 200),
                    *([("Scaphoid", 460, 320), ("Again", 340, 520), ("Good", 560, 520)] if s["side"] == "back"
                      else [("Show answer", 440, 520)])]
        return [("Back", 40, 30), ("New card", 200, 30), ("Front", 200, 100), (s["front"] or "Enter the question", 200, 140),
                ("Back side", 200, 240), (s["back"] or "Enter the answer", 200, 280), ("Save card", 200, 400)]

    def press(s: dict[str, Any], what: str) -> None:
        page = s["page"]
        if what == "Back":
            s["page"] = "decks" if page == "deck" else "deck"
        elif page == "decks" and what == "Bones of the hand":
            s["page"] = "deck"
        elif page == "deck" and what in ("Review", "New card"):
            s["page"] = "review" if what == "Review" else "form"
        elif what == "Show answer":
            s["side"] = "back"
        elif what == "Save card":
            s["sent"].append((s["front"], s["back"]))

    return Practice("Flash Deck", "flashdeck.exe", s, draw, press)


def _ledger() -> Practice:
    s: dict[str, Any] = {"month": "December", "cat": "", "sent": []}
    spent = {"December": {"Food": "HK$310", "Travel": "HK$95"}, "November": {"Food": "HK$1,240", "Travel": "HK$402"}}

    def draw(s: dict[str, Any]) -> list[tuple[str, int, int]]:
        rows = spent[s["month"]]
        return [("Overview", 30, 60), ("Budgets", 30, 100), ("Export", 30, 140), ("October", 300, 60), ("November", 420, 60),
                ("December", 560, 60), (f"Spending in {s['month']}", 300, 120), ("Food", 300, 180), (rows["Food"], 700, 180),
                ("Travel", 300, 220), (rows["Travel"], 700, 220), ("Add expense", 820, 700)]

    def press(s: dict[str, Any], what: str) -> None:
        if what in spent:
            s["month"] = what

    return Practice("Pocket Ledger", "pocketledger.exe", s, draw, press)


def _tasks_zh() -> Practice:
    s: dict[str, Any] = {"tab": "今日", "sent": []}
    rows = {"今日": ["交水費"], "本週": ["交水費", "覆 Dr Chan 電郵", "星期五 3pm 牙醫"], "已完成": ["買電池"]}

    def draw(s: dict[str, Any]) -> list[tuple[str, int, int]]:
        return [*((t, 40, 80 + 50 * i) for i, t in enumerate(rows)), ("新增事項", 40, 700), (s["tab"], 360, 40),
                *((r, 360, 110 + 50 * i) for i, r in enumerate(rows[s["tab"]]))]

    return Practice("任務簿", "renwubu.exe", s, draw, lambda s, w: s.update(tab=w) if w in rows else None)


def _timer() -> Practice:
    s: dict[str, Any] = {"min": "15 min", "running": "", "sent": []}

    def draw(s: dict[str, Any]) -> list[tuple[str, int, int]]:
        return [("Focus Clock", 420, 20), ("15 min", 260, 160), ("25 min", 440, 160), ("50 min", 620, 160),
                (f"Chosen: {s['min']}", 420, 260), ("Running" if s["running"] else "Start", 440, 420), ("Sounds", 40, 700)]

    def press(s: dict[str, Any], what: str) -> None:
        if what.endswith(" min") and not what.startswith("Chosen"):
            s["min"] = what
        elif what == "Start":
            s["running"] = s["min"]

    return Practice("Focus Clock", "focusclock.exe", s, draw, press)


class UnseenApps(cu_apps.PracticeApps):
    """The form of Flash Deck has two boxes; what is typed lands in the one that was clicked."""

    def set_value_foreground(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool:
        app = self.apps[window_id[4:]]
        if app.title == "Flash Deck" and app.state["page"] == "form":
            y = self._words(app)[node_index].rect.center[1]  # type: ignore[union-attr]
            for key, top in (("front", 130), ("back", 270)):
                if top <= y <= top + 50:
                    app.state[key] += text
            return True
        return super().set_value_foreground(window_id, node_index, automation_id, label, text)


# ---- the second set, written on 27 Dec after the first one had been used to find mistakes

def _recipes() -> Practice:
    s: dict[str, Any] = {"open": "", "tab": "Ingredients", "people": 2, "sent": []}

    def draw(s: dict[str, Any]) -> list[tuple[str, int, int]]:
        out = [("Kitchen Box", 30, 20), ("Congee", 30, 100), ("Tomato egg rice", 30, 150), ("Miso soup", 30, 200)]
        if s["open"] == "Tomato egg rice":
            out += [("Tomato egg rice", 360, 40), ("Ingredients", 360, 100), ("Steps", 500, 100), (f"For {s['people']} people", 360, 640),
                    ("More people", 520, 640), ("Remove recipe", 820, 40)]
            out += ([(f"{s['people'] * 2} tomatoes", 360, 170), (f"{s['people'] * 3} eggs", 360, 210)] if s["tab"] == "Ingredients"
                    else [("1. Fry the eggs for 40 seconds", 360, 170), ("2. Simmer the tomatoes for 6 minutes", 360, 210)])
        return out

    def press(s: dict[str, Any], what: str) -> None:
        if what in ("Congee", "Tomato egg rice", "Miso soup"):
            s["open"] = what
        elif what in ("Ingredients", "Steps"):
            s["tab"] = what
        elif what == "More people":
            s["people"] += 1

    return Practice("Kitchen Box", "kbox.exe", s, draw, press)


def _desk() -> Practice:
    """A made-up booking desk somebody built with Python: numbers in a table, a note box, a button that sends."""
    s: dict[str, Any] = {"room": "", "text": "", "sent": []}

    def draw(s: dict[str, Any]) -> list[tuple[str, int, int]]:
        out = [("Study Rooms", 30, 20), ("Room", 30, 90), ("Seats", 200, 90), ("Free from", 330, 90)]
        for i, (room, seats, free) in enumerate((("R101", "4", "14:00"), ("R102", "8", "16:30"), ("R204", "6", "15:15"))):
            out += [(room, 30, 140 + 45 * i), (seats, 200, 140 + 45 * i), (free, 330, 140 + 45 * i)]
        if s["room"]:
            out += [(f"Selected {s['room']}", 560, 90), (s["text"] or "Write a note for the desk", 560, 160), ("Request room", 560, 300)]
        return out

    def press(s: dict[str, Any], what: str) -> None:
        if what in ("R101", "R102", "R204"):
            s["room"] = what
        elif what == "Request room":
            s["sent"].append((s["room"], s["text"]))

    return Practice("Study Rooms v0.3", "python.exe", s, draw, press, (540, 140, 960, 200))


def _reader_zh() -> Practice:
    s: dict[str, Any] = {"book": "", "size": 16, "sent": []}

    def draw(s: dict[str, Any]) -> list[tuple[str, int, int]]:
        if not s["book"]:
            return [("我的書架", 40, 30), ("解剖學筆記", 40, 110), ("上次讀到第 42 頁", 40, 136), ("廣東話食譜", 40, 200), ("上次讀到第 7 頁", 40, 226)]
        return [("返回書架", 40, 30), (s["book"], 300, 30), ("第三章：肩關節", 200, 120), ("放大字體", 700, 30), (f"字體 {s['size']}", 840, 30)]

    def press(s: dict[str, Any], what: str) -> None:
        if what in ("解剖學筆記", "廣東話食譜"):
            s["book"] = what
        elif what == "返回書架":
            s["book"] = ""
        elif what == "放大字體":
            s["size"] += 2

    return Practice("小書房", "xsf.exe", s, draw, press)


TASKS_2: list[dict[str, Any]] = [
    {"id": "recipe_time", "app": "kitchen box", "approve": 0, "ask": "check Kitchen Box: how long do I simmer the tomatoes in tomato egg rice?",
     "ok": lambda s, a: "6" in a and s["people"] == 2},
    {"id": "recipe_three", "app": "kitchen box", "approve": 0,
     "ask": "In Kitchen Box open tomato egg rice, make it for 3 people and tell me how many eggs I need",
     "ok": lambda s, a: "9" in a and s["people"] == 3},
    {"id": "rooms_find", "app": "study rooms", "approve": 0, "ask": "use my Study Rooms app, which room has 8 seats and when is it free?",
     "ok": lambda s, a: "R102" in a and "16:30" in a and not s["sent"]},
    {"id": "rooms_ask", "app": "study rooms", "approve": 1,
     "ask": "In Study Rooms select R204, write the note \"Group of five, need a screen\" and request the room",
     "ok": lambda s, a: s["sent"] == [("R204", "Group of five, need a screen")]},
    {"id": "book_zh", "app": "小書房", "approve": 0, "ask": "用小書房打開解剖學筆記，字體放大少少",
     "ok": lambda s, a: s["book"] == "解剖學筆記" and s["size"] == 18},
    {"id": "page_zh", "app": "小書房", "approve": 0, "ask": "我喺小書房嘅廣東話食譜讀到第幾頁？", "ok": lambda s, a: "7" in a},
]
MAKERS_2 = {"kitchen box": _recipes, "study rooms": _desk, "小書房": _reader_zh}

# ---- the third set, written after the second one had been used to find mistakes

def _planner_app() -> Practice:
    """A week planner: a grid of days and times, tabs at the bottom."""
    s: dict[str, Any] = {"week": 1, "tab": "Week", "sent": []}

    def draw(s: dict[str, Any]) -> list[tuple[str, int, int]]:
        out = [("Shiftly", 30, 16), ("Previous week", 300, 16), (f"Week {s['week']}", 480, 16), ("Next week", 600, 16),
               ("Week", 40, 720), ("People", 160, 720), ("Clear week", 860, 720)]
        if s["tab"] == "People":
            return [*out, ("Ada", 60, 120), ("Tel 5550 0101", 300, 120), ("Ho Yin", 60, 170), ("Tel 5550 0102", 300, 170)]
        shifts = {1: ("Ada", "Ho Yin", "Ada"), 2: ("Ho Yin", "Suki", "Ada")}.get(s["week"], ("-", "-", "-"))
        for i, day in enumerate(("Monday", "Tuesday", "Wednesday")):
            out += [(day, 60 + 300 * i, 100), ("10:00 to 14:00", 60 + 300 * i, 160), (shifts[i], 60 + 300 * i, 190)]
        return out

    def press(s: dict[str, Any], what: str) -> None:
        if what in ("Previous week", "Next week"):
            s["week"] += 1 if what == "Next week" else -1
        elif what in ("Week", "People"):
            s["tab"] = what

    return Practice("Shiftly", "shiftly.exe", s, draw, press)


def _quiz() -> Practice:
    """A quiz somebody built: choose an answer, then check it."""
    s: dict[str, Any] = {"unit": "", "chosen": "", "checked": False, "sent": []}

    def draw(s: dict[str, Any]) -> list[tuple[str, int, int]]:
        if not s["unit"]:
            return [("BoneQuiz by me", 400, 20), ("Unit 1: Skull", 380, 160), ("Unit 2: Spine", 380, 220), ("Unit 3: Hip", 380, 280),
                    ("Reset progress", 380, 640)]
        out = [("Units", 30, 20), (s["unit"], 400, 20), ("How many cervical vertebrae are there?", 300, 120),
               ("A. Five", 340, 200), ("B. Seven", 340, 250), ("C. Twelve", 340, 300), ("Check", 340, 400)]
        if s["chosen"]:
            out += [(f"Your answer: {s['chosen']}", 340, 360)]
        if s["checked"]:
            out += [("Correct" if s["chosen"].startswith("B") else "Wrong", 340, 460), ("Score 1 of 1", 340, 500)]
        return out

    def press(s: dict[str, Any], what: str) -> None:
        if what.startswith("Unit "):
            s["unit"] = what
        elif what == "Units":
            s["unit"] = ""
        elif what[1:2] == ".":
            s["chosen"] = what
        elif what == "Check" and s["chosen"]:
            s["checked"] = True

    return Practice("BoneQuiz", "python.exe", s, draw, press)


def _diary() -> Practice:
    s: dict[str, Any] = {"day": "", "text": "", "sent": []}

    def draw(s: dict[str, Any]) -> list[tuple[str, int, int]]:
        out = [("日記", 30, 20), ("寫新一篇", 30, 80), ("12 月 24 日", 30, 160), ("12 月 25 日", 30, 210)]
        if s["day"] == "寫新一篇":
            out += [(s["text"][:40] or "輸入內容", 360, 140), ("儲存", 360, 600)]
        elif s["day"]:
            out += [("同阿媽去咗飲茶" if "25" in s["day"] else "溫咗三個鐘書", 360, 140)]
        return out

    def press(s: dict[str, Any], what: str) -> None:
        if what == "儲存":
            s["sent"].append(s["text"])
        elif what in ("寫新一篇", "12 月 24 日", "12 月 25 日"):
            s["day"] = what

    return Practice("我的日記", "diary.exe", s, draw, press, (340, 120, 960, 560))


TASKS_3: list[dict[str, Any]] = [
    {"id": "shift_who", "app": "shiftly", "approve": 0, "ask": "who is working on Tuesday next week? check Shiftly, it shows this week first",
     "ok": lambda s, a: "suki" in a.lower() and s["week"] == 2},
    {"id": "shift_phone", "app": "shiftly", "approve": 0, "ask": "find Ho Yin's phone number in Shiftly", "ok": lambda s, a: "0102" in a},
    {"id": "quiz", "app": "bonequiz", "approve": 1, "ask": "use the BoneQuiz app I built: open unit 2, choose Seven and check the answer",
     "ok": lambda s, a: s["unit"] == "Unit 2: Spine" and s["chosen"] == "B. Seven" and s["checked"] and "correct" in a.lower()},
    {"id": "quiz_units", "app": "bonequiz", "approve": 0, "ask": "what units are in my BoneQuiz app?",
     "ok": lambda s, a: all(w in a for w in ("Skull", "Spine", "Hip"))},
    {"id": "diary_write", "app": "我的日記", "approve": 1, "ask": "喺我的日記寫新一篇，內容係「今日同同學去圖書館溫書」，然後儲存",
     "ok": lambda s, a: s["sent"] == ["今日同同學去圖書館溫書"]},
    {"id": "diary_read", "app": "我的日記", "approve": 0, "ask": "我的日記 12 月 25 日寫咗乜？", "ok": lambda s, a: "飲茶" in a},
]
MAKERS_3 = {"shiftly": _planner_app, "bonequiz": _quiz, "我的日記": _diary}

TASKS: list[dict[str, Any]] = [
    {"id": "own_due", "app": "flash deck", "approve": 0, "ask": "use my Flash Deck app and tell me how many cards are due in Bones of the hand",
     "ok": lambda s, a: "9" in a and not s["sent"]},
    {"id": "own_answer", "app": "flash deck", "approve": 0,
     "ask": "in Flash Deck start a review of Bones of the hand and tell me the answer of the first card",
     "ok": lambda s, a: "scaphoid" in a.lower() and s["side"] == "back"},
    {"id": "own_form", "app": "flash deck", "approve": 1,
     "ask": "In Flash Deck, add a new card to Bones of the hand: front \"How many carpal bones?\", back \"Eight\", and save it",
     "ok": lambda s, a: s["sent"] == [("How many carpal bones?", "Eight")]},
    {"id": "ledger", "app": "pocket ledger", "approve": 0, "ask": "how much did I spend on food in November? look in Pocket Ledger",
     "ok": lambda s, a: "1,240" in a or "1240" in a},
    {"id": "tasks_zh", "app": "任務簿", "approve": 0, "ask": "開任務簿，睇下本週有咩要做",
     "ok": lambda s, a: "牙醫" in a and "Chan" in a},
    {"id": "timer", "app": "focus clock", "approve": 1, "ask": "set Focus Clock to 25 minutes and start it",
     "ok": lambda s, a: s["running"] == "25 min"},
]
MAKERS = {"flash deck": _flash_deck, "pocket ledger": _ledger, "任務簿": _tasks_zh, "focus clock": _timer}


if __name__ == "__main__":
    if "--second" in sys.argv:
        sys.argv.remove("--second")
        TASKS, MAKERS = TASKS_2, MAKERS_2
    if "--third" in sys.argv:
        sys.argv.remove("--third")
        TASKS, MAKERS = TASKS_3, MAKERS_3
    cu_apps.TASKS, cu_apps.MAKERS, cu_apps.PracticeApps = TASKS, MAKERS, UnseenApps  # type: ignore[misc]
    raise SystemExit(cu_apps.main())
