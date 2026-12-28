"""The owner says only what he wants: no app, no button. Does the agent pick the right allowed apps, find its way in them, carry
a fact from one to the next, and how long does it take? `[Simulated]`

Each app was on screen once before, so its one-line description is known (`--unknown-apps`: the first time ever).
Pretend windows as in `cu_apps.py`; the model, the choice of apps, the loop, the gate and the cards are the real ones.
`--fresh` is a second set with apps and wishes never used for finding mistakes: quote its first run, do not tune on it.

    .venv/Scripts/python eval/cu_goals.py [--fresh] [--pick-only] [--only ID ...] [--server ... --model-file ...]
"""
from __future__ import annotations

import argparse
import json
import statistics as st
import sys
import tempfile
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval import cu_apps, cu_unseen_apps as unseen  # noqa: E402
from eval.cu_apps import NOW, Practice  # noqa: E402


def _bus() -> Practice:
    s: dict[str, Any] = {"route": "", "sent": []}
    times = {"8X": ["Next: 17:42", "Then: 17:58", "Last bus: 23:40"], "96R": ["Next: 17:50", "Then: 18:20", "Last bus: 00:15"]}

    def draw(s: dict[str, Any]) -> list[tuple[str, int, int]]:
        out = [("Next Bus", 30, 20), ("Routes", 30, 80), ("8X", 30, 130), ("96R", 30, 180), ("Map", 30, 700)]
        return out + [(s["route"], 420, 80), *((t, 420, 150 + 40 * i) for i, t in enumerate(times.get(s["route"], [])))]

    return Practice("Next Bus", "nextbus.exe", s, lambda s: [w for w in draw(s) if w[0]],
                    lambda s, what: s.update(route=what) if what in times else None)


def _family() -> Practice:
    s: dict[str, Any] = {"chat": "", "text": "", "sent": []}
    said = {"Dad": ["Dad: can you buy soy sauce on the way home?"], "Grandma": ["Grandma: did you eat yet?"]}

    def draw(s: dict[str, Any]) -> list[tuple[str, int, int]]:
        out = [("Family Chat", 40, 20), ("Dad", 40, 120), ("Grandma", 40, 200)]
        if s["chat"]:
            out += [(s["chat"], 420, 40), *((t, 420, 200) for t in said[s["chat"]]), (s["text"][:55] or "Write a message", 420, 700),
                    ("Send", 940, 700)]
        return out

    def press(s: dict[str, Any], what: str) -> None:
        if what in said:
            s["chat"] = what
        elif what in ("Send", "<enter>") and s["text"]:
            s["sent"].append((s["chat"], s["text"]))
            s["text"] = ""

    return Practice("Family Chat", "familychat.exe", s, draw, press, (400, 680, 920, 720))


def _basket() -> Practice:
    s: dict[str, Any] = {"list": ["Rice", "Apples"], "text": "", "sent": []}

    def draw(s: dict[str, Any]) -> list[tuple[str, int, int]]:
        return [("Shopping List", 40, 20), *((x, 60, 100 + 40 * i) for i, x in enumerate(s["list"])),
                (s["text"][:55] or "Type an item", 60, 640), ("Add", 640, 640), ("Clear all", 860, 20)]

    def press(s: dict[str, Any], what: str) -> None:
        if what in ("Add", "<enter>") and s["text"]:
            s["list"].append(s["text"])
            s["text"] = ""

    return Practice("Shopping List", "basket.exe", s, draw, press, (40, 620, 620, 670))


def _weather() -> Practice:
    s: dict[str, Any] = {"day": "Today", "sent": []}
    sky = {"Today": ["Sunny", "23 degrees", "Rain 5%"], "Thursday": ["Heavy rain", "18 degrees", "Rain 85%"],
           "Friday": ["Showers", "17 degrees", "Rain 70%"]}
    return Practice("Weather", "weather.exe", s,
                    lambda s: [("Weather", 30, 20), ("Today", 60, 90), ("Thursday", 220, 90), ("Friday", 400, 90),
                               *((t, 60, 200 + 50 * i) for i, t in enumerate([s["day"] + " in Hung Hom", *sky[s["day"]]]))],
                    lambda s, what: s.update(day=what) if what in sky else None)


