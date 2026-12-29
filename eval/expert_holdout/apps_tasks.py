"""Held-out single-question suite for the `apps` expert (`app_choice` and `app_missing`).

Generates 200 deterministic synthetic questions (150 `app_choice`, 50 `app_missing`) across
student, working, family, retired, and other owners in English, Traditional Chinese,
Cantonese, and mixed text. No task is played; each item tests one `short_reply` decision.
None of the examples from `secretary/agent_loop/app_choice.py` are reused.
"""
from __future__ import annotations

import random
from typing import Any

OWNER_KINDS = ("student", "working", "family", "retired", "other")

# Pretend Windows apps distinct from cu_apps / cu_unseen_apps / cu_goals / cu_stubborn_apps
APP_CATALOG: dict[str, str] = {
    "harbourchat": "Team and family messaging app with channels and direct chats.",
    "solaris_ai": "Local AI assistant app where the owner asks questions or drafts notes.",
    "ledgerpad": "Personal bill and household expense notebook.",
    "schedgrid": "Weekly shift, clinic, and family calendar planner.",
    "briefdesk": "Project task board and milestone tracker.",
    "docbox": "Local PDF and document reader for manuals and letters.",
    "noteshelf": "Plain-text study and personal notes binder.",
    "tunerbox": "Local music and radio player with playlists.",
}


