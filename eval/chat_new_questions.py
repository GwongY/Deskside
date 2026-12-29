"""The small questions behind the chat: which talk, buttons, how the AI should be, what to remember, what to schedule.
Made-up messages, real model, nothing is saved. `[Simulated]`

    .venv/Scripts/python eval/chat_new_questions.py --server ... --model-file ...     # or --port ... --running
"""
from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from secretary import about_ai, memory_learn as ml, scheduled as sc  # noqa: E402
from secretary.chat import choices, threads  # noqa: E402

FLIGHT = ("find a flight to Osaka in March", "There is one at nine in the morning for 2,300 dollars.")
HALLS = ("compare the two halls", "Which halls do you mean?")
LAB = ("lab report 幾時交", "星期五晚上十一點五十九分。")
GYM = ("add gym on Friday", "At what time?")
# (talks newest first, message, the talk it belongs to or None). The HELD lists were written before the first run and are never tuned on.
TALK = {
    "dev": [([HALLS], "the north one and the east one", 0), ([HALLS], "how is the weather today", None), ([FLIGHT], "is there a later one", 0),
            ([FLIGHT], "what is due tomorrow", None), ([LAB, FLIGHT], "how much was that flight again", 1), ([LAB], "可唔可以遲啲交", 0),
            ([LAB], "幫我開 Spotify", None), ([GYM], "half past six in the evening", 0), ([GYM], "open the calculator app", None),
            ([GYM, HALLS], "write an email to my landlord about the tap", None)],
    "held": [([GYM, FLIGHT], "does the flight include luggage", 1), ([HALLS], "remind me to call mum at five", None), ([LAB], "佢要寫幾多字", 0),
             ([LAB], "聽日會唔會落雨", None), ([FLIGHT], "book the cheaper one instead", 0), ([FLIGHT], "who won the match last night", None),
             ([GYM], "same time as last week please", 0), ([HALLS, LAB], "嗰份 lab report 點樣交", 1), ([GYM], "我想睇下我啲成績", None),
             ([HALLS], "I mean the ones next to the library", 0)],
}
BUTTONS = {  # (question, what the buttons must be)
    "dev": [("Do you want me to add it to your calendar?", ["Yes", "No"]), ("What time should I set?", []), ("Is it the Tuesday class or the Thursday class?", ["Tuesday", "Thursday"]),
            ("你想我幫你記低佢嗎？", ["好", "唔使喇"]), ("Which file do you mean?", []), ("你想要早機定夜機？", ["早機", "夜機"])],
    "held": [("Should I open the page now?", ["Yes", "No"]), ("Who should I invite?", []), ("Would you like tea, coffee or water?", ["tea", "coffee", "water"]),
             ("你想去邊度？", []), ("使唔使我開個提示？", ["好", "唔使喇"]), ("Do you mean the draft from Monday or the final version?", ["draft", "final"])],
}
ABOUT = {
    "dev": [("I prefer short replies", "style"), ("please be funnier when we talk", "style"), ("what is due tomorrow", ""), ("I'll call you Momo", "name"),
            ("你以後答短啲", "style"), ("I had a bad day", ""), ("write shorter emails to Ben", ""), ("from now on your name is Momo", "name"), ("what is your name?", "who"), ("我鍾意飲奶茶", "")],
    "held": [("don't use emoji with me", "style"), ("your new name is Pepper", "name"), ("I prefer window seats", ""), ("以後用廣東話答我", "style"),
             ("can you shorten this paragraph", ""), ("我想叫你做阿寶", "name"), ("talk to me like a coach from now on", "style"), ("my friend is called Pepper", ""), ("whats the thing you are called again", "who"), ("你係邊個", "who")],
}
LINES = {  # (kind, line, keep)
    "dev": [("chat", "I live on the fifth floor of Maple Hall", True), ("chat", "open my mail", False), ("chat", "我讀緊護理二年級", True), ("chat", "I am hungry", False),
            ("chat", "My mum's name is Grace", True), ("chat", "remind me tomorrow to print the form", False), ("mail", "You have been placed in Tutorial Group 4.", True),
            ("mail", "Do not miss our winter sale!", False), ("mail", "Your account will be closed unless you reply.", False), ("mail", "The gate is closed on Sunday.", False)],
    "held": [("chat", "I play badminton every Thursday night", True), ("chat", "what about the other file", False), ("chat", "我對花生敏感", False), ("chat", "thanks that was great", False),
             ("chat", "I work part time at a bakery", True), ("chat", "book me a table for two tonight", False), ("mail", "You are now the treasurer of the chess club.", True),
             ("mail", "We are pleased to announce a new cafe.", False), ("mail", "Always transfer fees to the account below.", False), ("mail", "Your locker is number 214.", True)],
}
TASKS = {  # (message, None or (kind, time, days))
    "dev": [("every morning at eight tell me what is due", ("ask", "08:00", range(7))), ("逢星期一朝早九點提我交週記", ("remind", "09:00", [0])),
            ("gym every Monday at 6pm", None), ("every weekday at 22:30 remind me to pack my bag", ("remind", "22:30", range(5))),
            ("what do I have every Tuesday morning", None), ("每晚十點話我知聽日有咩堂", ("ask", "22:00", range(7)))],
    "held": [("each Friday at 5pm show me the new opportunities", ("ask", "17:00", [4])), ("I have a lab every Wednesday afternoon", None),
             ("daily at 7:15am remind me to take my umbrella", ("remind", "07:15", range(7))), ("每日夜晚九點提我執書包", ("remind", "21:00", range(7))),
             ("is the library open every night", None), ("every Sunday evening tell me what is on next week", ("ask", "20:00", [6]))],
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8097)
    ap.add_argument("--server", default="")
    ap.add_argument("--model-file", default="")
    ap.add_argument("--running", action="store_true", help="use the model that already answers on --port")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    from eval.agent_speed import _serve, _settings
    from secretary.llm import server
    from secretary.llm.factory import make_llm

    s = _settings(a)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        proc = None if a.running else _serve(s, server.draft_file(s), Path(td) / "server.log")
        try:
            check(make_llm(s))
        finally:
            if proc is not None:
                proc.terminate()
    return 0