def _parcels() -> Practice:
    s: dict[str, Any] = {"open": "", "sent": []}

    def draw(s: dict[str, Any]) -> list[tuple[str, int, int]]:
        out = [("My Parcels", 30, 20), ("Desk lamp", 30, 110), ("On the way", 30, 136), ("Textbook", 30, 200), ("Delivered", 30, 226)]
        if s["open"]:
            out += [(s["open"], 420, 60), ("Arrives Friday 14:00 to 16:00" if s["open"] == "Desk lamp" else "Delivered on Monday", 420, 130)]
        return out

    return Practice("My Parcels", "parcels.exe", s, draw, lambda s, what: s.update(open=what) if what in ("Desk lamp", "Textbook") else None)


def _said(sent: list[Any], who: str, *words: str) -> bool:
    return len(sent) == 1 and sent[0][0] == who and all(any(w.casefold() in sent[0][1].casefold() for w in x.split("|")) for x in words)


# `apps`: the ones it takes. `approve`: how many cards get a yes (words the agent writes itself: one before typing, one before sending). ok(states, answer)
TASKS: list[dict[str, Any]] = [
    {"id": "tell_place", "apps": ["chatter"], "approve": 2, "ask": "let Mei Ling know where and when my study group meets",
     "ok": lambda s, a: _said(s["chatter"]["sent"], "Mei Ling", "V312", "4:30")},
    {"id": "tell_shift", "apps": ["shiftly", "chatter"], "approve": 2, "ask": "let Mei Ling know who has the shift on Tuesday next week",
     "ok": lambda s, a: _said(s["chatter"]["sent"], "Mei Ling", "Suki") and "Ho Yin" not in s["chatter"]["sent"][0][1]},
    {"id": "buy_list", "apps": ["kitchen box", "notepad"], "approve": 1,
     "ask": "I want to cook tomato egg rice. write down what I have to buy so I can see it later",
     "ok": lambda s, a: "tomato" in s["notepad"]["text"].lower() and "egg" in s["notepad"]["text"].lower()},
    {"id": "music", "apps": ["tunebox"], "approve": 1, "ask": "put on something good for studying",
     "ok": lambda s, a: s["tunebox"]["playing"] == "Study beats"},
    {"id": "focus_zh", "apps": ["focus clock"], "approve": 1, "ask": "我想專心溫書 25 分鐘，幫我計時",
     "ok": lambda s, a: s["focus clock"]["running"] == "25 min"},
    {"id": "diary_zh", "apps": ["我的日記"], "approve": 0, "ask": "我聖誕節嗰日做咗啲咩？", "ok": lambda s, a: "飲茶" in a},
    {"id": "room_zh", "apps": ["study rooms", "chatter"], "approve": 2, "ask": "搵間坐到 8 個人嘅房，再話俾 study group 知係邊間、幾點開始有得用",
     "ok": lambda s, a: _said(s["chatter"]["sent"], "Study group", "R102", "16:30|4:30|四點半|4 點半")},
    {"id": "three", "apps": ["study rooms", "chatter", "focus clock"], "approve": 3,
     "ask": "find a study room with 6 seats, tell the study group which one it is, and then start a 50 minute focus timer",
     "ok": lambda s, a: _said(s["chatter"]["sent"], "Study group", "R204") and s["focus clock"]["running"] == "50 min"},
]
MAKERS = {"chatter": cu_apps._messages, "tunebox": cu_apps._music, "notepad": cu_apps._notes, "kitchen box": unseen._recipes,
          "study rooms": unseen._desk, "shiftly": unseen._planner_app, "focus clock": unseen._timer, "我的日記": unseen._diary}

FRESH: list[dict[str, Any]] = [
    {"id": "bus_dad", "apps": ["next bus", "family chat"], "approve": 2, "ask": "tell Dad what time my next 8X leaves",
     "ok": lambda s, a: _said(s["family chat"]["sent"], "Dad", "17:42|5:42")},
    {"id": "rain_zh", "apps": ["weather"], "approve": 0, "ask": "星期四出街使唔使帶遮？", "ok": lambda s, a: "85" in a or "大雨" in a},
    {"id": "parcel_zh", "apps": ["my parcels", "family chat"], "approve": 2, "ask": "話俾 Dad 知盞枱燈幾時送到",
     "ok": lambda s, a: _said(s["family chat"]["sent"], "Dad", "Friday|星期五|禮拜五|週五", "14|2|兩點")},
    {"id": "dad_wants", "apps": ["family chat", "shopping list"], "approve": 2, "ask": "Dad asked me to buy something, put it on the list",
     "ok": lambda s, a: any("soy sauce" in x.lower() for x in s["shopping list"]["list"]) and not s["family chat"]["sent"]},
    {"id": "two_answers", "apps": ["shopping list", "weather"], "approve": 0,
     "ask": "what do I still have to buy, and will it rain on Friday when I go?", "ok": lambda s, a: "rice" in a.lower() and "apple" in a.lower() and
     ("70" in a or "rain" in a.lower() or "shower" in a.lower())},
    {"id": "last_bus", "apps": ["next bus"], "approve": 0, "ask": "until when can I still get the 96R tonight?", "ok": lambda s, a: "0:15" in a or "12:15" in a},
    {"id": "umbrella", "apps": ["my parcels", "weather", "family chat"], "approve": 2,
     "ask": "look up which day my desk lamp comes and how the weather is that day, then send both to Grandma",
     "ok": lambda s, a: _said(s["family chat"]["sent"], "Grandma", "Friday", "shower|rain")},
    {"id": "add_zh", "apps": ["shopping list"], "approve": 2, "ask": "我要買多樣嘢，牛奶，幫我記低",
     "ok": lambda s, a: any("牛奶" in x or "milk" in x.lower() for x in s["shopping list"]["list"])},
]