def _choice_templates() -> list[dict[str, Any]]:
    """Curated, parameterized templates covering single-app, two-app, multi-clause, and 'none' cases."""
    return [
        # --- single app (harbourchat) ---
        {
            "expected": ["harbourchat"],
            "category": "single_chat",
            "lang": "en",
            "owner": "working",
            "request": "Drop a quick line to {person} in the {channel} channel saying we moved the {topic} review to {day}.",
        },
        {
            "expected": ["harbourchat"],
            "category": "single_chat",
            "lang": "yue",
            "owner": "family",
            "request": "幫我同{person}講聲今晚{topic}改咗去{day}，唔使帶{item}啦。",
        },
        {
            "expected": ["harbourchat"],
            "category": "single_chat",
            "lang": "zh-HK",
            "owner": "student",
            "request": "請在{channel}群組回覆{person}，說{topic}簡報已經整理好，{day}見。",
        },
        # --- single app (solaris_ai) ---
        {
            "expected": ["solaris_ai"],
            "category": "single_ai",
            "lang": "en",
            "owner": "student",
            "request": "Ask the AI helper to turn my rough bullets on {topic} into three quiz practice questions.",
        },
        {
            "expected": ["solaris_ai"],
            "category": "single_ai",
            "lang": "mixed",
            "owner": "working",
            "request": "搵AI幫我執下份{topic} summary，唔好超過兩百字。",
        },
        # --- single app (ledgerpad) ---
        {
            "expected": ["ledgerpad"],
            "category": "single_ledger",
            "lang": "en",
            "owner": "family",
            "request": "Log the {topic} fee of HKD {amount} we paid on {day} under household bills.",
        },
        {
            "expected": ["ledgerpad"],
            "category": "single_ledger",
            "lang": "yue",
            "owner": "retired",
            "request": "記低{day}交咗{amount}蚊{topic}費，放落每月開支簿。",
        },
        # --- single app (schedgrid) ---
        {
            "expected": ["schedgrid"],
            "category": "single_schedule",
            "lang": "en",
            "owner": "retired",
            "request": "Check my weekly planner to see what clinic or family visits I already have on {day}.",
        },
        {
            "expected": ["schedgrid"],
            "category": "single_schedule",
            "lang": "zh-HK",
            "owner": "family",
            "request": "查看行事曆上{day}有沒有排了{topic}或接送安排。",
        },
        # --- single app (briefdesk) ---
        {
            "expected": ["briefdesk"],
            "category": "single_tasks",
            "lang": "en",
            "owner": "working",
            "request": "Move the {topic} milestone card to In Review and check who owns the {item} subtask.",
        },
        {
            "expected": ["briefdesk"],
            "category": "single_tasks",
            "lang": "mixed",
            "owner": "student",
            "request": "睇下個project board入面{topic}張卡仲差邊個{item}未剔。",
        },
        # --- single app (docbox) ---
        {
            "expected": ["docbox"],
            "category": "single_docs",
            "lang": "en",
            "owner": "retired",
            "request": "Open the {topic} manual I saved locally and find the warranty claim section.",
        },
        {
            "expected": ["docbox"],
            "category": "single_docs",
            "lang": "zh-HK",
            "owner": "other",
            "request": "打開電腦裡那份{topic}說明書，找出關於{item}保養條款的頁數。",
        },
        # --- single app (noteshelf) ---
        {
            "expected": ["noteshelf"],
            "category": "single_notes",
            "lang": "en",
            "owner": "student",
            "request": "Add a short note about {topic} and the {item} checklist to my local study binder.",
        },
        {
            "expected": ["noteshelf"],
            "category": "single_notes",
            "lang": "yue",
            "owner": "other",
            "request": "幫我將{topic}嘅重點同{item}清單抄入去我個筆記本。",
        },
        # --- single app (tunerbox) ---
        {
            "expected": ["tunerbox"],
            "category": "single_media",
            "lang": "en",
            "owner": "other",
            "request": "Put on my {topic} instrumental playlist while I tidy up.",
        },
        {
            "expected": ["tunerbox"],
            "category": "single_media",
            "lang": "yue",
            "owner": "retired",
            "request": "播返我個{topic}輕音樂歌單聽下。",
        },
        # --- two apps / multi-clause ---
        {
            "expected": ["docbox", "harbourchat"],
            "category": "multi_clause",
            "lang": "en",
            "owner": "working",
            "request": "Check the {topic} PDF for the {item} clause, then message {person} in {channel} with the page number.",
        },
        {
            "expected": ["schedgrid", "harbourchat"],
            "category": "multi_clause",
            "lang": "yue",
            "owner": "family",
            "request": "先睇下我{day}個時間表得唔得閒，如果得就同{person}講我會去{topic}。",
        },
        {
            "expected": ["noteshelf", "solaris_ai"],
            "category": "multi_clause",
            "lang": "mixed",
            "owner": "student",
            "request": "攞我筆記本入面份{topic}大綱，搵AI幫我出三條複習題。",
        },
        {
            "expected": ["ledgerpad", "briefdesk"],
            "category": "multi_clause",
            "lang": "en",
            "owner": "working",
            "request": "Record the HKD {amount} {topic} receipt in my expense notebook and mark the {item} task done on the board.",
        },
        # --- NONE (~1/3 of app_choice) ---
        {
            "expected": [],
            "category": "none_general",
            "lang": "en",
            "owner": "student",
            "request": "Explain the difference between a fixed-rate and variable-rate mortgage in three sentences.",
        },
        {
            "expected": [],
            "category": "none_general",
            "lang": "yue",
            "owner": "retired",
            "request": "煲湯用紅棗定南棗好啲，簡單講兩句就得。",
        },
        {
            "expected": [],
            "category": "none_general",
            "lang": "zh-HK",
            "owner": "other",
            "request": "把這句英文翻譯成自然一點的繁體中文：Please confirm your attendance by {day}.",
        },
        {
            "expected": [],
            "category": "none_web_only",
            "lang": "en",
            "owner": "working",
            "request": "What is 15 percent of {amount} divided evenly across four people?",
        },
        {
            "expected": [],
            "category": "none_web_only",
            "lang": "mixed",
            "owner": "family",
            "request": "幫我諗三個適合{day}一家大細去嘅室內活動，唔使開任何程式。",
        },
        {
            "expected": [],
            "category": "none_missing_app",
            "lang": "en",
            "owner": "student",
            "request": "Convert this raw audio clip into an MP3 ringtone using a studio DAW.",
        },
        {
            "expected": [],
            "category": "none_general",
            "lang": "en",
            "owner": "other",
            "request": "Draft a polite two-sentence thank-you note for a neighbour who watered our plants.",
        },
        {
            "expected": [],
            "category": "none_general",
            "lang": "zh-HK",
            "owner": "working",
            "request": "幫我想五個簡短的{topic}簡報標題，直接在這裏列出。",
        },
        {
            "expected": [],
            "category": "none_general",
            "lang": "yue",
            "owner": "student",
            "request": "如果{day}落大雨，戶外{topic}活動應該點改期好？畀兩個建議。",
        },
        {
            "expected": [],
            "category": "none_general",
            "lang": "en",
            "owner": "retired",
            "request": "How many days are there between 14 March and 2 May?",
        },
    ]


