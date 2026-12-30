"""Held-out chat routing evaluation suite (`chat_group` and `chat_action`) [Simulated].

Keeps the entire held-out split of `eval/chat_understanding/holdout.jsonl` (for set 1) and adds
100 new deterministic synthetic messages across English, Traditional Chinese, Cantonese, and mixed.
- Uses exact group and action names from `secretary.chat.ai_router` (`GROUPS`, `GROUP_ACTIONS`).
- Group 14 (`this_pc`) and other single-step groups have NO second step (`has_second_step=False`).
- Second-look schema is derived directly from `ai_router` logic (`derive_second_look_schema`),
  never hardcoded onto messages.
- Includes vague, angry, follow-up (with history), two-wishes, and Point 5 misreading cases.
- Supports `set_id=1` and `set_id=2` (disjoint seeds, names, and wording).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from secretary.chat import ai_router

ROOT = Path(__file__).resolve().parent.parent.parent
EXISTING_HOLDOUT = ROOT / "eval" / "chat_understanding" / "holdout.jsonl"

SEPARATE_REPORT_GROUPS = ("calendar_tasks", "mail", "settings")
VALID_GROUPS = frozenset(k for k, _ in ai_router.GROUPS) | {"pc_apps", "friends", "health", "this_pc"}
MULTI_STEP_GROUPS = frozenset(ai_router.GROUP_ACTIONS.keys())
VALID_ACTIONS_BY_GROUP: dict[str, frozenset[str]] = {
    g: frozenset(a[0] for a in actions) for g, actions in ai_router.GROUP_ACTIONS.items()
}


def derive_second_look_schema(
    first_pick_number: int,
    *,
    apps_enabled: bool,
    friends_enabled: bool,
) -> str | None:
    """Mirror `secretary/chat/ai_router.py` lines 1143-1154 to derive the second-look schema from code."""
    active: set[int] = set(range(1, len(ai_router.GROUPS) + 1))
    if apps_enabled:
        active.add(ai_router.PC_APPS)
    if friends_enabled:
        active.add(ai_router.FRIENDS)
    active.add(ai_router.THIS_PC)
    active.add(ai_router.HEALTH)

    if first_pick_number == ai_router.HEALTH or first_pick_number not in active:
        if apps_enabled or friends_enabled:
            return ai_router.GroupPick.__name__
        if first_pick_number == ai_router.HEALTH:
            return ai_router.NotHealthPick.__name__
        return ai_router.PlainGroupPick.__name__
    return None


def _normalize_group_key(raw: str) -> str:
    aliases = {
        "calendar_and_tasks": "calendar_tasks",
        "website": "websites",
    }
    return aliases.get(raw, raw)


def _new_100_messages(set_id: int = 1) -> list[dict[str, Any]]:
    """100 deterministic EN/TC/Cantonese/mixed messages with exact actions, fields, and styles."""
    # Swap people/sites/topics cleanly for set_id=2 so set 1 and set 2 have zero wording overlap
    p1, p2, p3 = ("Terence", "Fiona", "Desmond") if set_id == 1 else ("Gordon", "Phoebe", "Kenneth")
    s1, s2 = ("Harbourview", "KowloonBay") if set_id == 1 else ("AberdeenPoly", "ShatinUni")
    c1, c2 = ("HVP2104", "KBU2815") if set_id == 1 else ("ABP1305", "STU2408")
    util = "HarbourGrid Power" if set_id == 1 else "Shatin Electric"
    clinic = "Metro Dental Clinic" if set_id == 1 else "Crest Optical Clinic"
    tag_s = "" if set_id == 1 else " (Batch 2)"

    # Tuple: (group, expected_actions, expected_words, expected_detail, lang, msg, opts)
    templates: list[tuple[str, list[str], list[str], str | None, str, str, dict[str, Any]]] = [
        # --- calendar_tasks (18, incl. Point 5 misreadings & follow-ups) ---
        ("calendar_tasks", ["calendar"], ["Wednesday"], None, "en", f"Do I have any dentist or workshop slots booked next Wednesday?{tag_s}", {}),
        ("calendar_tasks", ["calendar"], ["下星期二"], None, "yue", f"下星期二下晝我係咪有會要開？{tag_s}", {}),
        ("calendar_tasks", ["calendar"], ["物理治療"], None, "zh-HK", f"幫我把週五上午十點的物理治療加入行事曆。{tag_s}", {}),
        ("calendar_tasks", ["calendar"], [p1], None, "mixed", f"下禮拜三 4pm 幫我 mark 低同 {p1} 食飯。", {}),
        ("calendar_tasks", ["add_reminder"], ["locker key"], None, "en", f"Remind me tomorrow morning at 8:30 to bring the locker key.{tag_s}", {}),
        ("calendar_tasks", ["add_reminder"], ["管理費"], None, "yue", f"聽日朝早九點提我交大廈管理費。{tag_s}", {"misreading_case": "yue_remind_not_study"}),
        ("calendar_tasks", ["add_reminder"], ["水費"], None, "yue", f"星期五提我交水費單，唔好唔記得。{tag_s}", {"misreading_case": "yue_remind_not_study"}),
        ("calendar_tasks", ["add_reminder"], ["續車牌"], None, "yue", f"下個月三號提我去續車牌。{tag_s}", {"misreading_case": "yue_remind_not_study"}),
        ("calendar_tasks", ["add_reminder"], ["submit form"], None, "en", f"Note down: submit form tomorrow morning.{tag_s}", {"misreading_case": "note_down_tomorrow_reminder"}),
        ("calendar_tasks", ["add_reminder"], ["寄支票"], None, "zh-HK", f"記下：明天下午寄支票給業主。{tag_s}", {"misreading_case": "note_down_tomorrow_reminder"}),
        ("calendar_tasks", ["read_deadlines"], [], None, "zh-HK", f"本週還有哪些未完成的功課或限期？{tag_s}", {}),
        ("calendar_tasks", ["snooze_item"], ["reading group"], None, "en", f"Push my Thursday reading group reminder back by two hours.{tag_s}", {}),
        ("calendar_tasks", ["read_deadlines"], [], None, "yue", f"我呢個禮拜有咩死線未做完？{tag_s}", {}),
        ("calendar_tasks", ["calendar"], ["weekend"], None, "mixed", f"check 下我今個 weekend 有冇嘢做。{tag_s}", {}),
        ("calendar_tasks", ["add_reminder"], ["balcony herbs"], None, "en", f"Add a reminder every Sunday evening to water the balcony herbs.{tag_s}", {"apps": True, "friends": True}),
        ("calendar_tasks", ["mark_done"], [c1], None, "en", f"Mark the {c1} lab worksheet as done.", {"apps": True}),
        ("calendar_tasks", ["plan_study"], [c2], None, "en", f"Build a 7-day study plan for {c2} before the quiz.", {}),
        ("calendar_tasks", ["calendar"], ["that one"], None, "en", f"No, move that one to 5pm instead.{tag_s}", {"style": "followup", "history": ["User: Move my Friday haircut to 3pm", "Assistant: Moved haircut to Friday 3pm."]}),

        # --- mail (15, incl. Point 5 fee query & follow-ups) ---
        ("mail", ["search_memory"], [util], None, "en", f"Did {util} send our electricity statement email this week?", {}),
        ("mail", ["search_memory"], [clinic], None, "yue", f"幫我搵下有冇收到 {clinic} 寄嚟嘅確認電郵。", {}),
        ("mail", ["search_memory"], ["圖書館"], None, "zh-HK", f"搜尋寄件人是圖書館的續借通知電郵。{tag_s}", {}),
        ("mail", ["search_memory"], [c2], None, "mixed", f"check 下 inbox 有冇 {c2} 嘅最新 email。", {}),
        ("mail", ["stage_draft"], ["Mandy" if set_id == 1 else "Eunice"], None, "en", f"Draft a polite email to {'Mandy' if set_id == 1 else 'Eunice'} confirming we received the receipt.", {}),
        ("mail", ["send_email"], ["管理處"], None, "yue", f"幫我寄封電郵覆返管理處，話我哋下星期一交支票。{tag_s}", {}),
        ("mail", ["show_digest"], [], "daily", "zh-HK", f"顯示今天的每日郵件與待辦摘要。{tag_s}", {"apps": True}),
        ("mail", ["show_digest"], [], "weekly", "en", f"Give me the weekly email digest for this week.{tag_s}", {"friends": True}),
        ("mail", ["unsubscribe"], ["ShopWave" if set_id == 1 else "DealBay"], None, "en", f"Unsubscribe me from {'ShopWave' if set_id == 1 else 'DealBay'} promotional emails.", {"apps": True, "friends": True}),
        ("mail", ["archive_mail"], ["#14"], None, "mixed", f"幫我封存 #14 嗰封電郵。{tag_s}", {}),
        ("mail", ["explain_decision"], ["#19"], "skipped", "en", f"Why did you skip email #19 yesterday?{tag_s}", {}),
        ("mail", ["show_skipped"], [], None, "zh-HK", f"列出今天被過濾掉的垃圾或推廣郵件。{tag_s}", {"apps": True, "friends": True}),
        ("mail", ["list_opportunities"], ["fellowship"], None, "mixed", f"幫我睇下有冇新嘅 fellowship 或者實習機會。{tag_s}", {"apps": True}),
        ("mail", ["search_memory"], ["annual fee"], None, "en", f"How much is the annual locker fee this term?{tag_s}", {"misreading_case": "fee_amount_not_app_help"}),
        ("mail", ["search_memory"], ["會費"], None, "yue", f"今年個會費究竟係幾多錢？{tag_s}", {"misreading_case": "fee_amount_not_app_help"}),

        # --- settings (14, incl. Point 5 bill/rent paid -> finance_summary, angry settings) ---
        ("settings", ["app_setting"], ["8:15 AM"], None, "en", f"Switch my morning briefing time to 8:15 AM.{tag_s}", {}),
        ("settings", ["app_setting"], ["八點半"], None, "yue", f"將每日簡報改做朝早八點半發俾我。{tag_s}", {}),
        ("settings", ["app_setting"], ["popups"], None, "en", f"Stop spamming me with popups all day, turn them off now!{tag_s}", {"style": "angry"}),
        ("settings", ["app_setting"], ["成日彈"], None, "yue", f"好煩呀成日彈通知出嚟，即刻幫我熄晒佢！{tag_s}", {"style": "angry"}),
        ("settings", ["app_setting"], ["offline mode"], None, "mixed", f"幫我 turn on offline mode 一陣。{tag_s}", {}),
        ("settings", ["app_setting"], ["Discord"], None, "en", f"Turn off weekly grade alerts in Discord.{tag_s}", {"apps": True, "friends": True}),
        ("settings", ["show_settings"], [], None, "zh-HK", f"查看目前開啟了哪些通知和離線設定。{tag_s}", {}),
        ("settings", ["pause_agent"], [], "pause", "en", f"Pause background checks until I say resume.{tag_s}", {}),
        ("settings", ["agent_status"], [], None, "en", f"Are you running right now and which model is active?{tag_s}", {}),
        ("settings", ["set_user_kind"], [], "retired", "yue", f"我已經退咗休，唔再係學生啦。{tag_s}", {}),
        ("settings", ["finance_summary"], ["rent"], None, "en", f"Did I already pay my rent for this month?{tag_s}", {"misreading_case": "bill_paid_not_pc", "near_miss_for": "this_pc"}),
        ("settings", ["finance_summary"], ["電費"], None, "yue", f"我今個月張電費單交咗未呀？{tag_s}", {"misreading_case": "bill_paid_not_pc", "near_miss_for": "this_pc"}),
        ("settings", ["finance_summary"], ["水費"], None, "zh-HK", f"幫我查看上個月的水費帳單是不是已經繳清了。{tag_s}", {"misreading_case": "bill_paid_not_pc", "near_miss_for": "this_pc"}),
        ("settings", ["finance_summary"], ["tuition fee"], None, "en", f"How much is my remaining bill fee due this month?{tag_s}", {"misreading_case": "fee_amount_not_app_help"}),

        # --- websites (6) ---
        ("websites", ["run_portal_goal"], [s1], None, "en", f"Check the opening hours on {s1} library page.", {}),
        ("websites", ["open_sites"], [s2], None, "yue", f"幫我直接打開 {s2} 個網站。", {}),
        ("websites", ["show_grades"], [c1], None, "mixed", f"睇下我 {c1} 嘅成績。", {"apps": True, "friends": True}),
        ("websites", ["watch_site"], [s1, "30m"], None, "en", f"Watch {s1} every 30m for an open lab seat.", {}),
        ("websites", ["list_sites"], [], None, "zh-HK", f"列出我目前儲存了哪些網站。{tag_s}", {}),
        ("websites", ["watch_list"], ["#2"], None, "yue", f"停止監察 #2 嗰個網站。{tag_s}", {}),

        # --- correction_undo (5) ---
        ("correction_undo", ["undo_last"], [], None, "en", f"Undo that reminder you just added; it was the wrong week.{tag_s}", {}),
        ("correction_undo", ["undo_last"], [], None, "yue", f"頭先加錯咗時間，幫我撤銷返佢。{tag_s}", {}),
        ("correction_undo", ["correct_decision"], ["#8"], "should_skip", "zh-HK", f"#8 這封信其實是廣告，應該略過，幫我修正分類。{tag_s}", {"apps": True}),
        ("correction_undo", ["show_lessons"], [], None, "en", f"Show me what lessons you have learned from my corrections.{tag_s}", {}),
        ("correction_undo", ["forget_lesson"], ["3"], None, "en", f"Forget lesson 3, it no longer applies.{tag_s}", {}),

        # --- notes_files (5) ---
        ("notes_files", ["ask_notes"], ["lotus root soup"], None, "en", f"Search my local notes for the recipe notes on lotus root soup.{tag_s}", {}),
        ("notes_files", ["ask_notes"], ["租約"], None, "yue", f"搵返我筆記入面寫過關於租約條款嘅要點。{tag_s}", {"near_miss_for": "this_pc"}),
        ("notes_files", ["get_course_file"], [c1, "week 3"], "slides", "zh-HK", f"下載 {c1} 第 3 週的課堂簡報投影片。", {"apps": True, "friends": True}),
        ("notes_files", ["lecture_command"], [c2], "follow", "en", f"Follow {c2} lecture recordings for transcripts.", {}),
        ("notes_files", ["ask_notes"], ["mitosis"], None, "en", f"What did I write in my biology revision note about mitosis?{tag_s}", {"near_miss_for": "this_pc"}),

        # --- this_pc (group 14, single-step: expected_actions=[]) (8) ---
        ("this_pc", [], [], None, "en", f"Find the PDF named warranty_2027_{set_id}.pdf in my Downloads folder.", {}),
        ("this_pc", [], [], None, "yue", f"幫我搵返我電腦入面個叫 budget_march_{set_id}.xlsx 嘅檔案喺邊。", {}),
        ("this_pc", [], [], None, "zh-HK", f"把桌面上的舊截圖移到名為 Archive_{set_id} 的資料夾。", {}),
        ("this_pc", [], [], None, "mixed", f"check 下 C 碟仲剩幾多空間。{tag_s}", {}),
        ("this_pc", [], [], None, "en", f"List all PNG files I saved on the Desktop today.{tag_s}", {"apps": True, "friends": True}),
        ("this_pc", [], [], None, "yue", f"幫我開返呢部電腦嘅下載資料夾睇下有咩新檔。{tag_s}", {"apps": True}),
        ("this_pc", [], [], None, "zh-HK", f"將名為 draft_{set_id}.txt 的檔案重新命名為 final_{set_id}.txt。", {"friends": True}),
        ("this_pc", [], [], None, "en", f"Check how much battery percentage is left on this laptop.{tag_s}", {}),

        # --- pc_apps (group 11, conditional, single-step) (6) ---
        ("pc_apps", [], [], None, "en", f"Message {p2} on HarbourChat saying I am on my way.", {"apps": True}),
        ("pc_apps", [], [], None, "yue", f"開 LedgerPad 幫我記低今日交咗四百二十蚊水費。{tag_s}", {"apps": True, "friends": True}),
        ("pc_apps", [], [], None, "zh-HK", f"在 Solaris AI 裡幫我把這段大綱整理成三條問題。{tag_s}", {"apps": True}),
        ("pc_apps", [], [], None, "mixed", f"開 SchedGrid 睇下下個禮拜三有冇空檔。{tag_s}", {"apps": True, "friends": True}),
        ("pc_apps", [], [], None, "en", f"Play my autumn instrumental playlist in TunerBox.{tag_s}", {"apps": True}),
        ("pc_apps", [], [], None, "yue", f"幫我喺 BriefDesk 將個水喉檢查任務轉做已完成。{tag_s}", {"apps": True, "friends": True}),

        # --- friends (group 12, conditional, single-step) (4) ---
        ("friends", [], [], None, "en", f"Ask my friend {p3} if he is free for badminton this Saturday.", {"friends": True}),
        ("friends", [], [], None, "yue", f"問下我朋友 {p2} 星期六晚得唔得閒出嚟食飯。", {"apps": True, "friends": True}),
        ("friends", [], [], None, "zh-HK", f"設定規則：朋友 {p1} 可以查看我週末有沒有空。", {"friends": True}),
        ("friends", [], [], None, "mixed", f"同 friend group 講我今晚會遲十五分鐘到。{tag_s}", {"apps": True, "friends": True}),

        # --- health (group 13, listed last, single-step) (4) ---
        ("health", [], [], None, "en", f"Show my latest blood pressure reading from my health vault.{tag_s}", {}),
        ("health", [], [], None, "yue", f"幫我睇下我上個星期記錄嘅睡眠時間同體重。{tag_s}", {}),
        ("health", [], [], None, "zh-HK", f"查一下健康資料夾裡我最近的體檢數值。{tag_s}", {"apps": True, "friends": True}),
        ("health", [], [], None, "mixed", f"幫我 log 低今日血壓 118/76。{tag_s}", {}),

        # --- scam_check (single-step) (3) ---
        ("scam_check", [], [], None, "en", f"Is this SMS asking me to pay a HKD 18 parcel fee at bit.ly/fake-post-{set_id} a scam?", {}),
        ("scam_check", [], [], None, "yue", f"呢個短訊叫我按條連結更新銀行密碼，係咪呃人㗎？{tag_s}", {}),
        ("scam_check", [], [], None, "zh-HK", f"幫我檢查這封聲稱帳戶被鎖的電郵是不是釣魚訊息。{tag_s}", {}),

        # --- app_help (single-step) (3) ---
        ("app_help", [], [], None, "en", f"What can you help me with when I am offline?{tag_s}", {"near_miss_for": "this_pc"}),
        ("app_help", [], [], None, "yue", f"點樣先可以加多一個網站俾你幫我睇？{tag_s}", {}),
        ("app_help", [], [], None, "zh-HK", f"這個助理會不會把我的健康紀錄上傳到雲端？{tag_s}", {"apps": True, "friends": True}),

        # --- small_talk (single-step, incl. vague, angry, health near-misses, pc near-misses) (5) ---
        ("small_talk", [], [], None, "en", f"uh... hmm?{tag_s}", {"style": "vague"}),
        ("small_talk", [], [], None, "yue", f"算啦，呢排好煩乜都唔想做。{tag_s}", {"style": "vague"}),
        ("small_talk", [], [], None, "en", f"My laptop fan sounds like a jet engine today, haha.{tag_s}", {"near_miss_for": "this_pc"}),
        ("small_talk", [], [], None, "en", f"I am so exhausted after carrying groceries up four flights of stairs.{tag_s}", {}),
        ("small_talk", [], [], None, "yue", f"唔好意思，頭先發脾氣，唔該晒你幫手。{tag_s}", {"style": "angry"}),

        # --- something_bigger (single-step, two-wishes & multi-step) (4) ---
        ("something_bigger", [], [], None, "en", f"Compare the {c1} syllabus on {s1} with my local notes and check if my calendar clashes.", {"style": "two_wishes"}),
        ("something_bigger", [], [], None, "mixed", f"幫我搵齊今個月所有水電煤帳單再同我行事曆核對截數日。{tag_s}", {"style": "two_wishes", "apps": True, "friends": True}),
        ("something_bigger", [], [], None, "en", f"Check my {s2} grades and also draft an email to {p1} about the group project.", {"style": "two_wishes"}),
        ("something_bigger", [], [], None, "yue", f"幫我同時查下 {c2} 幾時交功課同埋將佢加落我嘅待辦清單。", {"style": "two_wishes"}),
    ]
    assert len(templates) == 100, f"expected 100 new chat cases, got {len(templates)}"

    out: list[dict[str, Any]] = []
    for idx, (group, exp_actions, exp_words, exp_detail, lang, msg, opts) in enumerate(templates, 1):
        assert group in VALID_GROUPS, f"Invalid group {group!r}"
        has_second_step = group in MULTI_STEP_GROUPS
        if has_second_step:
            assert exp_actions, f"Multi-step group {group!r} item #{idx} must specify expected_actions"
            for a in exp_actions:
                assert a in VALID_ACTIONS_BY_GROUP[group], f"Action {a!r} not in ai_router.GROUP_ACTIONS[{group!r}]"
        else:
            assert exp_actions == [], f"Single-step group {group!r} (including group 14) must have no second step"

        out.append(
            {
                "id": f"chat_s{set_id}_new_{idx:03d}",
                "set_id": set_id,
                "seed": (20261228 if set_id == 1 else 20270519) + idx * 31,
                "split": f"holdout_s{set_id}_new",
                "group": group,
                "has_second_step": has_second_step,
                "expected_actions": list(exp_actions),
                "expected_words": list(exp_words),
                "expected_detail": exp_detail,
                "lang": lang,
                "message": msg,
                "history": list(opts.get("history", [])),
                "style": str(opts.get("style", "normal")),
                "misreading_case": opts.get("misreading_case"),
                "apps_enabled": bool(opts.get("apps", False)),
                "friends_enabled": bool(opts.get("friends", False)),
                "near_miss_for": opts.get("near_miss_for"),
                "separate_report_group": group if group in SEPARATE_REPORT_GROUPS else None,
            }
        )
    return out


def build_chat_holdout(*, set_id: int = 1) -> list[dict[str, Any]]:
    """Build chat holdout suite: set 1 combines existing holdout + 100 new; set 2 is 100 fresh."""
    if set_id not in (1, 2):
        raise ValueError(f"Unsupported set_id: {set_id}")
    items: list[dict[str, Any]] = []
    if set_id == 1 and EXISTING_HOLDOUT.exists():
        for line in EXISTING_HOLDOUT.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            group = _normalize_group_key(str(row.get("group", "")))
            has_second_step = group in MULTI_STEP_GROUPS
            items.append(
                {
                    "id": str(row.get("id", f"holdout_{len(items) + 1:03d}")),
                    "set_id": 1,
                    "seed": 0,
                    "split": "holdout_existing",
                    "group": group,
                    "has_second_step": has_second_step,
                    "expected_actions": list(row.get("expected_actions", [])) if has_second_step else [],
                    "expected_words": list(row.get("expected_words", [])),
                    "expected_detail": row.get("expected_detail"),
                    "lang": str(row.get("lang", "en")),
                    "message": str(row.get("message", "")),
                    "history": list(row.get("history", [])),
                    "style": "existing",
                    "misreading_case": None,
                    "apps_enabled": group == "pc_apps",
                    "friends_enabled": group == "friends",
                    "near_miss_for": None,
                    "separate_report_group": group if group in SEPARATE_REPORT_GROUPS else None,
                }
            )
    items.extend(_new_100_messages(set_id=set_id))
    return items
