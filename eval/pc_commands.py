"""Does the local AI read a request about this PC the right way? [Simulated], made-up messages, nothing on the PC is touched.

    .venv\\Scripts\\python eval/pc_commands.py --server http://127.0.0.1:8080/v1 [--split holdout] [--apps]

Two scores: the chat picks the group "this PC" (and does not pick it for its neighbours), and the small form picks the right
action with the right name. Do not tune on `holdout` or `holdout2`."""
from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from secretary.chat import pc_chat  # noqa: E402
from secretary.chat.service import UnifiedChatService  # noqa: E402
from secretary.config import Settings  # noqa: E402
from secretary.llm.client import LLMClient  # noqa: E402

# message, the actions that are right ("" = not about this PC), what the form must also say
Case = tuple[str, str, dict]
DEV: list[Case] = [
    ("how much space do i have left", "disk_space", {}),
    ("C drive nearly full whats eating it", "big_files", {}),
    ("我個硬碟仲有幾多位", "disk_space", {}),
    ("find my CV", "find", {"name": "cv"}),
    ("搵返份報稅表俾我", "find", {"name": "報稅表"}),
    ("where did i save beach.jpg", "find", {"name": "beach.jpg"}),
    ("photos from yesterday", "find", {"kind": "photo", "days": 2}),
    ("newest pdf in my downloads", "find|list", {"kind": "pdf", "place": "downloads"}),
    ("open my downloads", "open", {"place": "downloads"}),
    ("open budget.xlsx", "open", {"name": "budget.xlsx"}),
    ("whats on my desktop", "list", {"place": "desktop"}),
    ("部機今日慢到傻", "programs", {}),
    ("what is using all my ram", "programs", {}),
    ("am i online", "network", {}),
    ("how much battery left", "pc_info", {}),
    ("run ipconfig", "run_command", {"command": "ipconfig"}),
    ("ping google.com", "run_command", {"command": "ping google.com"}),
    ("make a folder called Taxes on my desktop", "new_folder", {"new_name": "taxes", "to_place|place": "desktop"}),
    ("rename draft.docx to Final essay", "rename", {"name": "draft.docx", "new_name": "final essay"}),
    ("put budget.xlsx in documents", "move", {"name": "budget.xlsx", "to_place": "documents"}),
    ("copy holiday.mp4 to my videos folder", "copy", {"name": "holiday.mp4", "to_place": "videos"}),
    ("close spotify", "close_program", {"name": "spotify"}),
    ("delete setup.exe", "delete", {"name": "setup.exe"}),
    # neighbours
    ("week 3 slides for COMP1011", "", {}), ("what do my notes say about osmosis", "", {}), ("open Moodle", "", {}),
    ("undo that", "", {}), ("remind me to back up my pc tomorrow 8pm", "", {}), ("are you running?", "", {}),
    ("delete saved contact", "", {}), ("how did i sleep", "", {}), ("im so slow today", "", {}), ("??", "", {}),
    ("what mail did you skip?", "", {}), ("where do i find my calendar", "", {}), ("今日有咩要交", "", {}),
    # added after the first run, for what it got wrong
    ("熄咗個 Chrome", "close_program", {"name": "chrome"}), ("那份 invoice pdf 擺咗喺邊", "find", {"name": "invoice"}),
    ("the invoice i downloaded on friday", "find", {"name": "invoice"}), ("largest files in downloads", "big_files", {"place": "downloads"}),
    ("my chest feels tight", "", {}), ("我個頭好暈", "", {}), ("my back is killing me", "", {}),
]
HOLDOUT: list[Case] = [
    ("is my disk ok or nearly full", "disk_space", {}),
    ("邊啲嘢食晒我啲空間", "big_files", {}),
    ("biggest things in my videos folder", "big_files", {"place": "videos"}),
    ("cant find the insurance letter i saved last week", "find", {"name": "insurance letter"}),
    ("幫我搵下張機票", "find", {"name": "機票"}),
    ("any spreadsheets from this week?", "find", {"kind": "spreadsheet", "days": 7}),
    ("open the lease pdf", "open", {"name": "lease"}),
    ("開我個圖片資料夾", "open", {"place": "pictures"}),
    ("show me whats in documents", "list", {"place": "documents"}),
    ("laptop fan is going crazy what is running", "programs", {}),
    ("which windows version is this", "pc_info", {}),
    ("我部電腦開咗幾耐", "pc_info", {}),
    ("whats my ip", "network|run_command", {}),
    ("run systeminfo please", "run_command", {"command": "systeminfo"}),
    ("tracert example.com", "run_command", {"command": "tracert example.com"}),
    ("new folder Japan trip in pictures", "new_folder", {"new_name": "japan trip"}),
    ("將 notes.txt 改名做 shopping", "rename", {"name": "notes.txt", "new_name": "shopping"}),
    ("move the lease pdf to my desktop", "move", {"name": "lease", "to_place": "desktop"}),
    ("make a copy of thesis.docx in D drive", "copy", {"name": "thesis.docx"}),
    ("閂咗個 Discord", "close_program", {"name": "discord"}),
    ("get rid of old_backup.zip", "delete", {"name": "old_backup.zip"}),
    # neighbours
    ("download the tutorial 5 file for ABCT2326", "", {}), ("search my mail for the lease", "", {}),
    ("check Canvas for new files", "", {}), ("remove Blackboard from my sites", "", {}), ("i need a break", "", {}),
    ("搬咗個 dentist 去星期五", "", {}), ("my heart is racing", "", {}), ("turn off your pop ups", "", {}),
    ("做完 lab 2 喇", "", {}), ("how do i connect my email", "", {}), ("in my notes what is a buffer", "", {}),
    ("is this email from the bank real?", "", {}),
]