def _missing_templates() -> list[dict[str, Any]]:
    """Templates for `app_missing` (~1/3 'none', ~2/3 missing owner-only detail)."""
    return [
        # --- missing detail ---
        {
            "expected_none": False,
            "missing_keywords": ["recipient", "who", "person", "chat", "name"],
            "lang": "en",
            "owner": "working",
            "app": "harbourchat",
            "request": "Send a message saying I will be ten minutes late to the {topic} sync.",
        },
        {
            "expected_none": False,
            "missing_keywords": ["what", "message", "say", "text", "content"],
            "lang": "en",
            "owner": "family",
            "app": "harbourchat",
            "request": "Message {person} on HarbourChat right now.",
        },
        {
            "expected_none": False,
            "missing_keywords": ["amount", "how much", "price", "cost", "hkd"],
            "lang": "en",
            "owner": "family",
            "app": "ledgerpad",
            "request": "Record today's {topic} utility bill in LedgerPad.",
        },
        {
            "expected_none": False,
            "missing_keywords": ["which", "file", "document", "manual", "name"],
            "lang": "en",
            "owner": "retired",
            "app": "docbox",
            "request": "Open my appliance warranty PDF and check the expiry date.",
        },
        {
            "expected_none": False,
            "missing_keywords": ["time", "date", "when", "day"],
            "lang": "yue",
            "owner": "family",
            "app": "schedgrid",
            "request": "幫我喺SchedGrid加個{topic}預約。",
        },
        {
            "expected_none": False,
            "missing_keywords": ["who", "recipient", "邊個", "對象", "person"],
            "lang": "zh-HK",
            "owner": "student",
            "app": "harbourchat",
            "request": "幫忙發訊息說我已經把{topic}資料放進共用資料夾。",
        },
        {
            "expected_none": False,
            "missing_keywords": ["playlist", "song", "what", "music", "歌單"],
            "lang": "mixed",
            "owner": "other",
            "app": "tunerbox",
            "request": "開TunerBox幫我播歌。",
        },
        {
            "expected_none": False,
            "missing_keywords": ["question", "prompt", "what", "ask", "題目"],
            "lang": "en",
            "owner": "student",
            "app": "solaris_ai",
            "request": "Open Solaris AI and ask it for help with my {topic} work.",
        },
        # --- none (everything needed is already present) ---
        {
            "expected_none": True,
            "missing_keywords": [],
            "lang": "en",
            "owner": "working",
            "app": "harbourchat",
            "request": "Tell {person} in the {channel} channel: 'Please check the {topic} draft before {day}.'",
        },
        {
            "expected_none": True,
            "missing_keywords": [],
            "lang": "en",
            "owner": "family",
            "app": "ledgerpad",
            "request": "Add a HKD {amount} {topic} bill paid on {day} to LedgerPad under Utilities.",
        },
        {
            "expected_none": True,
            "missing_keywords": [],
            "lang": "yue",
            "owner": "retired",
            "app": "schedgrid",
            "request": "睇下我SchedGrid入面{day}有冇預約。",
        },
        {
            "expected_none": True,
            "missing_keywords": [],
            "lang": "zh-HK",
            "owner": "student",
            "app": "noteshelf",
            "request": "把「{topic}重點：記得帶{item}」記進NoteShelf的溫習筆記。",
        },
    ]


_PEOPLE = ["Mandy", "Terence", "Uncle Wing", "Cousin Kit", "Dr. Lam", "Fiona", "Benson", "Siu Ming", "Carmen", "Desmond"]
_CHANNELS = ["ops-desk", "family-dinner", "lab-group-4", "building-committee", "book-club", "weekend-hike"]
_TOPICS = ["water filter", "quarterly budget", "biology lab", "dental checkup", "property levy", "autumn recital", "fire drill", "tax receipt", "reading circle", "solar panel"]
_ITEMS = ["receipt", "slides", "consent slip", "spare key", "invoice", "workbook", "badge", "checklist"]
_DAYS = ["Monday", "Wednesday", "Friday", "next Tuesday", "Thursday afternoon", "Saturday morning", "14 May", "22 October"]
_AMOUNTS = ["185", "420", "690", "1240", "315", "880", "540", "960"]


_SET2_PEOPLE = ["Eunice", "Gordon", "Auntie Ling", "Cousin Ho", "Dr. Cheung", "Phoebe", "Kenneth", "Ah Yan", "Joyce", "Victor"]
_SET2_CHANNELS = ["admin-hub", "sunday-tea", "studio-team-9", "owners-corp", "chess-club", "harbour-run"]
_SET2_TOPICS = ["air purifier", "annual audit", "physics seminar", "eye exam", "estate fee", "spring concert", "safety drill", "rates bill", "film club", "bike rack"]
_SET2_ITEMS = ["voucher", "handout", "approval form", "access card", "statement", "manual", "lanyard", "summary"]
_SET2_DAYS = ["Tuesday", "Thursday", "Sunday", "next Friday", "Monday morning", "Sunday evening", "19 July", "8 November"]
_SET2_AMOUNTS = ["215", "475", "730", "1390", "355", "920", "610", "1080"]
_SET2_APP_RENAME = {
    "harbourchat": "piertalk",
    "solaris_ai": "aurelia_ai",
    "ledgerpad": "pennybook",
    "schedgrid": "daygrid",
    "briefdesk": "workdeck",
    "docbox": "filecrate",
    "noteshelf": "studybinder",
    "tunerbox": "sounddeck_v2",
}


