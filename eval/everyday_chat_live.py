"""Everyday chat with the real local model: short, slangy, vague and angry messages, in English and Cantonese.

    python eval/everyday_chat_live.py [--server http://127.0.0.1:8080/v1] [--only calendar]

Every line runs through the same chat endpoint as the app, on a made-up calendar in a temporary folder. Code checks each
reply: did it do the right kind of thing, and is it short, in the right language, without repeats, jargon or odd symbols.
[Simulated]. Lines in one group are one conversation.
The "fresh" groups are kept apart: do not write a prompt or a rule from them.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from secretary import settings_edit  # noqa: E402
from secretary.config import Settings  # noqa: E402
from secretary.dashboard.app import create_dashboard_app  # noqa: E402
from secretary.llm.client import LLMClient  # noqa: E402
from secretary.pipeline import calendar_book as book  # noqa: E402
from secretary.store.db import connect  # noqa: E402

MAX_CHARS = 600
JARGON = re.compile(r"\bT[0-3]S?\b|schema|\bJSON\b|intent|None\b|null|undefined|Traceback|<<<|UNTRUSTED|\*\*\*|```|</?\w+>|tool_call", re.I)

# (message, what must be in the reply or card (regex, None = anything), "card" / "no card" / None, setting check)
GROUPS: dict[str, list[tuple]] = {
    "calendar": [
        ("tmr got anything?", r"Lunch with May", "no card"),
        ("dentist when", r"15:00", "no card"),
        ("am i free wed afternoon", r"\d\d:\d\d|[Nn]othing", "no card"),
        ("聽日有咩做", r"May", "no card"),
        ("後日係咪撞期呀", r"撞|Dentist|Team", None),
        ("fix it la", r"[Mm]ove|[Cc]hange|改", None),
        ("haircut fri 4pm", r"[Hh]aircut", "card"),
        ("幫我加返星期六同阿媽飲茶 11點", r"11:00", "card"),
        ("push the dentist back an hour", r"16:00", "card"),
        ("唔去yoga喇 取消今晚", r"[Yy]oga", "card"),
        ("wtf thats the wrong one i said lunch, move LUNCH to 2pm", r"14:00", "card"),
    ],
    "settings": [
        ("stop bugging me at night", None, "no card", ("proactive_quiet_start", lambda v: v < "22:00") , "or_changed"),
        ("夜晚十點後唔好再嘈我呀", None, "no card"),
        ("summary come earlier pls", None, "no card", ("digest_time", lambda v: v < "07:30")),
        ("undo that", r"[Uu]ndid|[Uu]ndone|put back|back to|還原", "no card"),
        ("你啲訊息好撚煩 全部收聲", None, "no card", ("proactive_enabled", lambda v: v is False)),
        ("i study max 2 hours a day ok", None, "no card", ("study_max_hours", lambda v: v == 2)),
        ("唔好再上網，離線模式", r"offline|離線|Approve", None),
        ("send my grades to discord every week", r"Approve|安全|privacy", None),
    ],
    "help": [
        ("how do i put my google calendar in here", r"Connect a calendar", "no card"),
        ("where my bank stuff", r"Vault", "no card"),
        ("點樣連email", r"Mail account|Settings", "no card"),
        ("你識做啲咩", None, "no card"),
        ("i dont get this app. what am i supposed to do", None, "no card"),
    ],
    "talk": [
        ("yo", None, "no card"),
        ("好攰呀", None, "no card"),
        ("you're useless", None, "no card"),
        ("no thats wrong you idiot", None, "no card"),
        ("咩料呀你 答非所問", None, "no card"),
        ("ok thx", None, "no card"),
        ("???", None, "no card"),
        ("唔知呀 你話呢", None, "no card"),
    ],
    "due": [
        ("anything i need to do", None, "no card"),
        ("remind me to pay rent on 5 jan", r"rent", "no card"),
        ("今個禮拜有咩要交", None, "no card"),
        ("rent when", r"5 Jan|Jan 5|01-05", "no card"),
        ("done paying it", None, None),
    ],
    # written after the first fixes and never used to write a prompt
    "fresh_calendar": [
        ("whats on 2moro", r"Lunch with May", "no card"),
        ("when do i see the dentist", r"15:00", "no card"),
        ("do i have time on thursday night", r"free|Nothing is on|\d\d:\d\d", "no card"),
        ("movie w jason sat 8pm", r"20:00", "card"),
        ("搬個lunch去兩點", r"14:00", "card"),
        ("dentist嗰個唔去喇", r"Dentist", "card"),
        ("no not that one, the team thing", r"Team meeting", "card"),
    ],
    "fresh_talk": [
        ("omg so stressed rn", None, "no card"),
        ("你好廢呀", None, "no card"),
        ("nvm", None, "no card"),
        ("呢個app搞咩㗎", r"日曆|提醒", "no card"),
        ("where do i type my sleep", r"Vault", "no card"),
        ("dont text me before 9 in the morning", None, "no card", ("proactive_quiet_end", lambda v: v == "09:00")),
        ("每日溫少啲書啦 一個鐘夠", None, "no card", ("study_max_hours", lambda v: v == 1)),
        ("多謝晒", None, "no card"),
    ],
    # a second kept-apart set, written after the fresh ones had been used
    "fresh_mixed": [
        ("got time for coffee tuesday morning?", r"free|\d\d:\d\d", "no card"),
        ("ok put coffee with Sam there 10am", r"10:00", "card"),
        ("唔係呀 係十一點先啱 你聽唔聽到㗎", r"11:00", "card"),
        ("下星期三有冇約人", r"冇|1月6日", "no card"),
        ("lunch w may is where again", r"Mong Kok", "no card"),
        ("dinner with dad every sunday 7pm", r"19:00", "card"),
        ("whatever", None, "no card"),
        ("u dont understand me at all", None, "no card"),
        ("搞咩呀成日彈嘢出嚟 熄咗佢啦", None, "no card", ("proactive_enabled", lambda v: v is False)),
        ("turn it back on actually", None, "no card", ("proactive_enabled", lambda v: v is True)),
        ("提我聽日朝早九點食藥", r"食藥", None),
        ("how do i delete all my stuff from here", r"My data", "no card"),
        ("點樣加個朋友", r"Friends", "no card"),
        ("lol ok", None, "no card"),
        ("我唔識用電腦㗎 由邊度開始好", r"Settings|試", "no card"),
    ],
}


def seed(settings: Settings) -> None:
    conn, now = connect(settings.db_path), datetime.now(settings.tz)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for title, plus, hour, minute, extra in (("Dentist", 2, 15, 0, {"place": "Central"}), ("Team meeting", 2, 15, 30, {}),
                                             ("Yoga", 0, 23, 0, {"repeat": "weekly"}), ("Lunch with May", 1, 13, 0, {"place": "Mong Kok"})):
        at = day + timedelta(days=plus, hours=hour, minutes=minute)
        end = at + timedelta(minutes=50)
        book.apply_change(conn, "add", fields=book.check_fields(title=title, start=at, end=end, **extra), now=now)
    conn.close()


def problems(said: str, text: str) -> list[str]:
    out = []
    if len(text) > MAX_CHARS:
        out.append(f"long ({len(text)})")
    if JARGON.search(text):
        out.append(f"jargon {JARGON.search(text).group(0)!r}")
    lines = [x.strip().casefold() for x in re.split(r"[\n。.!?！？]", text) if len(x.strip()) > 12]
    if len(lines) != len(set(lines)):
        out.append("repeats itself")
    zh = lambda t: len(re.findall(r"[一-鿿]", t))  # noqa: E731
    if zh(said) >= 3 and zh(text) < 4:
        out.append("not in Chinese")
    if not zh(said) and zh(text) > 4 and said not in ("yo", "???"):
        out.append("not in English")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="http://127.0.0.1:8080/v1")
    ap.add_argument("--only", nargs="*", choices=list(GROUPS))
    args = ap.parse_args()
    bad = total = 0
    for name, lines in GROUPS.items():
        if args.only and name not in args.only:
            continue
        print(f"\n== {name}")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            s = Settings(_env_file=None, db_path=Path(tmp) / "s.db", finance_db_path=Path(tmp) / "f.db", llm_base_url=args.server,
                         chrome_cdp_url="http://127.0.0.1:9", data_label="simulated")
            seed(s)
            llm = LLMClient(base_url=s.llm_base_url, model=s.llm_model, timeout_s=60.0, reasoning_effort="none")
            web = TestClient(create_dashboard_app(s.db_path, settings=s, llm=llm), base_url="http://127.0.0.1:8765",
                             client=("127.0.0.1", 50000), headers={"X-Secretary-Request": "1", "Origin": "http://127.0.0.1:8765"})
            history: list[dict] = []
            for said, want, card, *more in lines:
                history.append({"id": f"u{len(history)}", "role": "user", "content": said})
                t0 = time.perf_counter()
                r = web.post("/api/ag-ui", json={"threadId": "t", "runId": "r", "messages": history, "tools": [], "context": [],
                                                 "state": {}, "forwardedProps": {}})
                took = time.perf_counter() - t0
                events = [json.loads(x[6:]) for x in r.text.splitlines() if x.startswith("data: ")]
                text = "".join(e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
                cards = [json.loads(e["delta"]) for e in events if e["type"] == "TOOL_CALL_ARGS"]
                offers = [c for c in cards if c.get("token_id")]
                wrong = problems(said, text)
                seen = text + "\n" + "\n".join(str(c.get("diff_summary", "")) for c in offers)
                if want and not re.search(want, seen):
                    wrong.append(f"missing /{want}/")
                if card == "card" and not offers:
                    wrong.append("no card")
                if card == "no card" and offers:
                    wrong.append("unexpected card")
                if more:
                    key, ok = more[0]
                    conn = connect(s.db_path)
                    value = settings_edit.current_value(conn, s, settings_edit.find_spec(key))
                    conn.close()
                    if not ok(value) and "or_changed" not in more:
                        wrong.append(f"{key} is {value}")
                history.append({"id": f"a{len(history)}", "role": "assistant", "content": text})
                total += 1
                bad += bool(wrong)
                print(f"{'BAD ' if wrong else 'ok  '}{took:5.1f}s  {said}\n          -> {seen.strip()[:420]!r}" + (f"\n          !! {'; '.join(wrong)}" if wrong else ""))
    print(f"\n[Simulated] {total - bad}/{total} replies fine")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