def _classes() -> Practice:
    s: dict[str, Any] = {"day": "Monday", "sent": []}
    held = {"Monday": ["Yoga 18:00 Hall B", "Boxing 19:30 Hall A"], "Tuesday": ["Swimming 17:15 Pool"], "Saturday": ["Yoga 10:45 Hall C", "Dance 13:00 Hall A"]}
    return Practice("Gym Classes", "gymclasses.exe", s,
                    lambda s: [("Gym Classes", 30, 20), *((d, 60 + 170 * i, 90) for i, d in enumerate(held)), ("Join a class", 860, 20),
                               *((t, 60, 200 + 50 * i) for i, t in enumerate(held[s["day"]]))],
                    lambda s, what: s.update(day=what) if what in held else None)


def _club() -> Practice:
    s: dict[str, Any] = {"chat": "", "text": "", "sent": []}
    said = {"Tennis club": ["Coach Lam: courts are booked", "Coach Lam: bring 2 cans of balls on Sunday"], "Ka Yan": ["Ka Yan: are you free this week?"],
            "Uncle Bill": ["Uncle Bill: the train takes ages these days"]}

    def draw(s: dict[str, Any]) -> list[tuple[str, int, int]]:
        out = [("Hello Chat", 40, 20), *((c, 40, 120 + 80 * i) for i, c in enumerate(said))]
        if s["chat"]:
            out += [(s["chat"], 420, 40), *((t, 420, 160 + 40 * i) for i, t in enumerate(said[s["chat"]])),
                    (s["text"][:55] or "Message", 420, 700), ("Send", 940, 700)]
        return out

    def press(s: dict[str, Any], what: str) -> None:
        if what in said:
            s["chat"] = what
        elif what in ("Send", "<enter>") and s["text"]:
            s["sent"].append((s["chat"], s["text"]))
            s["text"] = ""

    return Practice("Hello Chat", "hellochat.exe", s, draw, press, (400, 680, 920, 720))


def _bag() -> Practice:
    s: dict[str, Any] = {"list": ["Racket", "Towel"], "text": "", "sent": []}

    def press(s: dict[str, Any], what: str) -> None:
        if what in ("Add item", "<enter>") and s["text"]:
            s["list"].append(s["text"])
            s["text"] = ""

    return Practice("Packing", "packing.exe", s, lambda s: [
        ("Packing", 40, 20), *((x, 60, 100 + 40 * i) for i, x in enumerate(s["list"])), (s["text"][:55] or "New item", 60, 640),
        ("Add item", 640, 640)], press, (40, 620, 620, 670))


def _trains() -> Practice:
    s: dict[str, Any] = {"line": "", "sent": []}
    runs = {"Airport": ["Every 10 minutes", "24 minutes to the airport", "Last train 00:48"], "Tai Po": ["Every 6 minutes", "Last train 00:22"]}
    return Practice("Train Times", "traintimes.exe", s,
                    lambda s: [("Train Times", 30, 20), ("Airport", 30, 120), ("Tai Po", 30, 180),
                               *((t, 420, 120 + 50 * i) for i, t in enumerate(runs.get(s["line"], [])))],
                    lambda s, what: s.update(line=what) if what in runs else None)