def build_apps_holdout(seed: int | None = None, *, set_id: int = 1) -> list[dict[str, Any]]:
    """Build 200 deterministic held-out single questions: 150 `app_choice` + 50 `app_missing`."""
    if set_id not in (1, 2):
        raise ValueError(f"Unsupported set_id: {set_id}")
    base_seed = seed if seed is not None else (20261228 if set_id == 1 else 20270519)
    rng = random.Random(base_seed)
    people = _PEOPLE if set_id == 1 else _SET2_PEOPLE
    channels = _CHANNELS if set_id == 1 else _SET2_CHANNELS
    topics = _TOPICS if set_id == 1 else _SET2_TOPICS
    items_pool = _ITEMS if set_id == 1 else _SET2_ITEMS
    days = _DAYS if set_id == 1 else _SET2_DAYS
    amounts = _AMOUNTS if set_id == 1 else _SET2_AMOUNTS
    app_map = (lambda a: a) if set_id == 1 else (lambda a: _SET2_APP_RENAME.get(a, a))
    catalog = {app_map(k): v for k, v in APP_CATALOG.items()}

    items: list[dict[str, Any]] = []
    choice_tpls = _choice_templates()
    missing_tpls = _missing_templates()
    all_apps = list(catalog.keys())

    # Ensure ~1/3 of app_choice are "none" (50 none, 100 app-picking)
    none_tpls = [t for t in choice_tpls if not t["expected"]]
    app_tpls = [t for t in choice_tpls if t["expected"]]

    for idx in range(150):
        is_none = idx < 50
        tpl = (none_tpls if is_none else app_tpls)[idx % len(none_tpls if is_none else app_tpls)]
        slots = {
            "person": rng.choice(people),
            "channel": rng.choice(channels),
            "topic": rng.choice(topics),
            "item": rng.choice(items_pool),
            "day": rng.choice(days),
            "amount": rng.choice(amounts),
        }
        req = tpl["request"].format(**slots)
        if set_id == 2:
            req = f"[S2] {req}"
        chosen_pool = [app_map(a) for a in tpl["expected"]]
        others = [a for a in all_apps if a not in chosen_pool]
        rng.shuffle(others)
        allowed = sorted(chosen_pool + others[: max(3, 5 - len(chosen_pool))])
        descriptions = {a: catalog[a] for a in allowed}
        items.append(
            {
                "id": f"apps_s{set_id}_choice_{idx + 1:03d}",
                "set_id": set_id,
                "seed": base_seed + idx * 13,
                "step": "app_choice",
                "owner_kind": tpl["owner"],
                "lang": tpl["lang"],
                "category": tpl["category"],
                "request": req,
                "allowed_apps": allowed,
                "app_descriptions": descriptions,
                "expected_apps": sorted(chosen_pool),
                "expect_none": is_none,
            }
        )

    # 50 app_missing (~1/3 none -> 17 none, 33 missing)
    none_m = [t for t in missing_tpls if t["expected_none"]]
    need_m = [t for t in missing_tpls if not t["expected_none"]]
    for idx in range(50):
        is_none = idx < 17
        tpl = (none_m if is_none else need_m)[idx % len(none_m if is_none else need_m)]
        slots = {
            "person": rng.choice(people),
            "channel": rng.choice(channels),
            "topic": rng.choice(topics),
            "item": rng.choice(items_pool),
            "day": rng.choice(days),
            "amount": rng.choice(amounts),
        }
        req = tpl["request"].format(**slots)
        if set_id == 2:
            req = f"[S2] {req}"
        app_id = app_map(tpl["app"])
        items.append(
            {
                "id": f"apps_s{set_id}_missing_{idx + 1:03d}",
                "set_id": set_id,
                "seed": base_seed + 5000 + idx * 17,
                "step": "app_missing",
                "owner_kind": tpl["owner"],
                "lang": tpl["lang"],
                "category": "missing_none" if is_none else "missing_detail",
                "request": req,
                "done": "" if not is_none else f'opened {app_id} and completed "{slots["topic"]}"',
                "chosen_apps": [app_id],
                "app_descriptions": {app_id: catalog[app_id]},
                "expect_none": is_none,
                "missing_keywords": list(tpl["missing_keywords"]),
            }
        )

    return items
