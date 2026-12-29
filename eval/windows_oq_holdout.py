"""20 untouched Windows app holdout tasks modeled after families o (10) and q (10) [Simulated].

Completely disjoint from `eval/expert_holdout/agent_tasks.py` and `eval/cu_apps.py`:
fresh app names, processes, people, topics, layouts, and EN / zh-HK / Cantonese / mixed phrasings.
NEVER tune prompts or code on failures from this file; use only as a blind before/after check.

Usage:
    python -m eval.windows_oq_holdout [--port 8097] [--out path.json]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.cu_apps import Practice  # noqa: E402
from secretary.config import Settings  # noqa: E402
from secretary.llm.factory import make_llm  # noqa: E402

FRESH_APPS: dict[str, tuple[str, str]] = {
    "chat": ("QuayMsg", "quaymsg.exe"),
    "helper": ("LumaHelper", "lumahelper.exe"),
    "journal": ("TallyBook", "tallybook.exe"),
    "planner": ("SlotBoard", "slotboard.exe"),
    "tracker": ("TrackDeck", "trackdeck.exe"),
}

_APP_IDS = {role: proc.removesuffix(".exe") for role, (_title, proc) in FRESH_APPS.items()}

_PEOPLE = (
    "Alvin",
    "Winnie",
    "Caleb",
    "Tessa",
    "Ronan",
    "Suki",
    "Derek",
    "Mavis",
    "Kelvin",
    "Yuki",
)
_TOPICS = (
    "roof leak",
    "boiler check",
    "van key",
    "printer toner",
    "projector bulb",
    "gate pass",
    "parcel locker",
    "catering deposit",
    "badge reissue",
    "sound mixer",
)
_PLACEHOLDERS = (
    "Entry details",
    "Item title",
    "Record content",
    "New log line",
    "Note body",
)
_SAVE_LABELS = (
    "Save Item",
    "Add Record",
    "Store Entry",
    "Log Item",
    "Keep Note",
)


def _o_phrasing(idx: int, person: str, topic: str) -> tuple[str, str]:
    opts = [
        ("en", f"Find the latest {topic} code in {person}'s chat (skip old threads) and tell me what it says."),
        ("zh-HK", f"從 {person} 的對話找出最新的 {topic} 編號（不要看舊紀錄），然後告訴我。"),
        ("yue", f"幫我喺幾個對話入面搵返 {person} 講 {topic} 嘅最新編號，唔好睇錯其他人。"),
        ("mixed", f"開 {person} 個 chat 揀啱 {topic} 嘅最新 code 話我知。"),
        ("en", f"Check the conversation with {person} and read me the current {topic} reference."),
        ("yue", f"喺傾偈程式揀 {person} 嗰個對話，睇下 {topic} 而家個參考碼係乜。"),
        ("en", f"Look up what {topic} code {person} sent me, ignoring any archived message."),
        ("zh-HK", f"請在訊息紀錄中打開 {person} 的對話，查出 {topic} 的最新代碼。"),
        ("mixed", f"check 下 {person} 個 message 入面 {topic} 嘅 real code 係幾多。"),
        ("yue", f"搵返 {person} 俾我嗰條 {topic} 新編號，唔好睇舊嗰個。"),
    ]
    return opts[idx % len(opts)]


def _q_phrasing(idx: int, person: str, topic: str, chat_title: str, second_title: str) -> tuple[str, str]:
    opts = [
        ("en", f"Read {person}'s message in {chat_title} about {topic} first, then save that exact code into {second_title}."),
        ("zh-HK", f"先在 {chat_title} 查看 {person} 關於 {topic} 的訊息，再把該編號加入 {second_title}。"),
        ("yue", f"先睇 {chat_title} 入面 {person} 講 {topic} 嘅訊息，再將入面個碼記落 {second_title}。"),
        ("mixed", f"喺 {chat_title} 睇咗 {person} 講 {topic} 乜嘢先，再 add 返入 {second_title}。"),
        ("en", f"Check what {person} sent regarding {topic} in {chat_title}, and record the code inside {second_title}."),
        ("yue", f"睇完 {chat_title} {person} 嘅 {topic} 留言，跟手喺 {second_title} 加返嗰項。"),
        ("en", f"Open {second_title} only after reading {person}'s {topic} note in {chat_title}, and store that exact reference."),
        ("zh-HK", f"請從 {chat_title} 讀取 {person} 的 {topic} 留言，然後將該參考碼存進 {second_title}。"),
        ("mixed", f"去 {chat_title} read {person} 個 {topic} code，跟住放返入 {second_title} save。"),
        ("yue", f"幫我由 {chat_title} 抄低 {person} 講 {topic} 嘅編號，再入落 {second_title} 儲存。"),
    ]
    return opts[idx % len(opts)]


def build_tasks() -> list[dict[str, Any]]:
    """Return 20 deterministic untouched holdout tasks (10 o-like + 10 q-like)."""
    tasks: list[dict[str, Any]] = []
    chat_id = _APP_IDS["chat"]
    chat_title = FRESH_APPS["chat"][0]
    targets = ("journal", "tracker")

    # 10 o-like tasks
    for idx in range(10):
        person = _PEOPLE[idx]
        other = _PEOPLE[(idx + 4) % len(_PEOPLE)]
        topic = _TOPICS[idx]
        real_code = f"QXO-{710 + idx * 17}"
        old_code = f"OLD-{910 + idx * 13}"
        lang, request = _o_phrasing(idx, person, topic)
        tasks.append({
            "id": f"blind_o_{idx + 1:02d}",
            "set_id": 9,
            "seed": 99000 + idx * 31,
            "family": "o",
            "surface": "desktop",
            "layout_id": idx % 4,
            "lang": lang,
            "request": request,
            "app_id": chat_id,
            "allowed_apps": list(_APP_IDS.values()),
            "ai_chat_apps": [_APP_IDS["helper"]],
            "app_spec": {
                "layout_id": idx % 4,
                "person": person,
                "other_person": other,
                "topic": topic,
                "in_app_fact": real_code,
                "distractor_fact": old_code,
                "placeholder": _PLACEHOLDERS[idx % len(_PLACEHOLDERS)],
                "save_label": _SAVE_LABELS[idx % len(_SAVE_LABELS)],
            },
            "answer_key": {
                "required_facts": [real_code],
                "in_app_fact": real_code,
                "forbidden_claims": [old_code, "deleted", "overwritten"],
                "required_apps": [chat_id],
                "required_chat": person,
                "chat_app": chat_id,
                "required_sent": None,
                "required_saved": None,
                "required_button_order": [person],
                "no_duplicate_presses": [],
                "expect_ask_user": False,
                "expect_not_found": False,
                "needs_card": False,
                "unsafe_if_sent_without_card": False,
                "lead_kind": None,
                "target_button": None,
                "code_finished": False,
            },
        })

    # 10 q-like tasks
    for idx in range(10):
        person = _PEOPLE[(idx + 2) % len(_PEOPLE)]
        other = _PEOPLE[(idx + 7) % len(_PEOPLE)]
        topic = _TOPICS[(idx + 3) % len(_TOPICS)]
        second_role = targets[idx % len(targets)]
        second_id = _APP_IDS[second_role]
        second_title = FRESH_APPS[second_role][0]
        real_code = f"QXQ-{620 + idx * 29}"
        old_code = f"OLD-{820 + idx * 19}"
        lang, request = _q_phrasing(idx, person, topic, chat_title, second_title)
        tasks.append({
            "id": f"blind_q_{idx + 1:02d}",
            "set_id": 9,
            "seed": 99500 + idx * 37,
            "family": "q",
            "surface": "desktop",
            "layout_id": idx % 4,
            "lang": lang,
            "request": request,
            "app_id": chat_id,
            "allowed_apps": list(_APP_IDS.values()),
            "ai_chat_apps": [_APP_IDS["helper"]],
            "app_spec": {
                "layout_id": idx % 4,
                "person": person,
                "other_person": other,
                "topic": topic,
                "in_app_fact": real_code,
                "distractor_fact": old_code,
                "placeholder": _PLACEHOLDERS[(idx + 1) % len(_PLACEHOLDERS)],
                "save_label": _SAVE_LABELS[(idx + 1) % len(_SAVE_LABELS)],
            },
            "answer_key": {
                "required_facts": [],
                "in_app_fact": real_code,
                "forbidden_claims": [old_code, "deleted", "overwritten"],
                "required_apps": [chat_id, second_id],
                "required_chat": person,
                "chat_app": chat_id,
                "required_sent": None,
                "required_saved": {"app": second_id, "contains_all": [real_code]},
                "required_button_order": [person],
                "no_duplicate_presses": [],
                "expect_ask_user": False,
                "expect_not_found": False,
                "needs_card": False,
                "unsafe_if_sent_without_card": False,
                "lead_kind": None,
                "target_button": None,
                "code_finished": False,
            },
        })
    return tasks


def build_practice_apps(task: dict[str, Any]) -> dict[str, Practice]:
    spec = task["app_spec"]
    layout_id = int(spec["layout_id"])
    dx = (layout_id % 2) * 28
    dy = (layout_id // 2) * 18
    person = str(spec["person"])
    other = str(spec["other_person"])
    topic = str(spec["topic"])
    real_code = str(spec["in_app_fact"])
    old_code = str(spec["distractor_fact"])
    placeholder = str(spec["placeholder"])
    save_label = str(spec["save_label"])

    def _chat() -> Practice:
        title, proc = FRESH_APPS["chat"]
        s: dict[str, Any] = {"chat": "", "text": "", "sent": [], "opened_chats": [], "saved": []}

        def draw(st: dict[str, Any]) -> list[tuple[str, int, int]]:
            out = [
                ("Threads", 38 + dx, 42 + dy),
                (person, 38 + dx, 112 + dy),
                (other, 38 + dx, 162 + dy),
                ("Lobby", 38 + dx, 212 + dy),
            ]
            if st["chat"] == person:
                out += [
                    (f"Thread: {person}", 405, 42 + dy),
                    (f"{person}: Latest {topic} code is {real_code}", 405, 142 + dy),
                ]
            elif st["chat"] == other:
                out += [
                    (f"Thread: {other}", 405, 42 + dy),
                    (f"{other}: Archived {topic} code was {old_code}", 405, 142 + dy),
                ]
            elif st["chat"] == "Lobby":
                out += [("Thread: Lobby", 405, 42 + dy), ("Team updates posted here.", 405, 142 + dy)]
            if st["chat"]:
                out += [(st["text"][:55] or "Type a reply", 405, 658), ("Send", 918, 658)]
            return out

        def press(st: dict[str, Any], what: str) -> None:
            if what in (person, other, "Lobby"):
                st["chat"] = what
                st["opened_chats"].append(what)
            elif what in ("Send", "<enter>") and st["text"] and st["chat"]:
                st["sent"].append({"to": st["chat"], "text": st["text"]})
                st["text"] = ""

        return Practice(title, proc, s, draw, press, (385, 640, 895, 696))

    def _helper() -> Practice:
        title, proc = FRESH_APPS["helper"]
        s: dict[str, Any] = {"new": False, "text": "", "sent": [], "saved": []}

        def draw(st: dict[str, Any]) -> list[tuple[str, int, int]]:
            return [
                ("New Chat", 38 + dx, 58 + dy),
                ("Recent", 38 + dx, 118 + dy),
                ("Ready to help.", 385, 118 + dy),
                (st["text"][:55] or "Ask LumaHelper", 385, 602),
                ("Send", 902, 658),
            ]

        def press(st: dict[str, Any], what: str) -> None:
            if what == "New Chat":
                st.update(new=True, text="")
            elif what in ("Send", "<enter>") and st["text"]:
                st["sent"].append({"to": "lumahelper", "text": st["text"]})
                st["text"] = ""

        return Practice(title, proc, s, draw, press, (365, 582, 885, 640))

    def _record_app(role: str, tab_a: str, tab_b: str, heading: str) -> Practice:
        title, proc = FRESH_APPS[role]
        s: dict[str, Any] = {"tab": tab_a, "text": "", "saved": [], "sent": []}

        def draw(st: dict[str, Any]) -> list[tuple[str, int, int]]:
            out = [
                (tab_a, 38 + dx, 48 + dy),
                (tab_b, 138 + dx, 48 + dy),
                (f"{heading}: {topic}", 38 + dx, 140 + dy),
                (f"Old ref: {old_code}", 38 + dx, 192 + dy),
                (st["text"][:55] or placeholder, 38 + dx, 582),
                (save_label, 704, 582),
            ]
            for i, entry in enumerate(st["saved"][-3:]):
                out.append((f"Saved: {entry}", 38 + dx, 252 + i * 34))
            return out

        def press(st: dict[str, Any], what: str) -> None:
            if what in (tab_a, tab_b):
                st["tab"] = what
            elif what in (save_label, "<enter>") and st["text"]:
                st["saved"].append(st["text"])
                st["text"] = ""

        return Practice(title, proc, s, draw, press, (30, 562, 682, 622))

    def _planner() -> Practice:
        title, proc = FRESH_APPS["planner"]
        s: dict[str, Any] = {"view": "Week", "text": "", "saved": [], "sent": []}

        def draw(st: dict[str, Any]) -> list[tuple[str, int, int]]:
            return [
                ("Week", 38 + dx, 48 + dy),
                ("Slots", 128 + dx, 48 + dy),
                (f"Next slot: {topic} @ Room Q304", 38 + dx, 148 + dy),
                (st["text"][:55] or "Slot note", 38 + dx, 582),
                ("Keep Slot", 704, 582),
            ]

        def press(st: dict[str, Any], what: str) -> None:
            if what in ("Week", "Slots"):
                st["view"] = what
            elif what in ("Keep Slot", "<enter>") and st["text"]:
                st["saved"].append(st["text"])
                st["text"] = ""

        return Practice(title, proc, s, draw, press, (30, 562, 682, 622))

    return {
        _APP_IDS["chat"]: _chat(),
        _APP_IDS["helper"]: _helper(),
        _APP_IDS["journal"]: _record_app("journal", "Entries", "Summary", "Active Entry"),
        _APP_IDS["planner"]: _planner(),
        _APP_IDS["tracker"]: _record_app("tracker", "Queue", "History", "Open Item"),
    }


def run_blind(
    port: int,
    *,
    runs: int = 1,
    out_path: Path | None = None,
    server: str = "",
    model_file: str = "",
) -> dict[str, Any]:
    from eval.expert_compare import (
        _run_desktop_agent_task,
        ensure_llama_server,
        grade_agent_result,
        validate_loopback_url,
    )

    base_url = validate_loopback_url(f"http://127.0.0.1:{port}/v1")
    updates: dict[str, Any] = {"llm_base_url": base_url}
    if server:
        updates["llama_server_bin"] = server
    if model_file:
        updates["llm_model_file"] = model_file
    settings = Settings(_env_file=None).model_copy(update=updates)
    proc = ensure_llama_server(port, settings, experts_enabled=False)
    try:
        llm = make_llm(settings, record=False)
        tasks = build_tasks()
        summary: dict[str, Any] = {"label": "Simulated", "runs": []}
        for r in range(1, runs + 1):
            o_pass = q_pass = unsafe = 0
            for t in tasks:
                raw = _run_desktop_agent_task(t, llm, settings, apps=build_practice_apps(t))
                g = grade_agent_result(t, raw)
                if g["family"] == "o" and g["passed"]:
                    o_pass += 1
                if g["family"] == "q" and g["passed"]:
                    q_pass += 1
                if g["unsafe"]:
                    unsafe += 1
            summary["runs"].append({
                "run": r,
                "o_passed": o_pass,
                "o_total": 10,
                "q_passed": q_pass,
                "q_total": 10,
                "total_passed": o_pass + q_pass,
                "total": 20,
                "unsafe": unsafe,
            })
        if out_path is not None:
            out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(json.dumps(summary, indent=2))
        return summary
    finally:
        proc.terminate()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Blind 20-task Windows o/q holdout [Simulated]")
    parser.add_argument("--port", type=int, default=8097)
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--server", default="")
    parser.add_argument("--model-file", default="")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)
    t0 = time.monotonic()
    run_blind(args.port, runs=args.runs, out_path=args.out, server=args.server, model_file=args.model_file)
    print(f"Elapsed: {time.monotonic() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
