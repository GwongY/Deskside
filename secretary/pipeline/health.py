"""Daily health summaries, baseline comparison, chat answers, and lighter-day suggestion.

Strict privacy and safety rules:
1. Never diagnoses and never advises treatment. No disease names, no "normal range", no risk scores.
   Compares only with the student's own usual (median of the 28 days before, >= 10 days required).
2. Illness or symptom questions receive a fixed answer from code: this app cannot judge that,
   see a doctor or the campus clinic, and in an emergency call the local emergency number.
3. Stored ONLY inside the encrypted vault (`data/finance.db`). If SQLCipher is missing or off,
   refuses to store anything and returns the install hint.
4. Every card and answer states how old the data is ("up to <export date>").
5. No health figure or health word is ever logged, audited, sent to Discord, or placed into a prompt
   for another task.
"""
from __future__ import annotations

import json
import re
import sqlite3
import statistics
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from secretary.collectors.health_drop import (
    UNENCRYPTED_FILE_NOTE,
    DailyHealthRow,
    ParsedHealthExport,
)
from secretary.pipeline import health_typed, health_words
from secretary.store import finance_db

USUAL_WINDOW_DAYS = 28
USUAL_MIN_DAYS = 10
CARD_DAYS = 14
LIGHTER_DAY_DEFICIT_MIN = 90.0
LIGHTER_DAY_DISMISS_SETTING = "health_lighter_day_dismissed"

MEASURES = ("sleep_min", "sleep_in_bed_min", "resting_hr", "heart_rate", "steps", "workouts")

EXPORT_STEPS = (
    "Open the Health app on your iPhone.",
    "Tap your profile picture at the top right.",
    "Scroll down and tap Export All Health Data, then Export.",
    "Save export.zip to this PC, then upload it here (or drop it into your Health folder in Settings).",
)

# Fixed replies for symptom / illness questions (EN and zh-HK). No disease names, no diagnosis.
SYMPTOM_REPLY_EN = (
    "This app cannot judge symptoms or illness, and it does not diagnose or advise treatment. "
    "Please see a doctor or your campus clinic. In an emergency, call your local emergency number."
)
SYMPTOM_REPLY_ZH = (
    "呢個應用程式唔可以判斷症狀或疾病，亦唔會作診斷或提供治療建議。"
    "請睇醫生或者去學校診所。如有緊急情況，請即致電當地緊急熱線。"
)
DISCORD_HEALTH_REPLY = "Open the desktop app to see this."

# Safety fallback for symptom/illness phrasing (LLM handles general phrasing when online).
_SYMPTOM_RE = re.compile(
    r"(?:"
    r"\b(?:fever|headache|migraine|cough|coughing|cold(?!\s+(?:e-?mail|call|outreach|start|storage|boot|wallet|message|brew|coffee|tea|drink|weather|water)\b)|flu|sore\s+throat|chest\s+pain|shortness\s+of\s+breath"
    r"|breathless|can'?t\s+breathe|trouble\s+breathing|difficulty\s+breathing"
    r"|dizzy|dizziness|nausea|nauseous|vomiting|vomit|threw\s+up|throwing\s+up|diarrhoea|diarrhea|stomach\s*ache"
    r"|rash|swelling|infection|pain|ache|hurts?|sick(?!\s+(?:leave|day|note|certificate|pay|policy))|illness|ill|unwell|symptom|symptoms|diagnos(?:e|is)"
    r"|treatment|medicine|medication|antibiotic|dose|dosage|should\s+i\s+(?:take|see\s+a\s+doctor|go\s+to\s+(?:er|hospital|clinic))"
    r"|have\s+(?:a\s+|sleep\s+)?(?:disease|condition|arrhythmia|apnea|apnoea|hypertension|asthma|covid|diabetes|depression|anxiety"
    r"|(?:heart|sleep|breathing|medical|health)\s+(?:problem|issue|disorder))"
    r"|\b(?:apnea|apnoea|dangerous|serious|abnormal)\b"
    r"|is\s+(?:this|that|it|\d+\s*bpm|my\s+(?:resting\s+)?heart\s+rate|my\s+pulse|my\s+sleep)\s+(?:dangerous|serious|normal|abnormal|healthy|ok|okay|bad|too\s+high|too\s+low)"
    r"|what(?:'s|\s+is)\s+wrong\s+with\s+me|am\s+i\s+(?:sick|ill|dying|having\s+a\s+heart\s+attack))\b"
    r"|發燒|頭痛|偏頭痛|咳|咳嗽|喉嚨痛|胸痛|心口痛|氣促|抖唔到氣|頭暈|作嘔|嘔吐|肚痛|肚瀉|紅疹|發炎|感染"
    r"|唔舒服|病咗|生病|症狀|診斷|治療|食咩藥|食藥|劑量|係咪病|嚴重|危險|有咩事|係咪有事|窒息症|心跳太快係咪有事|心臟病"
    r")",
    re.IGNORECASE,
)