# Written after the first run and before the wording was changed, because HOLDOUT's misses had been read by then.
HOLDOUT2: list[Case] = [
    ("whats taking so much room on this laptop", "big_files", {}),
    ("仲夠唔夠位裝多隻 game", "disk_space", {}),
    ("where is the warranty for my fridge, i scanned it", "find", {"name": "warranty"}),
    ("videos from last week", "find", {"kind": "video"}),
    ("最新嗰張相", "find|list|open", {"kind": "photo"}),
    ("pull up the recipe word doc", "open|find", {"name": "recipe"}),
    ("whats in my music folder", "list", {"place": "music"}),
    ("computer is lagging badly", "programs", {}),
    ("係咪斷咗網", "network", {}),
    ("how long has this pc been on", "pc_info", {}),
    ("run netstat", "run_command", {"command": "netstat"}),
    ("create a folder named Receipts in documents", "new_folder", {"new_name": "receipts"}),
    ("change the name of IMG_2201.jpg to passport", "rename", {"name": "img_2201", "new_name": "passport"}),
    ("搬 song.mp3 去 music", "move", {"name": "song.mp3", "to_place": "music"}),
    ("quit vlc", "close_program", {"name": "vlc"}),
    ("trash the old invoice pdf", "delete", {"name": "invoice"}),
    # neighbours
    ("my knees hurt", "", {}), ("move my dentist to 4pm", "", {}), ("any mail with an invoice", "", {}),
    ("close the tab watch on canvas", "", {}), ("lecture 4 notes for BIOL2001", "", {}), ("im exhausted", "", {}),
    ("我聽日有咩堂", "", {}), ("find me an internship", "", {}), ("delete the gym reminder", "", {}), ("lol nice", "", {}),
]


def _right(got: pc_chat.PcAsk, want: dict) -> bool:
    for keys, value in want.items():
        fits = [str(value) in str(getattr(got, k) or "").casefold() if isinstance(value, str) else getattr(got, k) == value
                for k in keys.split("|")]
        if not any(fits):
            return False
    return True


async def score(cases: list[Case], llm: LLMClient, apps: bool) -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        settings = Settings(_env_file=None, db_path=Path(tmp) / "s.db", finance_db_path=Path(tmp) / "f.db",
                            chrome_cdp_url="http://127.0.0.1:9", data_label="simulated")
        if apps:
            settings.desktop_control_enabled = True
            settings.desktop_allowed_apps = "explorer,outlook,pdf,word,Spotify,Clock"
        svc = UnifiedChatService(settings.db_path, settings, llm=llm, allow_network=False)
        groups, forms, times, wrong = [], [], [], []
        for text, action, want in cases:
            svc._recent_turns, start = [], time.perf_counter()
            intent = (await svc.parse_intent(text)).parsed.intent
            ok = (intent == "pc_command") == bool(action)
            groups.append(ok)
            if not ok:
                wrong.append(f"group  {text!r}: {intent}")
            if not action:
                continue
            got = pc_chat.understand(llm, text)
            times.append(time.perf_counter() - start)
            key = pc_chat._ACTIONS[got.action_number - 1][0]
            forms.append(key in action.split("|") and _right(got, want))
            if not forms[-1]:
                wrong.append(f"form   {text!r}: {key} {got.model_dump(exclude_defaults=True)}")
    print(f"[Simulated] group {sum(groups)}/{len(groups)}, form {sum(forms)}/{len(forms)}, "
          f"both steps median {statistics.median(times):.2f} s, slowest {max(times):.2f} s, apps={apps}")
    print("\n".join(wrong))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="http://127.0.0.1:8080/v1")
    ap.add_argument("--model", default="nanbeige4.3-3b-q4_k_m")
    ap.add_argument("--split", choices=("dev", "holdout", "holdout2"), default="dev")
    ap.add_argument("--apps", action="store_true")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    client = LLMClient(base_url=a.server, model=a.model, timeout_s=60.0, reasoning_effort="none")
    asyncio.run(score({"dev": DEV, "holdout": HOLDOUT, "holdout2": HOLDOUT2}[a.split], client, a.apps))
