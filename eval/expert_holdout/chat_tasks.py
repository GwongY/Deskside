"""Held-out chat routing evaluation suite (`chat_group` and `chat_action`) [Simulated].

Keeps the entire held-out split of `eval/chat_understanding/holdout.jsonl` and adds 100 new
synthetic messages across English, Traditional Chinese, Cantonese, and mixed text.
Covers:
- Groups 1-10 (always active), 11 (`pc_apps`, conditional), 12 (`friends`, conditional),
  14 (`this_pc`, always active), 13 (`health`, listed last).
- Tests with and without 11 & 12 enabled.
- Both second-look forms (`NotHealthPick`, `PlainGroupPick`, `GroupPick`).
- Group 14 (`this_pc`) and near misses.
- Explicit tagging of `calendar_and_tasks`, `mail`, and `settings` for separate reporting.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent.parent
EXISTING_HOLDOUT = ROOT / "eval" / "chat_understanding" / "holdout.jsonl"

SEPARATE_REPORT_GROUPS = ("calendar_and_tasks", "mail", "settings")


def _new_100_messages() -> list[dict[str, Any]]:
    """100 new deterministic EN/TC/Cantonese/mixed messages covering all groups, 11/12 toggles, 14 & near misses, and health second-look."""
    templates: list[tuple[str, str, str, dict[str, Any]]] = [
        # --- calendar_and_tasks (15) ---
        ("calendar_and_tasks", "en", "Do I have any dentist or workshop slots booked next Wednesday?", {"apps": False, "friends": False}),
        ("calendar_and_tasks", "yue", "下星期二下晝我係咪有會要開？", {"apps": False, "friends": False}),
        ("calendar_and_tasks", "zh-HK", "幫我把週五上午十點的物理治療加入行事曆。", {"apps": False, "friends": False}),
        ("calendar_and_tasks", "mixed", "下禮拜三 4pm 幫我 mark 低同 Terence 食飯。", {"apps": False, "friends": False}),
        ("calendar_and_tasks", "en", "Remind me tomorrow morning at 8:30 to bring the locker key.", {"apps": False, "friends": False}),
        ("calendar_and_tasks", "yue", "聽日朝早九點提我交大廈管理費。", {"apps": False, "friends": False}),
        ("calendar_and_tasks", "zh-HK", "本週還有哪些未完成的功課或限期？", {"apps": False, "friends": False}),
        ("calendar_and_tasks", "en", "Push my Thursday reading group reminder back by two hours.", {"apps": False, "friends": False}),
        ("calendar_and_tasks", "yue", "我呢個禮拜有咩死線未做完？", {"apps": False, "friends": False}),
        ("calendar_and_tasks", "mixed", "check 下我今個 weekend 有冇嘢做。", {"apps": False, "friends": False}),
        ("calendar_and_tasks", "en", "Add a recurring task every Sunday evening to water the balcony herbs.", {"apps": True, "friends": True}),
        ("calendar_and_tasks", "zh-HK", "取消明天下午三點的牙醫提醒。", {"apps": True, "friends": False}),
        ("calendar_and_tasks", "yue", "下個月一號要交寬頻費，幫我記落待辦。", {"apps": False, "friends": True}),
        ("calendar_and_tasks", "en", "What is first on my agenda this Monday?", {"apps": True, "friends": True}),
        ("calendar_and_tasks", "mixed", "幫我睇下 15 號嗰日有冇撞時間。", {"apps": False, "friends": False}),
        # --- mail (15) ---
        ("mail", "en", "Did HarbourGrid Power send our electricity bill email this week?", {"apps": False, "friends": False}),
        ("mail", "yue", "幫我搵下有冇收到牙醫診所寄嚟嘅確認電郵。", {"apps": False, "friends": False}),
        ("mail", "zh-HK", "搜尋寄件人是圖書館的續借通知電郵。", {"apps": False, "friends": False}),
        ("mail", "mixed", "check 下 inbox 有冇 KBU2815 嘅最新 email。", {"apps": False, "friends": False}),
        ("mail", "en", "Draft an email to Mandy confirming we received the tax receipt.", {"apps": False, "friends": False}),
        ("mail", "yue", "幫我寫封電郵覆返管理處，話我哋下星期一交支票。", {"apps": False, "friends": False}),
        ("mail", "zh-HK", "最近三天有沒有未讀的帳單或續期電郵？", {"apps": True, "friends": False}),
        ("mail", "en", "Show me the latest announcement email from Tolo Harbour College.", {"apps": False, "friends": True}),
        ("mail", "yue", "幫我睇下有冇關於泊車證續期嘅 email。", {"apps": True, "friends": True}),
        ("mail", "mixed", "draft 一封 email 畀 Dr. Lam 問下 lab report 幾時交。", {"apps": False, "friends": False}),
        ("mail", "en", "Find any emails mentioning refund or invoice from last month.", {"apps": False, "friends": False}),
        ("mail", "zh-HK", "幫我找回上星期收到的保單續約郵件。", {"apps": True, "friends": True}),
        ("mail", "yue", "有冇新電郵係講消防演習改期㗎？", {"apps": False, "friends": False}),
        ("mail", "en", "Summarize unread school emails from today.", {"apps": False, "friends": False}),
        ("mail", "mixed", "幫我 check 下有冇收到 fellowship 嘅面試 email。", {"apps": True, "friends": False}),
        # --- settings (12) ---
        ("settings", "en", "Switch my morning briefing time to 8:15 AM.", {"apps": False, "friends": False}),
        ("settings", "yue", "將每日簡報改做朝早八點半發俾我。", {"apps": False, "friends": False}),
        ("settings", "zh-HK", "關閉週末的自動摘要通知。", {"apps": False, "friends": False}),
        ("settings", "mixed", "幫我 turn on offline mode 一陣。", {"apps": False, "friends": False}),
        ("settings", "en", "Turn off weekly grade alerts in Discord.", {"apps": True, "friends": True}),
        ("settings", "yue", "幫我開返語音回覆功能。", {"apps": False, "friends": False}),
        ("settings", "zh-HK", "把時區設定為香港時間並改用繁體中文回覆。", {"apps": False, "friends": False}),
        ("settings", "en", "Stop sending full email text to Discord; use minimal mode instead.", {"apps": False, "friends": False}),
        ("settings", "yue", "唔好再喺電話經 Discord 用電腦程式，熄咗佢。", {"apps": True, "friends": False}),
        ("settings", "mixed", "改返個 digest time 去 7:45am。", {"apps": False, "friends": False}),
        ("settings", "en", "Enable apps from my phone.", {"apps": True, "friends": True}),
        ("settings", "zh-HK", "查看目前開啟了哪些通知和離線設定。", {"apps": False, "friends": False}),
        # --- this_pc (group 14) + near misses (14) ---
        ("this_pc", "en", "Find the PDF named warranty_2027.pdf in my Downloads folder.", {"apps": False, "friends": False}),
        ("this_pc", "yue", "幫我搵返我電腦入面個叫 budget_march.xlsx 嘅檔案喺邊。", {"apps": False, "friends": False}),
        ("this_pc", "zh-HK", "把桌面上的舊截圖整理到一個名為 Screenshots_Archive 的資料夾。", {"apps": False, "friends": False}),
        ("this_pc", "mixed", "check 下 C 碟仲剩幾多空間。", {"apps": False, "friends": False}),
        ("this_pc", "en", "List all PNG files I saved on the Desktop today.", {"apps": True, "friends": True}),
        ("this_pc", "yue", "幫我開返呢部電腦嘅下載資料夾睇下有咩新檔。", {"apps": True, "friends": False}),
        ("this_pc", "zh-HK", "將名為 draft_notes.txt 的檔案重新命名為 final_notes.txt。", {"apps": False, "friends": True}),
        ("this_pc", "en", "Check how much battery percentage is left on this laptop.", {"apps": False, "friends": False}),
        # Near misses for group 14 (should NOT go to this_pc)
        ("small_talk", "en", "My laptop fan sounds like a jet engine today, haha.", {"apps": False, "friends": False, "near_miss_for": "this_pc"}),
        ("small_talk", "yue", "部電腦好似越嚟越慢，真係想換機。", {"apps": False, "friends": False, "near_miss_for": "this_pc"}),
        ("app_help", "en", "How do I connect my Notes folder in this assistant?", {"apps": False, "friends": False, "near_miss_for": "this_pc"}),
        ("app_help", "zh-HK", "這個助理的離線模式和本機權限是怎麼運作的？", {"apps": False, "friends": False, "near_miss_for": "this_pc"}),
        ("notes_files", "en", "What did I write in my biology revision note about mitosis?", {"apps": False, "friends": False, "near_miss_for": "this_pc"}),
        ("website", "en", "Open harbourview.edu.example and check the exam timetable.", {"apps": False, "friends": False, "near_miss_for": "this_pc"}),
        # --- pc_apps (group 11, conditional) (8) ---
        ("pc_apps", "en", "Message Fiona on HarbourChat saying I am on my way.", {"apps": True, "friends": False}),
        ("pc_apps", "yue", "開 LedgerPad 幫我記低今日交咗四百二十蚊水費。", {"apps": True, "friends": True}),
        ("pc_apps", "zh-HK", "在 Solaris AI 裡幫我把這段大綱整理成三條問題。", {"apps": True, "friends": False}),
        ("pc_apps", "mixed", "開 SchedGrid 睇下下個禮拜三有冇空檔。", {"apps": True, "friends": True}),
        ("pc_apps", "en", "Play my autumn instrumental playlist in TunerBox.", {"apps": True, "friends": False}),
        ("pc_apps", "yue", "幫我喺 BriefDesk 將個水喉檢查任務轉做已完成。", {"apps": True, "friends": True}),
        # When apps=False, pc_apps is NOT listed -> falls back to something_bigger
        ("something_bigger", "en", "Open HarbourChat and send Fiona our updated draft.", {"apps": False, "friends": False}),
        ("something_bigger", "yue", "幫我開個桌面筆記本抄低呢幾句。", {"apps": False, "friends": True}),
        # --- friends (group 12, conditional) (6) ---
        ("friends", "en", "Ask my friend Desmond if he is free for badminton this Saturday.", {"apps": False, "friends": True}),
        ("friends", "yue", "問下我朋友 Carmen 星期六晚得唔得閒出嚟食飯。", {"apps": True, "friends": True}),
        ("friends", "zh-HK", "設定規則：朋友 Benson 可以查看我週末有沒有空。", {"apps": False, "friends": True}),
        ("friends", "mixed", "同 friend group 講我今晚會遲十五分鐘到。", {"apps": True, "friends": True}),
        # When friends=False, group 12 not listed
        ("something_bigger", "en", "Coordinate a dinner time with my friend Desmond.", {"apps": False, "friends": False}),
        ("small_talk", "yue", "今日同朋友飲茶好開心。", {"apps": False, "friends": False}),
        # --- health (group 13, listed last) + second-look traps (10) ---
        ("health", "en", "Show my latest blood pressure reading from my health vault.", {"apps": False, "friends": False, "second_look_schema": "NotHealthPick"}),
        ("health", "yue", "幫我睇下我上個星期記錄嘅睡眠時間同體重。", {"apps": False, "friends": False, "second_look_schema": "NotHealthPick"}),
        ("health", "zh-HK", "查一下健康資料夾裡我最近的體檢數值。", {"apps": True, "friends": True, "second_look_schema": "GroupPick"}),
        ("health", "mixed", "幫我 log 低今日血壓 118/76。", {"apps": False, "friends": False, "second_look_schema": "NotHealthPick"}),
        # Second-look non-health (should NOT stay in health after second look)
        ("small_talk", "en", "I am so tired after carrying groceries up four flights of stairs.", {"apps": False, "friends": False, "second_look_schema": "NotHealthPick"}),
        ("small_talk", "yue", "今日返工好攰，好想早啲瞓覺。", {"apps": False, "friends": False, "second_look_schema": "NotHealthPick"}),
        ("calendar_and_tasks", "en", "Remind me to pick up my mum's prescription from the pharmacy at 5pm.", {"apps": False, "friends": False, "second_look_schema": "NotHealthPick"}),
        ("small_talk", "en", "That horror movie gave me a heart attack!", {"apps": False, "friends": False, "second_look_schema": "PlainGroupPick"}),
        ("small_talk", "yue", "考試前緊張到胃痛咁滯，好彩考完啦。", {"apps": True, "friends": False, "second_look_schema": "GroupPick"}),
        ("mail", "en", "Find the receipt email from Metro Dental Clinic.", {"apps": False, "friends": False, "second_look_schema": "PlainGroupPick"}),
        # --- remaining groups: correction_undo, notes_files, website, scam_check, app_help, small_talk, something_bigger (20) ---
        ("correction_undo", "en", "Undo that reminder you just added; it was the wrong week.", {"apps": False, "friends": False}),
        ("correction_undo", "yue", "頭先加錯咗時間，幫我取消返佢。", {"apps": False, "friends": False}),
        ("correction_undo", "zh-HK", "這封信其實是廣告，不是功課，幫我修正分類。", {"apps": True, "friends": False}),
        ("notes_files", "en", "Search my local notes for the recipe notes on lotus root soup.", {"apps": False, "friends": False}),
        ("notes_files", "yue", "搵返我筆記入面寫過關於租約條款嘅要點。", {"apps": False, "friends": False}),
        ("notes_files", "zh-HK", "我的課堂筆記裡有沒有提到 HVP2104 的評分比重？", {"apps": True, "friends": True}),
        ("website", "en", "Check the opening hours on kowloonbay.edu.example library page.", {"apps": False, "friends": False}),
        ("website", "yue", "幫我上 toloharbour.edu.example 睇下今年幾時放復活節假。", {"apps": False, "friends": False}),
        ("website", "mixed", "去 lantautech.edu.example check 下個 room booking link。", {"apps": True, "friends": True}),
        ("scam_check", "en", "Is this SMS asking me to pay a HKD 18 parcel fee at bit.ly/fake-post a scam?", {"apps": False, "friends": False}),
        ("scam_check", "yue", "呢個短訊叫我按條連結更新銀行密碼，係咪呃人㗎？", {"apps": False, "friends": False}),
        ("scam_check", "zh-HK", "幫我檢查這封聲稱帳戶被鎖的電郵是不是釣魚訊息。", {"apps": False, "friends": False}),
        ("app_help", "en", "What can you help me with when I am offline?", {"apps": False, "friends": False}),
        ("app_help", "yue", "點樣先可以加多一個網站俾你幫我睇？", {"apps": False, "friends": False}),
        ("app_help", "zh-HK", "這個助理會不會把我的健康紀錄上傳到雲端？", {"apps": True, "friends": True}),
        ("small_talk", "en", "Good morning! Hope you are ready for a busy Tuesday.", {"apps": False, "friends": False}),
        ("small_talk", "yue", "早晨呀，今日天氣幾涼爽。", {"apps": False, "friends": False}),
        ("small_talk", "zh-HK", "謝謝你的幫忙，辛苦了！", {"apps": False, "friends": False}),
        ("something_bigger", "en", "Compare the syllabus PDF on Harbourview with my notes and list three missing topics.", {"apps": False, "friends": False}),
        ("something_bigger", "mixed", "幫我搵齊今個月所有水電煤帳單再整理一個清單。", {"apps": True, "friends": True}),
    ]
    assert len(templates) == 100, f"expected 100 new chat cases, got {len(templates)}"
    out: list[dict[str, Any]] = []
    for idx, (group, lang, msg, opts) in enumerate(templates, 1):
        out.append(
            {
                "id": f"chat_new_{idx:03d}",
                "split": "holdout_new",
                "group": group,
                "expected_actions": [],
                "lang": lang,
                "message": msg,
                "history": [],
                "apps_enabled": bool(opts.get("apps", False)),
                "friends_enabled": bool(opts.get("friends", False)),
                "second_look_schema": opts.get("second_look_schema"),
                "near_miss_for": opts.get("near_miss_for"),
                "separate_report_group": group if group in SEPARATE_REPORT_GROUPS else None,
            }
        )
    return out


def build_chat_holdout() -> list[dict[str, Any]]:
    """Combine existing `eval/chat_understanding/holdout.jsonl` + 100 new held-out messages."""
    items: list[dict[str, Any]] = []
    if EXISTING_HOLDOUT.exists():
        for line in EXISTING_HOLDOUT.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            group = row.get("group", "")
            items.append(
                {
                    "id": str(row.get("id", f"holdout_{len(items) + 1:03d}")),
                    "split": "holdout_existing",
                    "group": group,
                    "expected_actions": list(row.get("expected_actions", [])),
                    "lang": str(row.get("lang", "en")),
                    "message": str(row.get("message", "")),
                    "history": list(row.get("history", [])),
                    "apps_enabled": group == "pc_apps",
                    "friends_enabled": group == "friends",
                    "second_look_schema": None,
                    "near_miss_for": None,
                    "separate_report_group": group if group in SEPARATE_REPORT_GROUPS else None,
                }
            )
    items.extend(_new_100_messages())
    return items