# Minimal offline fallback for health-data questions (LLM router handles general phrasing when online).
_HEALTH_RE = re.compile(
    r"(?:"
    r"\b(?:my\s+)?(?:sleep|slept|sleeping|resting\s+heart\s+rate|resting\s+hr|heart\s+rate|pulse|bpm"
    r"|(?<!next[\s-])steps|step\s+count|walk(?:ing|ed)?(?!\s+(?:(?:me\s+through|us\s+through|through|the\s+dog|away|back|out|in|route|directions?)\b|to\s+(?:campus|school|class|the\s+)))"
    r"|workouts?|(?<!homework\s)(?<!chapter\s)(?<!lab\s)(?<!math\s)exercise(?:d|s)?(?!\s*\d)"
    r"|health(?:\s+data|\s+summary|\s+export)?|apple\s+watch|apple\s+health)\b"
    r"|瞓得|睡眠|瞓咗|訓得|訓咗|幾點瞓|幾點訓|心率|心跳|步數|行路|運動|健康數據|健康摘要"
    r")",
    re.IGNORECASE,
)

_ZH_RE = re.compile(r"[\u4e00-\u9fff]")

_WEEK_HINT_RE = re.compile(r"\b(?:this\s+week|last\s+7\s+days|past\s+week|7\s+days)\b|呢個星期|呢週|最近七日|今個星期|過去七日", re.I)
_SLEEP_HINT_RE = re.compile(r"\b(?:sleep|slept|sleeping|asleep|in\s+bed)\b|瞓覺|瞓得|睡眠|瞓咗|訓覺|訓得|訓咗|幾點瞓|幾點訓|瞓咗幾耐|訓咗幾耐", re.I)
_STEPS_HINT_RE = re.compile(r"\b(?:steps?|walk(?:ing|ed)?)\b|步數|行路|行咗", re.I)
_RHR_HINT_RE = re.compile(r"\b(?:resting\s+heart\s+rate|resting\s+hr)\b|靜止心率", re.I)
_HR_HINT_RE = re.compile(r"\b(?:heart\s+rate|pulse|bpm)\b|心率|心跳", re.I)
_WORKOUT_HINT_RE = re.compile(r"\b(?:workout(?:s)?|exercise(?:d|s)?)\b|運動|做運動", re.I)


def is_zh(text: str) -> bool:
    return bool(_ZH_RE.search(text or ""))


def is_symptom_question(text: str) -> bool:
    """True when the student asks about symptoms, illness, pain, diagnosis, or treatment."""
    raw = (text or "").strip()
    if not raw:
        return False
    return bool(_SYMPTOM_RE.search(raw))


def is_health_question(text: str) -> bool:
    """True when the student asks about their own health export data or symptoms."""
    raw = (text or "").strip()
    if not raw:
        return False
    # a typed number ("ran 30 minutes today") is health too: kept off Discord, the request log and chat memory
    return is_symptom_question(raw) or bool(_HEALTH_RE.search(raw)) or health_words.parse(raw) is not None


def symptom_reply(text: str = "", *, lang: str | None = None) -> str:
    use_zh = (lang == "zh-HK") if lang else is_zh(text)
    return SYMPTOM_REPLY_ZH if use_zh else SYMPTOM_REPLY_EN


