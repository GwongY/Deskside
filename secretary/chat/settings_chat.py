"""Settings in everyday words: "stop bugging me at night", "早啲發摘要俾我".

The model reads only the owner's own message (never mail, pages or the earlier chat) and names one setting from the
fixed list in settings_edit.py with a new value. Code checks the value. An everyday setting changes at once and can be
undone; one that touches safety, privacy, sharing or sending is a signed card, as before.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from secretary import settings_edit
from secretary.chat.agui_stream import IntentExecutionResult
from secretary.llm.client import every_field

# files, addresses and model details are set on the Settings page: nobody says them in a sentence
_BY_WORDS = {"bool", "int", "float", "clock", "days", "choice", "key", "theme"}
_TECHNICAL = {"llm_timeout_s", "llm_context_tokens", "llm_reasoning_effort", "llm_planner_thinking", "computer_use_mode",
              "discord_minimal", "use_owner_cursor"}
_FORM = {"bool": "on or off", "int": "a number", "float": "a number", "clock": "HH:MM, 24 hours",
         "days": "days like mon-fri, mon,thu, daily, weekends or none",
         "theme": "system, dark, white, or a colour written as #rrggbb",
         "key": "a key name like f9, right alt, mouse 4 or ctrl + alt + m"}


# what the owner reads instead of the setting's name: (English, Cantonese)
WORDS: dict[str, tuple[str, str]] = {
    "digest_time": ("the daily summary time", "每日摘要時間"),
    "digest_days": ("the days you get the daily summary", "收每日摘要嘅日子"),
    "window_days": ("how far ahead I look for due dates", "提早幾多日睇死線"),
    "opps_days": ("the days you get opportunities", "收機會消息嘅日子"),
    "collect_interval_min": ("how often I check for new mail", "幾耐查一次新電郵"),
    "ai_evening_read": ("the evening time I wake up to read waiting mail", "夜晚醒起讀新電郵嘅時間"),
    "ai_read_on_collect": ("waking the AI to read new mail right after checking", "查到新電郵就即刻叫醒 AI 讀"),
    "gmail_max_messages": ("how many emails I read each time", "每次讀幾多封電郵"),
    "discord_detail": ("how much I say on Discord", "Discord 訊息有幾詳細"),
    "notes_in_discord": ("answers from your notes on Discord", "喺 Discord 用你啲筆記答你"),
    "apps_from_phone": ("using the apps on my PC from my phone, through Discord", "用手機經 Discord 控制電腦嘅程式"),
    "ai_chat_apps": ("the AI chat apps where I send your words without asking", "唔使問就幫你傳送文字嘅 AI 聊天程式"),
    "weekly_grades": ("grades in the weekly Discord message", "每星期 Discord 訊息入面嘅成績"),
    "egress_enforce": ("blocking unexpected connections", "封鎖唔明連線"),
    "scam_show_careful": ("medium 'be careful' scam notices (high-risk scam warnings stay on)", "「請小心留意」類電郵提醒（高風險詐騙警告仍然保持開啟）"),
    "offline_mode": ("offline mode", "離線模式"),
    "email_send_max_per_day": ("the most emails you can send from here in a day", "每日最多寄幾多封電郵"),
    "study_window_start": ("the earliest study time", "最早溫書時間"),
    "study_window_end": ("the latest study time", "最夜溫書時間"),
    "study_days": ("your study days", "溫書日子"),
    "study_max_hours": ("the most hours of study in one day", "每日最多溫書時間"),
    "study_block_minutes": ("the length of one study block", "每節溫書時間"),
    "study_gap_minutes": ("the break between study blocks", "每節之間休息時間"),
    "study_prefer": ("your favourite study time", "鍾意溫書嘅時段"),
    "study_finish_buffer": ("how long before a deadline to finish", "死線前幾耐要做完"),
    "study_skip_holidays": ("no study on public holidays", "公眾假期唔溫書"),
    "proactive_enabled": ("messages I send by myself", "我自己主動發嘅訊息"),
    "proactive_start": ("the message when it is time to start something", "提你開始做嘢嘅訊息"),
    "proactive_gap": ("the message about free time today", "講你今日有空檔嘅訊息"),
    "proactive_missed": ("the message about missed study", "漏咗溫書嘅訊息"),
    "proactive_updates": ("the message about new grades or documents", "新成績或者文件嘅訊息"),
    "proactive_clash": ("the warning when two events clash", "撞期提示"),
    "proactive_event": ("the reminder before an event", "活動之前嘅提醒"),
    "proactive_life": ("bill, renewal and appointment reminders", "交費、續期同預約提醒"),
    "proactive_mail": ("notifications for important new emails", "重要新電郵通知"),
    "proactive_urgent": ("notifications for urgent deadlines within 48 hours", "48 小時內緊急死線通知"),
    "win_notify_enabled": ("Windows notifications", "Windows 通知"),
    "win_notify_show_titles": ("showing full titles in Windows notifications", "喺 Windows 通知顯示完整標題"),
    "proactive_daily_limit": ("the most messages I send by myself in a day", "我每日最多主動發幾多個訊息"),
    "proactive_quiet_start": ("no messages after this time at night", "夜晚幾點開始唔嘈你"),
    "proactive_quiet_end": ("no messages before this time in the morning", "朝早幾點先再搵你"),
    "voice_enabled": ("talking to me by holding a key on the keyboard", "撳住鍵盤一個掣同我講嘢"),
    "voice_button": ("the key you hold to talk to me", "講嘢嗰陣要撳住嘅掣"),
    "page_width": ("how wide the middle of the screen is", "畫面中間有幾闊"),
    "theme": ("the look or background colour of this app", "個 app 嘅外觀或者背景顏色"),
    "water": ("the moving water in the background", "背景嘅流水動畫"),
    "voice_replies": ("the short sentence I say out loud when a job is done", "做完嘢我講出聲嗰句"),
}
_QUIET = ("proactive_quiet_start", "proactive_quiet_end")


class SettingAsk(BaseModel):
    model_config = ConfigDict(json_schema_extra=every_field)

    setting_number: int | None = None
    new_value: str | None = None


def changeable() -> list[settings_edit.Spec]:
    return [s for s in settings_edit.SPECS if s.kind in _BY_WORDS and s.key not in _TECHNICAL]


def is_everyday(planned: settings_edit.PlannedChange) -> bool:
    """Changes at once, with undo. Everything else keeps its approval card."""
    spec = settings_edit._BY_KEY[planned.key]
    return not (planned.safety or planned.loosens or spec.safety) and spec.kind in _BY_WORDS


_SYSTEM = (
    "The owner wants to change one setting of their own app. Choose it from the numbered list and give the new value as JSON.\n"
    "setting_number: the number from the list, or null when no setting in the list does what they ask.\n"
    "new_value: written the way the list says. For 'earlier', 'later', 'more' or 'fewer' without a number, change the current "
    "value a little (30 minutes, or 1). When they are annoyed by messages that come by themselves and do not say when, turn "
    "messages I send by myself off; when they say night or sleep, change when quiet hours begin or end.\n"
    "The owner may also ask in English or Cantonese to change check frequency, immediate AI reading, or turn specific notifications on or off.\n"
)


def understand(conn: sqlite3.Connection, llm: Any, settings: Any, text: str) -> tuple[str, str] | None:
    specs = changeable()
    lines = []
    for n, s in enumerate(specs, 1):
        now = s.show(settings_edit.current_value(conn, settings, s))
        form = "one of " + ", ".join(s.choices) if s.kind == "choice" else _FORM[s.kind]
        lines.append(f"{n}. {WORDS.get(s.key, (s.label,))[0]} ({form}; now {now})")
    ask = llm.complete_json(system=_SYSTEM, user="Settings:\n" + "\n".join(lines) + f"\n\nThe owner's message: {text[:400]}",
                            schema=SettingAsk, step="setting", private=True, max_tokens=80)
    if not ask.setting_number or not 0 < ask.setting_number <= len(specs) or not (ask.new_value or "").strip():
        return None
    key, value = specs[ask.setting_number - 1].key, str(ask.new_value)
    m = re.match(r"(\d{1,2}):\d\d", value)
    if key in _QUIET and m:  # quiet hours begin at night and end in the morning, whichever of the two was picked
        key = _QUIET[1] if 4 <= int(m.group(1)) <= 12 else _QUIET[0]
    return key, value


def _reply(text: str, offer: dict[str, Any] | None = None) -> IntentExecutionResult:
    return IntentExecutionResult(summary_text=text, card_tool_name="render_status_pill",
                                 card_payload={"action": "setting", "message": text}, offer=offer)


def _value(spec: settings_edit.Spec, value: Any, zh: bool) -> str:
    shown = spec.show(value)
    return {"on": "開", "off": "關"}.get(shown, shown) if zh else shown


def _already(conn: sqlite3.Connection, settings: Any, spec: settings_edit.Spec, zh: bool) -> str:
    if spec.key in _QUIET:
        a, b = (settings_edit.current_value(conn, settings, settings_edit._BY_KEY[k]) for k in _QUIET)
        return (f"而家夜晚 {a} 至朝早 {b} 我已經唔會主動搵你。想再早啲，就講個時間。" if zh else
                f"I already send nothing by myself from {a} to {b}. Tell me a time if you want it earlier.")
    en, cn = WORDS.get(spec.key, (spec.label, spec.label))
    now = _value(spec, settings_edit.current_value(conn, settings, spec), zh)
    return f"{cn}本身已經係 {now}。" if zh else f"No change needed: {en} is already {now}."


def change(conn: sqlite3.Connection, settings: Any, name: str, value: str, *, zh: bool, now: datetime) -> IntentExecutionResult:
    found = settings_edit.find_spec(name)
    try:
        if found is not None and found.parse(value) == settings_edit.current_value(conn, settings, found):
            return _reply(_already(conn, settings, found, zh))
        planned = settings_edit.plan_change(conn, settings, name, value)
        if not is_everyday(planned):
            return _reply("呢個設定同安全或者私隱有關，睇啱先撳 Approve。" if zh
                          else "This one is about safety or privacy, so check it and press Approve.",
                          {"action_type": "change_setting", "target": f"setting:{planned.key}",
                           "arguments": planned.arguments(), "diff_summary": settings_edit.describe_change(planned),
                           "question": "改呢個設定？" if zh else "Change this setting?", "approve_label": "Approve", "cancel_label": "Cancel"})
        settings_edit.apply_change(conn, settings, planned.arguments(), now=now)
    except settings_edit.SettingEditError as exc:
        return _reply(str(exc))
    spec = settings_edit._BY_KEY[planned.key]
    if spec.key in _QUIET:
        a, b = (settings_edit.current_value(conn, settings, settings_edit._BY_KEY[k]) for k in _QUIET)
        return _reply(f"改好咗：夜晚 {a} 至朝早 {b} 我唔會主動搵你。想改返就講「undo that」。" if zh else
                      f"Done: I send nothing by myself from {a} to {b}. Say \"undo that\" to change it back.")
    old, new = _value(spec, planned.old, zh), _value(spec, planned.new, zh)
    en, cn = WORDS.get(spec.key, (spec.label, spec.label))
    if zh:
        later = "下次開 app 先會生效。" if spec.restart else ""
        return _reply(f"改好咗：{cn}由 {old} 改做 {new}。{later}想改返就講「undo that」。")
    later = " It starts the next time you open the app." if spec.restart else ""
    return _reply(f"Done: {en} is now {new} (it was {old}).{later} Say \"undo that\" to change it back.")


def answer(conn: sqlite3.Connection, llm: Any, settings: Any, text: str, *, now: datetime, model_ready: bool) -> IntentExecutionResult:
    zh = bool(re.search(r"[一-鿿]", text))
    found = None
    if model_ready:
        try:
            found = understand(conn, llm, settings, text)
        except Exception:  # noqa: BLE001 - a model that fails changes nothing
            pass
    if found is None:
        return _reply("我唔肯定你想改邊個設定。可以講「show my settings」睇晒佢哋，或者講例如「digest time 改做 07:30」。" if zh else
                      "I am not sure which setting you mean. Say \"show my settings\" to see them, or for example "
                      "\"set digest time to 07:30\".")
    return change(conn, settings, *found, zh=zh, now=now)