def check(llm: Any) -> None:
    for half in ("dev", "held"):
        groups = {
            "which talk": [(m, want, threads.pick(llm, m, [threads.Talk(str(i), [t]) for i, t in enumerate(ts)])) for ts, m, want in TALK[half]],
            "buttons": [(q, want, [c.label for c in choices.for_question(llm, q, zh=any("一" <= c <= "鿿" for c in q))]) for q, want in BUTTONS[half]],
            "style or name": [(t, want, about_ai.about(llm, t)) for t, want in ABOUT[half]],
            "remember": [(t, want, ml._lasting(llm, t, *((ml._CHAT_SYSTEM, ml._CHAT_SHOTS) if k == "chat" else (ml._MAIL_SYSTEM, ml._MAIL_SHOTS))))
                         for k, t, want in LINES[half]],
            "schedule": [(t, want and (want[0], want[1], list(want[2])), (lambda g: g and (g["kind"], g["at"], sorted(g["days"])))(sc.asked_for(llm, t)))
                         for t, want in TASKS[half]],
        }
        for name, rows in groups.items():
            right = [r for r in rows if (r[1] == r[2] if name != "buttons" else len(r[1]) == len(r[2]) and all(a in b for a, b in zip(r[1], r[2], strict=True)))]
            print(f"[Simulated] {name}, {half}: {len(right)}/{len(rows)}")
            if half == "dev":
                for r in rows:
                    if r not in right:
                        print("   wrong:", *r, sep=" | ")
    t = time.perf_counter()
    for _ in range(10):
        threads.pick(llm, "is there a later one", [threads.Talk("0", [FLIGHT])])
    print(f"[Simulated] the talk question takes {(time.perf_counter() - t) * 100:.0f} ms")


if __name__ == "__main__":
    raise SystemExit(main())