def _now_iso(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse_day(day_str: str) -> date:
    return date.fromisoformat(day_str)


def _fmt_hours_mins(minutes: float, *, zh: bool = False) -> str:
    total = int(round(max(0.0, minutes)))
    h, m = divmod(total, 60)
    if zh:
        return f"{h} 小時 {m} 分鐘" if h else f"{m} 分鐘"
    return f"{h} h {m} min" if h else f"{m} min"


def _fmt_steps(steps: float, *, zh: bool = False) -> str:
    n = int(round(max(0.0, steps)))
    return f"大約 {n:,} 步" if zh else f"about {n:,} steps"


# ---------------------------------------------------------------------------------------------------
# Storage (encrypted vault ONLY)
# ---------------------------------------------------------------------------------------------------

def store_parsed_export(
    db_path: Path | str,
    parsed: ParsedHealthExport,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Persist daily summary rows into the encrypted vault (`data/finance.db`).

    Rules:
    - Refuses to store anything if SQLCipher is unavailable or disabled.
    - Same or newer `export_date` replaces `(day, measure)` without doubling.
    - Older `export_date` NEVER replaces newer rows.
    """
    ok, reason = finance_db.health_encryption_ok(db_path)
    if not ok:
        return {
            "ok": False,
            "encrypted_missing": True,
            "message": reason,
            "days_written": 0,
            "days_kept_newer": 0,
        }

    ts = _now_iso(now)
    export_date = parsed.export_date
    days_written = 0
    days_kept_newer = 0

    conn = finance_db.connect(db_path)
    try:
        # Check existing export_date per (day, measure) so older exports never overwrite newer days.
        existing: dict[tuple[str, str], str] = {}
        for r in conn.execute("SELECT day, measure, export_date FROM health_daily"):
            existing[(str(r["day"]), str(r["measure"]))] = str(r["export_date"])

        # Track days in this export where sleep_min replaces sleep_in_bed_min (and vice versa only if newer).
        for row in parsed.days:
            prev_exp = existing.get((row.day, row.measure))
            if prev_exp is not None and prev_exp > export_date:
                days_kept_newer += 1
                continue
            if row.measure == "sleep_in_bed_min":
                sleep_exp = existing.get((row.day, "sleep_min"))
                if sleep_exp is not None and sleep_exp >= export_date:
                    days_kept_newer += 1
                    continue
            detail_json = json.dumps(row.detail, sort_keys=True, separators=(",", ":"))
            conn.execute(
                """INSERT INTO health_daily(day, measure, value, unit, detail_json, export_date, updated_at)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(day, measure) DO UPDATE SET
                     value = excluded.value,
                     unit = excluded.unit,
                     detail_json = excluded.detail_json,
                     export_date = excluded.export_date,
                     updated_at = excluded.updated_at""",
                (row.day, row.measure, float(row.value), row.unit, detail_json, export_date, ts),
            )
            # If real asleep stages arrived for this day (same or newer export), drop any old in-bed-only row.
            if row.measure == "sleep_min":
                in_bed_exp = existing.get((row.day, "sleep_in_bed_min"))
                if in_bed_exp is not None and in_bed_exp <= export_date:
                    conn.execute(
                        "DELETE FROM health_daily WHERE day = ? AND measure = 'sleep_in_bed_min'",
                        (row.day,),
                    )
            days_written += 1

        # Update last_export_date monotonically (older exports never roll it back).
        cur_meta = conn.execute("SELECT value FROM health_meta WHERE key = 'last_export_date'").fetchone()
        prev_last = str(cur_meta["value"]) if cur_meta else ""
        new_last = max(prev_last, export_date) if prev_last else export_date
        conn.execute(
            "INSERT INTO health_meta(key, value) VALUES ('last_export_date', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (new_last,),
        )
        conn.execute(
            "INSERT INTO health_meta(key, value) VALUES ('last_import_at', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (ts,),
        )
        conn.commit()
    finally:
        conn.close()

    msg = (
        f"Imported {days_written} daily rows (used {parsed.records_used} records, "
        f"skipped {parsed.records_skipped}), up to {new_last}."
    )
    if days_kept_newer:
        msg += f" Kept {days_kept_newer} newer row(s)."
    if parsed.in_bed_only_days:
        msg += f" {parsed.in_bed_only_days} day(s) had only 'in bed' recorded and are shown separately."
    if parsed.truncated:
        msg += " The file ended early, so only complete records before the cut-off were kept."
    return {
        "ok": True,
        "encrypted_missing": False,
        "export_date": new_last,
        "records_used": parsed.records_used,
        "records_skipped": parsed.records_skipped,
        "days_written": days_written,
        "days_kept_newer": days_kept_newer,
        "in_bed_only_days": parsed.in_bed_only_days,
        "truncated": parsed.truncated,
        "message": msg,
        "file_note": UNENCRYPTED_FILE_NOTE,
    }


def delete_all_health_data(vault: Any) -> dict[str, int]:
    """Delete all health rows and metadata from the vault database."""
    n_daily = vault.execute("DELETE FROM health_daily").rowcount
    n_typed = vault.execute("DELETE FROM health_typed").rowcount
    vault.execute("DELETE FROM health_undo")
    n_meta = vault.execute("DELETE FROM health_meta").rowcount
    vault.commit()
    return {"health_daily": max(0, int(n_daily)), "health_typed": max(0, int(n_typed)),
            "health_meta": max(0, int(n_meta))}


def health_row_counts(vault: Any | None) -> dict[str, int]:
    if vault is None:
        return {"days": 0, "rows": 0}
    try:
        rows = int(vault.execute("SELECT (SELECT COUNT(*) FROM health_daily) + (SELECT COUNT(*) FROM health_typed)").fetchone()[0])
        days = int(vault.execute("SELECT COUNT(DISTINCT day) FROM health_effective").fetchone()[0])
        return {"days": days, "rows": rows}
    except sqlite3.Error:
        return {"days": 0, "rows": 0}


def get_last_export_date(vault: Any) -> str | None:
    row = vault.execute("SELECT value FROM health_meta WHERE key = 'last_export_date'").fetchone()
    if row and row["value"]:
        return str(row["value"])
    row2 = vault.execute("SELECT MAX(export_date) AS d FROM health_daily").fetchone()
    return str(row2["d"]) if row2 and row2["d"] else None


def as_of_date(vault: Any) -> str | None:
    """How new the data is: the last import or the last typed day, whichever is later."""
    typed = vault.execute("SELECT MAX(day) AS d FROM health_typed").fetchone()
    dates = [d for d in (get_last_export_date(vault), typed["d"] if typed else None) if d]
    return max(dates) if dates else None


# ---------------------------------------------------------------------------------------------------
# Usual (median of the 28 days before, >= 10 days with data)
# ---------------------------------------------------------------------------------------------------

def compute_usual(vault: Any, measure: str, ref_day: date) -> tuple[float | None, int]:
    """Median of the 28 days strictly before `ref_day`, only if >= 10 days have data."""
    start = (ref_day - timedelta(days=USUAL_WINDOW_DAYS)).isoformat()
    end = (ref_day - timedelta(days=1)).isoformat()
    vals = [
        float(r["value"])
        for r in vault.execute(
            "SELECT value FROM health_effective WHERE measure = ? AND day >= ? AND day <= ? ORDER BY day",
            (measure, start, end),
        )
    ]
    if len(vals) < USUAL_MIN_DAYS:
        return None, len(vals)
    return float(statistics.median(vals)), len(vals)


# ---------------------------------------------------------------------------------------------------
# Dashboard card (last 14 days against usual)
# ---------------------------------------------------------------------------------------------------

def build_health_card(vault: Any | None, *, encrypted_ok: bool, encrypt_reason: str = "",
                      today: date | None = None) -> dict[str, Any]:
    """Data for the Health card in the app. Safe, non-diagnostic, always carries export date."""
    base: dict[str, Any] = {
        "encrypted_ok": encrypted_ok,
        "encrypt_reason": encrypt_reason,
        "has_data": False,
        "export_date": None,
        "export_steps": list(EXPORT_STEPS),
        "file_note": UNENCRYPTED_FILE_NOTE,
        "measures": [],
        "days": [],
        "in_bed_only_days": 0,
        "disclaimer": (
            "Compares only with your own usual (median of the 28 days before, when at least 10 days have data). "
            "This app does not diagnose or advise treatment."
        ),
    }
    if not encrypted_ok or vault is None:
        return base

    export_date = as_of_date(vault)
    rows = list(vault.execute("SELECT day, measure, value, unit, detail_json, typed FROM health_effective ORDER BY day DESC"))
    if not rows:
        return base

    last_day_str = str(rows[0]["day"])
    last_day = _parse_day(last_day_str)
    ref_day = today or last_day
    # Anchor the 14-day window to the latest day present (or today if closer), so exports aren't blank when a few days old.
    window_end = last_day
    window_start = window_end - timedelta(days=CARD_DAYS - 1)
    ws_str, we_str = window_start.isoformat(), window_end.isoformat()

    by_day: dict[str, dict[str, dict[str, Any]]] = {}
    in_bed_only_count = 0
    for r in rows:
        d = str(r["day"])
        if d < ws_str or d > we_str:
            continue
        m = str(r["measure"])
        if m == "sleep_in_bed_min":
            in_bed_only_count += 1
        try:
            detail = json.loads(str(r["detail_json"] or "{}"))
        except ValueError:
            detail = {}
        by_day.setdefault(d, {})[m] = {
            "value": float(r["value"]),
            "unit": str(r["unit"]),
            "detail": detail,
            "typed": bool(r["typed"]),
        }

    def _measure_summary(key: str, label: str, unit: str, *, approximate: bool = False,
                         in_bed_only: bool = False) -> dict[str, Any] | None:
        recent_vals = [
            by_day[d][key]["value"]
            for d in sorted(by_day)
            if key in by_day[d]
        ]
        if not recent_vals:
            return None
        latest_day_for_m = max(d for d in by_day if key in by_day[d])
        latest_val = by_day[latest_day_for_m][key]["value"]
        usual_val, usual_n = compute_usual(vault, key, _parse_day(latest_day_for_m))
        return {
            "key": key,
            "label": label,
            "unit": unit,
            "approximate": approximate,
            "in_bed_only": in_bed_only,
            "latest_day": latest_day_for_m,
            "latest_typed": by_day[latest_day_for_m][key]["typed"],
            "latest": round(latest_val, 1),
            "avg_14d": round(sum(recent_vals) / len(recent_vals), 1),
            "days_with_data": len(recent_vals),
            "usual": round(usual_val, 1) if usual_val is not None else None,
            "usual_days": usual_n,
            "usual_status": (
                "ok" if usual_val is not None else f"not enough data ({usual_n} of {USUAL_MIN_DAYS} days needed)"
            ),
        }

    measures = [
        m for m in (
            _measure_summary("sleep_min", "Sleep (asleep)", "min"),
            _measure_summary("sleep_in_bed_min", "Sleep (in bed only)", "min", in_bed_only=True),
            _measure_summary("resting_hr", "Resting heart rate", "bpm"),
            _measure_summary("heart_rate", "Heart rate", "bpm"),
            _measure_summary("steps", "Steps (about)", "count", approximate=True),
            _measure_summary("workouts", "Workouts", "sessions"),
            # workout minutes from the Apple file already show as Workouts: this row is for typed exercise
            _measure_summary("exercise_min", "Exercise", "min")
            if any(v.get("exercise_min", {}).get("typed") for v in by_day.values()) else None,
        ) if m is not None
    ]

    days_list = []
    for d in sorted(by_day, reverse=True):
        entry: dict[str, Any] = {"day": d}
        for k, v in by_day[d].items():
            entry[k] = v["value"]
            if k == "workouts":
                entry["workout_detail"] = v["detail"]
        days_list.append(entry)

    return {
        **base,
        "has_data": True,
        "export_date": export_date or last_day_str,
        "as_of_text": f"up to {export_date or last_day_str}",
        "window_start": ws_str,
        "window_end": we_str,
        "ref_day": ref_day.isoformat(),
        "measures": measures,
        "days": days_list,
        "in_bed_only_days": in_bed_only_count,
        "typed_days": health_typed.typed_days(vault),
    }


# ---------------------------------------------------------------------------------------------------
# Chat answers (code computes every number and writes the sentence — NO LLM calculation)
# ---------------------------------------------------------------------------------------------------

def _recent_rows(vault: Any, measure: str, end_day: date, num_days: int = 7) -> list[tuple[str, float]]:
    start = (end_day - timedelta(days=num_days - 1)).isoformat()
    end = end_day.isoformat()
    return [
        (str(r["day"]), float(r["value"]))
        for r in vault.execute(
            "SELECT day, value FROM health_effective WHERE measure = ? AND day >= ? AND day <= ? ORDER BY day",
            (measure, start, end),
        )
    ]


def _cmp_phrase(recent: float, usual: float, *, unit: str, zh: bool) -> str:
    diff = recent - usual
    if unit == "min":
        if abs(diff) < 15:
            return "同你平時差唔多" if zh else "close to your usual"
        amt = _fmt_hours_mins(abs(diff), zh=zh)
        if diff < 0:
            return f"比你平時少 {amt}" if zh else f"{amt} less than your usual"
        return f"比你平時多 {amt}" if zh else f"{amt} more than your usual"
    if unit == "count":
        if abs(diff) < 300:
            return "同你平時差唔多" if zh else "close to your usual"
        amt = _fmt_steps(abs(diff), zh=zh)
        if diff < 0:
            return f"比你平時少 {amt}" if zh else f"{amt} less than your usual"
        return f"比你平時多 {amt}" if zh else f"{amt} more than your usual"
    if abs(diff) < 2:
        return "同你平時差唔多" if zh else "close to your usual"
    if diff < 0:
        return f"比你平時低 {abs(diff):.0f} {unit}" if zh else f"{abs(diff):.0f} {unit} lower than your usual"
    return f"比你平時高 {abs(diff):.0f} {unit}" if zh else f"{abs(diff):.0f} {unit} higher than your usual"


def answer_health_question(
    vault: Any | None,
    text: str,
    *,
    encrypted_ok: bool = True,
    encrypt_reason: str = "",
    lang: str | None = None,
) -> str:
    """Deterministic EN / Cantonese answer from stored health summaries. The model never calculates."""
    use_zh = (lang == "zh-HK") if lang else is_zh(text)
    if is_symptom_question(text):
        return symptom_reply(text, lang="zh-HK" if use_zh else "en")

    if not encrypted_ok:
        return encrypt_reason or finance_db.HEALTH_ENCRYPT_INSTALL_HINT
    if vault is None:
        return (
            "私人保險庫未開啟，未能讀取健康數據。"
            if use_zh
            else "The encrypted vault is closed, so health data cannot be read right now."
        )

    export_date = as_of_date(vault)
    latest_row = vault.execute("SELECT MAX(day) AS d FROM health_effective").fetchone()
    if not latest_row or not latest_row["d"]:
        if use_zh:
            return (
                "暫時未有匯入嘅健康數據。你可以喺 iPhone「健康」App 匯出全部健康資料（export.zip），"
                "再喺 Vault 入面上載或者放入 Health 資料夾。亦可以直接話我知，例如「尋晚瞓咗七個鐘」。"
            )
        return (
            "There is no imported health data yet. Export your data from the iPhone Health app "
            "(Export All Health Data) and upload export.zip in Vault, or drop it into your Health folder in Settings. "
            "You can also just tell me, for example 'I slept 7 hours last night'."
        )

    end_day = _parse_day(str(latest_row["d"]))
    as_of = f"截至 {export_date or end_day.isoformat()}" if use_zh else f"up to {export_date or end_day.isoformat()}"

    ask_sleep = bool(_SLEEP_HINT_RE.search(text))
    ask_steps = bool(_STEPS_HINT_RE.search(text))
    ask_rhr = bool(_RHR_HINT_RE.search(text))
    ask_hr = bool(_HR_HINT_RE.search(text)) and not ask_rhr
    ask_workout = bool(_WORKOUT_HINT_RE.search(text))
    ask_all = not any((ask_sleep, ask_steps, ask_rhr, ask_hr, ask_workout))

    parts: list[str] = []

    if ask_sleep or ask_all:
        srows = _recent_rows(vault, "sleep_min", end_day, 7)
        if srows:
            last_day, last_val = srows[-1]
            avg = sum(v for _, v in srows) / len(srows)
            usual, n = compute_usual(vault, "sleep_min", end_day)
            if use_zh:
                line = f"最新一晚（{last_day}）瞓咗 {_fmt_hours_mins(last_val, zh=True)}"
                if health_typed.find_typed(vault, "sleep_min", date.fromisoformat(last_day)) is not None:
                    line += "（你自己輸入）"
                if usual is not None:
                    line += f"（你平時約 {_fmt_hours_mins(usual, zh=True)}，{_cmp_phrase(last_val, usual, unit='min', zh=True)}）"
                line += f"；最近 {len(srows)} 晚平均 {_fmt_hours_mins(avg, zh=True)}"
                if usual is None:
                    line += f"（暫時未夠數據計平時中位數，需要之前 28 日入面至少 {USUAL_MIN_DAYS} 日，現有 {n} 日）"
                parts.append(line + "。")
            else:
                line = f"Latest night ({last_day}): {_fmt_hours_mins(last_val)}"
                if usual is not None:
                    line += f", {_cmp_phrase(last_val, usual, unit='min', zh=False)} ({_fmt_hours_mins(usual)})"
                if health_typed.find_typed(vault, "sleep_min", date.fromisoformat(last_day)) is not None:
                    line += " (you typed this)"
                line += f"; {len(srows)}-night average {_fmt_hours_mins(avg)}"
                if usual is None:
                    line += f" (not enough data yet for your usual: need at least {USUAL_MIN_DAYS} of the 28 days before, have {n})"
                parts.append(line + ".")
        else:
            ibrows = _recent_rows(vault, "sleep_in_bed_min", end_day, 7)
            if ibrows:
                avg = sum(v for _, v in ibrows) / len(ibrows)
                if use_zh:
                    parts.append(
                        f"最近 7 日只記錄咗「瞓喺床」（冇實際入睡階段），平均 {_fmt_hours_mins(avg, zh=True)}。"
                    )
                else:
                    parts.append(
                        f"Only 'in bed' was recorded in the last 7 days (no asleep stages): average {_fmt_hours_mins(avg)}."
                    )
            elif ask_sleep:
                parts.append(
                    "最近 7 日未有睡眠記錄。" if use_zh else "No sleep records were found in the last 7 days."
                )

    if ask_steps or ask_all:
        strows = _recent_rows(vault, "steps", end_day, 7)
        if strows:
            avg = sum(v for _, v in strows) / len(strows)
            usual, n = compute_usual(vault, "steps", end_day)
            if use_zh:
                line = f"最近 7 日平均每日 {_fmt_steps(avg, zh=True)}"
                if usual is not None:
                    line += f"（你平時約 {_fmt_steps(usual, zh=True)}，{_cmp_phrase(avg, usual, unit='count', zh=True)}）"
                else:
                    line += f"（暫時未夠數據計平時中位數，現有 {n}/{USUAL_MIN_DAYS} 日）"
                parts.append(line + "。")
            else:
                line = f"Steps ({len(strows)} day(s) in the last 7 days): average {_fmt_steps(avg)} a day"
                if usual is not None:
                    line += f", {_cmp_phrase(avg, usual, unit='count', zh=False)} ({_fmt_steps(usual)})"
                else:
                    line += f"; not enough data yet for your usual (have {n} of {USUAL_MIN_DAYS} days)"
                parts.append(line + ".")
        elif ask_steps:
            parts.append("最近 7 日未有步數記錄。" if use_zh else "No step records were found in the last 7 days.")

    if ask_rhr or ask_all:
        rrows = _recent_rows(vault, "resting_hr", end_day, 7)
        if rrows:
            avg = sum(v for _, v in rrows) / len(rrows)
            usual, n = compute_usual(vault, "resting_hr", end_day)
            if use_zh:
                line = f"最近 7 日平均靜止心率 {avg:.0f} bpm"
                if usual is not None:
                    line += f"（你平時 {usual:.0f} bpm，{_cmp_phrase(avg, usual, unit='bpm', zh=True)}）"
                else:
                    line += f"（暫時未夠數據計平時中位數，現有 {n}/{USUAL_MIN_DAYS} 日）"
                parts.append(line + "。")
            else:
                line = f"Resting heart rate ({len(rrows)} day(s) in the last 7 days): average {avg:.0f} bpm"
                if usual is not None:
                    line += f", {_cmp_phrase(avg, usual, unit='bpm', zh=False)} ({usual:.0f} bpm)"
                else:
                    line += f"; not enough data yet for your usual (have {n} of {USUAL_MIN_DAYS} days)"
                parts.append(line + ".")
        elif ask_rhr:
            parts.append("最近 7 日未有靜止心率記錄。" if use_zh else "No resting heart rate records in the last 7 days.")

    if ask_hr:
        hrows = _recent_rows(vault, "heart_rate", end_day, 7)
        if hrows:
            avg = sum(v for _, v in hrows) / len(hrows)
            usual, n = compute_usual(vault, "heart_rate", end_day)
            if use_zh:
                line = f"最近 7 日平均心率 {avg:.0f} bpm"
                if usual is not None:
                    line += f"（你平時 {usual:.0f} bpm，{_cmp_phrase(avg, usual, unit='bpm', zh=True)}）"
                else:
                    line += f"（暫時未夠數據計平時中位數，現有 {n}/{USUAL_MIN_DAYS} 日）"
                parts.append(line + "。")
            else:
                line = f"Heart rate ({len(hrows)} day(s) in the last 7 days): average {avg:.0f} bpm"
                if usual is not None:
                    line += f", {_cmp_phrase(avg, usual, unit='bpm', zh=False)} ({usual:.0f} bpm)"
                else:
                    line += f"; not enough data yet for your usual (have {n} of {USUAL_MIN_DAYS} days)"
                parts.append(line + ".")
        else:
            parts.append("最近 7 日未有心率記錄。" if use_zh else "No heart rate records in the last 7 days.")

    if ask_workout or ask_all:
        week = ((end_day - timedelta(days=6)).isoformat(), end_day.isoformat())
        wrows = list(
            vault.execute(
                "SELECT day, value, detail_json FROM health_effective WHERE measure = 'workouts' AND day >= ? AND day <= ? ORDER BY day",
                week,
            )
        )
        typed = vault.execute("SELECT 1 FROM health_typed WHERE measure = 'exercise_min' AND day >= ? AND day <= ?",
                              week).fetchone()
        if typed:
            minutes = _recent_rows(vault, "exercise_min", end_day, 7)
            total = _fmt_hours_mins(sum(v for _, v in minutes), zh=use_zh)
            parts.append(f"最近 7 日有 {len(minutes)} 日做過運動，共 {total}。" if use_zh else
                         f"Exercise in the last 7 days: {total} on {len(minutes)} day(s).")
        elif wrows:
            total_sessions = int(round(sum(float(r["value"]) for r in wrows)))
            total_min = 0.0
            for r in wrows:
                try:
                    total_min += float(json.loads(str(r["detail_json"] or "{}")).get("total_min", 0.0))
                except (ValueError, TypeError):
                    pass
            if use_zh:
                parts.append(f"最近 7 日有 {total_sessions} 次運動（共 {_fmt_hours_mins(total_min, zh=True)}）。")
            else:
                parts.append(f"Workouts in the last 7 days: {total_sessions} session(s), {_fmt_hours_mins(total_min)} total.")
        elif ask_workout:
            parts.append("最近 7 日未有運動記錄。" if use_zh else "No workouts were recorded in the last 7 days.")

    if not parts:
        parts.append("未搵到相關記錄。" if use_zh else "No matching records were found.")

    footer = f"（數據{as_of}，只同你平時比較，唔作診斷。）" if use_zh else f"({as_of}. Compared only with your own usual, not a diagnosis.)"
    return " ".join(parts) + " " + footer


# ---------------------------------------------------------------------------------------------------
# Part 4: Lighter day suggestion on Home (off by default, no proactive message)
# ---------------------------------------------------------------------------------------------------

def lighter_day_suggestion(
    campus_conn: sqlite3.Connection,
    vault: Any | None,
    settings: Any,
    *,
    now: datetime,
) -> dict[str, Any] | None:
    """Return a Home suggestion card if enabled, last night is in data, and >= 90 min under usual.

    Never moves anything on its own. Returns None when off, locked, missing data, or dismissed today.
    """
    if not bool(getattr(settings, "health_lighter_day", False)):
        return None
    if vault is None:
        return None
    today = now.astimezone(settings.tz).date()
    today_str = today.isoformat()

    dismissed = campus_conn.execute(
        "SELECT value FROM setting WHERE key = ?",
        (LIGHTER_DAY_DISMISS_SETTING,),
    ).fetchone()
    if dismissed and str(dismissed["value"]) == today_str:
        return None

    # Latest actual asleep night must be last night (wake-up date == today).
    latest = vault.execute(
        "SELECT day, value FROM health_effective WHERE measure = 'sleep_min' ORDER BY day DESC LIMIT 1"
    ).fetchone()
    if latest is None or str(latest["day"]) != today_str:
        return None

    last_min = float(latest["value"])
    usual_min, _n = compute_usual(vault, "sleep_min", today)
    if usual_min is None or (usual_min - last_min) < LIGHTER_DAY_DEFICIT_MIN:
        return None

    # Only suggest when there are open study blocks today.
    from secretary.pipeline import study_flow

    open_blocks = [
        b for b in study_flow.today_blocks(campus_conn, settings, now=now)
        if b["status"] in ("planned", "stale")
    ]
    if not open_blocks:
        return None

    export_date = as_of_date(vault) or today_str
    deficit = int(round(usual_min - last_min))
    return {
        "show": True,
        "day": today_str,
        "export_date": export_date,
        "as_of_text": f"up to {export_date}",
        "last_night_min": int(round(last_min)),
        "usual_min": int(round(usual_min)),
        "deficit_min": deficit,
        "block_count": len(open_blocks),
        "title": "Want a lighter study day today?",
        "message": (
            f"Last night was {_fmt_hours_mins(last_min)}, about {_fmt_hours_mins(deficit)} under your usual "
            f"({_fmt_hours_mins(usual_min)}), up to {export_date}. "
            f"You have {len(open_blocks)} study block(s) planned today."
        ),
    }


def accept_lighter_day(
    campus_conn: sqlite3.Connection,
    settings: Any,
    *,
    now: datetime,
) -> dict[str, Any]:
    """Move today's open study blocks forward by one day (only after the student explicitly accepts)."""
    from secretary.pipeline import study_flow

    today_blocks = [
        b for b in study_flow.today_blocks(campus_conn, settings, now=now)
        if b["status"] in ("planned", "stale")
    ]
    if not today_blocks:
        return {"ok": True, "moved": 0, "message": "There are no open study blocks left today."}

    moved = 0
    ts = _now_iso(now)
    for b in today_blocks:
        start_dt = b["start"]
        end_dt = b["end"]
        new_start = (start_dt + timedelta(days=1)).astimezone(timezone.utc).isoformat(timespec="seconds")
        new_end = (end_dt + timedelta(days=1)).astimezone(timezone.utc).isoformat(timespec="seconds")
        cur = campus_conn.execute(
            "UPDATE study_block SET start_at = ?, end_at = ?, status = 'planned', "
            "ics_sequence = ics_sequence + 1, updated_at = ? "
            "WHERE id = ? AND status IN ('planned', 'stale')",
            (new_start, new_end, ts, int(b["id"])),
        )
        moved += cur.rowcount

    today_str = now.astimezone(settings.tz).date().isoformat()
    campus_conn.execute(
        "INSERT INTO setting(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (LIGHTER_DAY_DISMISS_SETTING, today_str),
    )
    campus_conn.commit()
    return {
        "ok": True,
        "moved": moved,
        "message": f"Moved {moved} study block(s) to tomorrow.",
    }


def dismiss_lighter_day(campus_conn: sqlite3.Connection, settings: Any, *, now: datetime) -> dict[str, Any]:
    today_str = now.astimezone(settings.tz).date().isoformat()
    campus_conn.execute(
        "INSERT INTO setting(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (LIGHTER_DAY_DISMISS_SETTING, today_str),
    )
    campus_conn.commit()
    return {"ok": True, "message": "Dismissed for today."}