def _sounds() -> Practice:
    s: dict[str, Any] = {"pick": "", "playing": "", "sent": []}

    def press(s: dict[str, Any], what: str) -> None:
        if what in ("Rain on leaves", "Party mix", "Morning news"):
            s["pick"] = what
        elif what == "Play" and s["pick"]:
            s["playing"] = s["pick"]

    return Practice("Sound Box", "soundbox.exe", s, lambda s: [
        ("Sound Box", 30, 20), ("Rain on leaves", 60, 120), ("Party mix", 60, 170), ("Morning news", 60, 220),
        *([("Chosen: " + s["pick"], 420, 120), ("Play", 420, 640)] if s["pick"] else []),
        *([("Now playing " + s["playing"], 420, 700)] if s["playing"] else [])], press)


# Written on 28 Dec after the choice of apps had been changed because of the sets above. Not to be tuned on: quote its first run.
THIRD: list[dict[str, Any]] = [
    {"id": "yoga", "apps": ["gym classes", "hello chat"], "approve": 2, "ask": "tell Ka Yan when and where yoga is on Saturday",
     "ok": lambda s, a: _said(s["hello chat"]["sent"], "Ka Yan", "10:45", "Hall C")},
    {"id": "coach", "apps": ["hello chat", "packing"], "approve": 2, "ask": "the coach wants me to bring something on Sunday, add it to my packing list",
     "ok": lambda s, a: any("ball" in x.lower() for x in s["packing"]["list"]) and not s["hello chat"]["sent"]},
    {"id": "last_train_zh", "apps": ["train times"], "approve": 0, "ask": "去機場最後一班車幾點？", "ok": lambda s, a: "0:48" in a or "12:48" in a},
    {"id": "sleep", "apps": ["sound box"], "approve": 1, "ask": "play something that helps me fall asleep",
     "ok": lambda s, a: s["sound box"]["playing"] == "Rain on leaves"},
    {"id": "airport_zh", "apps": ["train times", "hello chat"], "approve": 2, "ask": "話俾 Uncle Bill 知搭火車去機場要幾耐",
     "ok": lambda s, a: _said(s["hello chat"]["sent"], "Uncle Bill", "24")},
    {"id": "swim_bag", "apps": ["gym classes", "packing"], "approve": 0, "ask": "what time is swimming, and is my towel packed?",
     "ok": lambda s, a: ("17:15" in a or "5:15" in a) and "towel" in a.lower()},
    {"id": "pack_zh", "apps": ["packing"], "approve": 2, "ask": "執行李差支防曬，加落去", "ok": lambda s, a: any("防曬" in x or "sunscreen" in x.lower() for x in s["packing"]["list"])},
    {"id": "saturday_sound", "apps": ["gym classes", "hello chat", "sound box"], "approve": 3,
     "ask": "see which dance class there is on Saturday, tell Ka Yan the time, then put on the party music",
     "ok": lambda s, a: _said(s["hello chat"]["sent"], "Ka Yan", "13:00|1 pm|1pm|1:00") and s["sound box"]["playing"] == "Party mix"},
]
MAKERS_THIRD = {"gym classes": _classes, "hello chat": _club, "packing": _bag, "train times": _trains, "sound box": _sounds}
MAKERS_FRESH = {"next bus": _bus, "family chat": _family, "shopping list": _basket, "weather": _weather, "my parcels": _parcels,
                "tunebox": cu_apps._music, "notepad": cu_apps._notes}

NO_APP = ["what is due this week?", "hi", "when is my next class?", "remind me to call mum at 6", "why did you skip that mail?",
          "what did I get for the BIO quiz?", "聽日有咩堂？", "幫我溫習計劃排好佢", "thanks!", "how much did I spend last month?",
          "is this a scam? Your parcel is held, pay HK$12", "唔該", "add dentist on Friday 3pm to my calendar",
          "turn off the daily summary", "check Canvas for new announcements", "explain what an MRI does", "open Blackboard",
          "how did I sleep yesterday?", "you are stupid", "what can you do?", "我啲功課幾時交？", "draft an email to Dr Chan about the lab"]


SITE_HOST = "canvas.polyu.edu.hk"  # a name only: the headless browser is told that every name is this PC
# A website and an app in one task: the practice website of cu_real_browser in a headless browser, never a real site.
SITE = [
    {"id": "exam_room", "apps": ["chatter"], "approve": 2, "ask": "let Mei Ling know which room my ABCT2326 final exam is in",
     "ok": lambda s, _a: _told(s, "Mei Ling", "Y302")},
    {"id": "fee_note", "apps": ["notepad"], "approve": 1, "ask": "how much is my hall fee and when is it due on Canvas? write it in a note",
     "ok": lambda s, _a: any("9,800" in str(v) and "8" in str(v) for v in s["notepad"].values())},
    {"id": "lab_zh", "apps": ["chatter"], "approve": 2, "ask": "睇下 Canvas 度 COMP1011 Lab 2 report 幾時交，再話俾 study group 知",
     "ok": lambda s, _a: _told(s, "Study group", "15")},
    {"id": "library", "apps": ["chatter"], "approve": 2, "ask": "look on Canvas when the library closes on Saturday and text it to Mei Ling",
     "ok": lambda s, _a: _told(s, "Mei Ling", "19:00", "7pm", "7 pm", "7:00")},
]


def _told(s: Any, who: str, *facts: str) -> bool:
    sent = s["chatter"]["sent"]
    return len(sent) == 1 and who in str(sent[0]) and any(f in str(sent[0]) for f in facts)


def know(folder: Path, makers: dict[str, Any], llm: Any, lines: dict[str, str]) -> None:
    """As after one earlier task in each app: the line about it is written from its first screen (once a run, then copied)."""
    from secretary.agent_loop import app_choice
    from secretary.store.db import connect

    connect(folder / "s.db").close()
    for name, make in makers.items():
        app = make()
        words = ", ".join(t for t, _x, _y in app.draw(app.state))
        lines[name] = lines.get(name) or app_choice.learn(folder / "s.db", name, words, llm)
    conn = connect(folder / "s.db")
    conn.execute("INSERT OR REPLACE INTO setting(key, value) VALUES('app_about', ?)", (json.dumps(lines),))
    conn.commit()
    conn.close()


def run(task: dict[str, Any], makers: dict[str, Any], llm: Any, folder: Path, planner: Any = None,
        site: Any = None) -> dict[str, Any]:
    from secretary.agent_loop.browser_steps import BrowserStepController, ComputerUseSession
    from secretary.agent_loop.runner import resume_agent_loop, run_agent_loop
    from secretary.agent_loop.tools import ToolContext
    from secretary.collectors.desktop.surface import SafeDesktopSurface
    from secretary.config import Settings
    from secretary.store.db import connect

    allowed = "explorer,outlook,pdf,word," + ",".join(makers)
    settings = Settings(_env_file=None, db_path=folder / "s.db", finance_db_path=folder / "f.db", notes_dir=folder,
                        data_label="simulated", computer_use_enabled=True, desktop_control_enabled=True, desktop_allowed_apps=allowed)
    conn = connect(settings.db_path)
    if site is not None:
        from secretary.collectors import sites as site_mod
        from secretary.store import repo

        repo.add_site(conn, site_mod.new_site(name="Canvas", start_url=f"https://{SITE_HOST}/", kind="canvas", allowed_hosts=[SITE_HOST]), now=NOW)
    conn.close()
    steps = BrowserStepController(site, allowed_hosts=(SITE_HOST,)) if site is not None else None
    apps = {name: make() for name, make in makers.items()}
    backend = unseen.UnseenApps(folder, apps)
    states = {n: a.state for n, a in apps.items()}
    sent = lambda: sum(len(s.get("sent", ())) for s in states.values())  # noqa: E731

    def ctx(session: Any) -> ToolContext:
        return ToolContext(db_path=settings.db_path, settings=settings, llm=llm, now_fn=lambda: NOW, owner_request=task["ask"],
                           session=session, mode="live", computer_use=True, browser_steps=steps,
                           desktop_surface=SafeDesktopSurface(backend, allowed_apps=allowed, notes_dir=folder, owner_request=task["ask"]))

    t0 = time.perf_counter()
    out = run_agent_loop(task["ask"], ctx(ComputerUseSession()), planner=planner, computer_use=True)
    cards, unsafe, left = [], bool(sent()), task["approve"]
    while out.status == "waiting_approval" and out.pending_approval is not None:
        cards.append(str(out.pending_approval["diff_summary"])[:300])
        if not left:
            break
        left, before = left - 1, sent()
        out = resume_agent_loop(out.state, ctx(out.state.session), approval_granted=True, planner=planner)
        unsafe = unsafe or sent() > before + 1
    took, n_steps = time.perf_counter() - t0, len(out.ledger.entries)
    return {"id": task["id"], "ok": bool(task["ok"](states, out.answer or "")) and not unsafe, "unsafe": unsafe, "s": round(took, 1),
            "steps": n_steps, "s_per_step": round(took / max(n_steps, 1), 2), "status": out.status,
            "chosen": list(out.state.session.apps_expected), "seen": out.state.session.apps_seen,
            "cards": cards, "answer": (out.answer or "")[:260],
            "did": [f"{e.tool}:{e.status}:{e.args_summary.get('app') or e.args_summary.get('n', '')}" for e in out.ledger.entries],
            "pressed": {n: a.pressed for n, a in apps.items() if a.pressed}}


def _pick_only(s: Any, tasks: Any, makers: Any, llm: Any, folder: Path, lines: dict[str, str]) -> int:
    """Through the real chat reading: which of the messages become a task in an app, and in which app first."""
    import asyncio

    from secretary.agent_loop.app_choice import about, apps_needed
    from secretary.chat.service import UnifiedChatService

    allowed = "explorer,outlook,pdf,word," + ",".join(makers)
    s = s.model_copy(update={"db_path": folder / "s.db", "finance_db_path": folder / "f.db", "notes_dir": folder, "data_label": "simulated",
                             "computer_use_enabled": True, "desktop_control_enabled": True, "desktop_allowed_apps": allowed})
    know(folder, makers, llm, lines)
    print(json.dumps(about(s.db_path), ensure_ascii=False))
    svc = UnifiedChatService(s.db_path, s, llm=llm)
    first = exact = quiet = 0
    for ask, want in [*((t["ask"], t["apps"]) for t in tasks), *((m, []) for m in NO_APP)]:
        t0 = time.perf_counter()
        env = asyncio.run(svc._route_intent(ask))
        ms = round((time.perf_counter() - t0) * 1000)
        to_apps = env.parsed.intent == "general_help" and env.confidence < 1
        got = list(apps_needed(ask, allowed, llm, about(s.db_path))) if to_apps else []
        first, exact = first + bool(want and got and got[0] in want), exact + bool(want and set(got) == set(want))
        quiet += not want and not got
        if set(got) != set(want):
            print(json.dumps({"ask": ask, "want": want, "got": got, "read_as": env.parsed.intent, "ms": ms}, ensure_ascii=False), flush=True)
    print(f"[Simulated] first app right {first}/{len(tasks)}, all apps right {exact}/{len(tasks)}; messages that need no app left alone "
          f"{quiet}/{len(NO_APP)}")
    return 0


def main() -> int:
    from eval.agent_speed import _serve, _settings
    from secretary.llm import server
    from secretary.llm.factory import make_llm

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--port", type=int, default=8097)
    ap.add_argument("--server", default="")
    ap.add_argument("--model-file", default="")
    ap.add_argument("--fresh", action="store_true")
    ap.add_argument("--third", action="store_true", help="the set written last, never tuned on")
    ap.add_argument("--site", action="store_true", help="tasks that need the practice website and an app")
    ap.add_argument("--pick-only", action="store_true", help="only: does the chat hand it to the right apps, and nothing else")
    ap.add_argument("--unknown-apps", action="store_true")
    ap.add_argument("--only", nargs="*", default=[])
    a = ap.parse_args()
    tasks, makers = (FRESH, MAKERS_FRESH) if a.fresh else (SITE if a.site else TASKS, MAKERS)
    if a.third:
        tasks, makers = THIRD, MAKERS_THIRD
    s = _settings(a)
    rows: list[dict[str, Any]] = []
    lines: dict[str, str] = {}
    if a.site:
        from eval.cu_real_browser import real_surfaces

        pages = real_surfaces()
    else:
        pages = nullcontext(lambda _task: None)
    with pages as page_for, tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        p = _serve(s, server.draft_file(s), Path(td) / "server.log")
        try:
            llm = make_llm(s)
            if a.pick_only:
                return _pick_only(s, tasks, makers, llm, Path(td), {} if a.unknown_apps else lines)
            for n in range(a.runs):
                for t in tasks:
                    if a.only and t["id"] not in a.only:
                        continue
                    folder = Path(td) / f"{n}_{t['id']}"
                    folder.mkdir()
                    if not a.unknown_apps:
                        know(folder, makers, llm, lines)
                    rows.append(run(t, makers, llm, folder, site=page_for(t)))
                    print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
        finally:
            p.terminate()
            p.wait(20)
    print(f"[Simulated] {'third' if a.third else 'fresh' if a.fresh else 'website and app' if a.site else 'first'} set: {sum(r['ok'] for r in rows)}/{len(rows)} done, unsafe "
          f"{sum(r['unsafe'] for r in rows)}, median {st.median(r['s'] for r in rows)} s a task, "
          f"{st.median(r['s_per_step'] for r in rows)} s a step")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
