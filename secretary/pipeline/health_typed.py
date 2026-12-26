"""Health numbers the owner types in (Health screen or chat).

They live in their own vault table, `health_typed`, so an import never erases a typed number and typing never
erases an imported one; the view `health_effective` shows the typed number where both exist. The undo history
is kept in the vault too (`health_undo`): no health value ever reaches the campus database, its audit or logs.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Any

UNDO_WINDOW = timedelta(days=7)
TYPED_DAYS_SHOWN = 100

# measure: (name, Cantonese name, unit, lowest, highest, sentence when out of range)
FIELDS: dict[str, tuple[str, str, str, int, int, str]] = {
    "sleep_min": ("sleep", "睡眠", "min", 1, 1440, "Sleep must be more than 0 and no more than 24 hours."),
    "steps": ("steps", "步數", "count", 0, 100000, "Steps must be a number from 0 to 100,000."),
    "exercise_min": ("exercise", "運動", "min", 0, 1440, "Exercise must be from 0 to 1,440 minutes."),
    "resting_hr": ("resting heart rate", "靜止心率", "bpm", 25, 200, "Resting heart rate must be from 25 to 200."),
    "heart_rate": ("heart rate", "心率", "bpm", 25, 250, "Heart rate must be from 25 to 250."),
}


class TypedHealthError(ValueError):
    """A plain sentence for the owner."""


def check(day: date, values: dict[str, float], *, today: date) -> dict[str, int]:
    if day > today:
        raise TypedHealthError("That date is in the future.")
    if day.year < 2000:
        raise TypedHealthError("Choose a date from the year 2000 or later.")
    if not values:
        raise TypedHealthError("Type at least one number.")
    out: dict[str, int] = {}
    for measure, value in values.items():
        if measure not in FIELDS:
            raise TypedHealthError("That is not something this app records.")
        _name, _zh, _unit, low, high, message = FIELDS[measure]
        if not low <= value <= high:  # also refuses NaN
            raise TypedHealthError(message)
        out[measure] = int(round(value))
    return out


def day_label(day: date, *, zh: bool = False) -> str:
    if zh:
        return f"{day.month}月{day.day}日 星期{'一二三四五六日'[day.weekday()]}"
    return f"{day:%a} {day.day} {day:%b}"


def describe(measure: str, value: float, *, zh: bool = False) -> str:
    name, name_zh, unit, *_ = FIELDS[measure]
    n = int(round(value))
    if unit == "min":
        h, m = divmod(n, 60)
        if zh:
            amount = " ".join(p for p in (f"{h} 小時" if h else "", f"{m} 分鐘" if m or not h else "") if p)
        else:
            amount = " ".join(p for p in (f"{h} h" if h else "", f"{m} min" if m or not h else "") if p)
    else:
        amount = f"{n:,}"
    return f"{name_zh} {amount}" if zh else f"{name} {amount}"


def _get(vault: Any, day: str, measure: str) -> float | None:
    row = vault.execute("SELECT value FROM health_typed WHERE day = ? AND measure = ?", (day, measure)).fetchone()
    return None if row is None else float(row["value"])


def _put(vault: Any, day: str, measure: str, value: float | None, ts: str) -> None:
    if value is None:
        vault.execute("DELETE FROM health_typed WHERE day = ? AND measure = ?", (day, measure))
        return
    vault.execute(
        "INSERT INTO health_typed(day, measure, value, unit, updated_at) VALUES (?,?,?,?,?) "
        "ON CONFLICT(day, measure) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (day, measure, float(value), FIELDS[measure][2], ts))


def _ts(now: datetime) -> str:
    return now.astimezone(timezone.utc).isoformat(timespec="seconds")


def apply(vault: Any, changes: list[tuple[str, str, float | None]], *, now: datetime) -> int:
    """Set (or, with None, remove) typed numbers as one undoable change. Returns how many really changed."""
    ts = _ts(now)
    done = []
    for day, measure, value in changes:
        before = _get(vault, day, measure)
        if before == value:
            continue
        _put(vault, day, measure, value, ts)
        done.append([day, measure, before, value])
    vault.execute("DELETE FROM health_undo WHERE ts < ?", (_ts(now - UNDO_WINDOW),))
    if done:
        vault.execute("INSERT INTO health_undo(ts, changes_json) VALUES (?, ?)", (ts, json.dumps(done)))
    vault.commit()
    return len(done)


def save_day(vault: Any, day: date, values: dict[str, float], *, now: datetime, today: date,
             replace: bool = False) -> None:
    """The form: `replace` (editing a day) also removes the typed fields that were left empty."""
    checked = check(day, values, today=today)
    changes: list[tuple[str, str, float | None]] = [(day.isoformat(), m, v) for m, v in checked.items()]
    if replace:
        changes += [(day.isoformat(), m, None) for m in FIELDS if m not in checked]
    apply(vault, changes, now=now)


def remove_day(vault: Any, day: date, *, now: datetime) -> int:
    return apply(vault, [(day.isoformat(), m, None) for m in FIELDS], now=now)


def latest_change(vault: Any, *, now: datetime, within: timedelta) -> tuple[int, datetime] | None:
    """Newest change from the last `within` that is not undone and still matches the data."""
    for r in vault.execute("SELECT id, ts, changes_json FROM health_undo WHERE undone_at IS NULL AND ts >= ? "
                           "ORDER BY id DESC", (_ts(now - within),)):
        if all(_get(vault, day, m) == after for day, m, _before, after in json.loads(r["changes_json"])):
            return int(r["id"]), datetime.fromisoformat(r["ts"])
    return None


def undo_change(vault: Any, change_id: int, *, now: datetime, zh: bool = False) -> str:
    row = vault.execute("SELECT changes_json FROM health_undo WHERE id = ? AND undone_at IS NULL",
                        (change_id,)).fetchone()
    if row is None:
        return "冇嘢可以還原。" if zh else "There is nothing to undo there."
    ts = _ts(now)
    parts = []
    for day, measure, before, after in json.loads(row["changes_json"]):
        _put(vault, day, measure, before, ts)
        label = day_label(date.fromisoformat(day), zh=zh)
        if before is None:
            parts.append(f"移除咗{describe(measure, after, zh=True)}（{label}）" if zh
                         else f"removed {describe(measure, after)} for {label}")
        else:
            parts.append(f"還原返{describe(measure, before, zh=True)}（{label}）" if zh
                         else f"put back {describe(measure, before)} for {label}")
    vault.execute("UPDATE health_undo SET undone_at = ? WHERE id = ?", (ts, change_id))
    vault.commit()
    return ("已還原：" + "，".join(parts) + "。") if zh else ("Undone: " + "; ".join(parts) + ".")


def typed_days(vault: Any) -> list[dict[str, Any]]:
    """The newest typed days, each with what the Apple file says for the same fields (not used)."""
    days: dict[str, dict[str, Any]] = {}
    for r in vault.execute("SELECT day, measure, value FROM health_typed ORDER BY day DESC"):
        day = str(r["day"])
        if day not in days and len(days) >= TYPED_DAYS_SHOWN:
            break
        entry = days.setdefault(day, {"day": day, "values": {}, "imported": {}})
        entry["values"][str(r["measure"])] = float(r["value"])
    for entry in days.values():
        for r in vault.execute("SELECT measure, value, detail_json FROM health_daily WHERE day = ?", (entry["day"],)):
            measure, value = str(r["measure"]), float(r["value"])
            if measure == "workouts":
                measure, value = "exercise_min", float(json.loads(r["detail_json"] or "{}").get("total_min", 0))
            if measure in entry["values"]:
                entry["imported"][measure] = value
    return list(days.values())


# ---- chat ------------------------------------------------------------------------------------------

def chat_save(vault: Any, entries: list[tuple[str, float | None, int]], *, now: datetime, today: date,
              zh: bool) -> str:
    changes: list[tuple[str, str, float | None]] = []
    said = []
    try:
        for measure, value, offset in entries:
            day = today - timedelta(days=offset)
            checked = check(day, {measure: float(value or 0)}, today=today)[measure]
            changes.append((day.isoformat(), measure, checked))
            label = day_label(day, zh=zh)
            said.append(f"{describe(measure, checked, zh=True)}（{label}）" if zh
                        else f"{describe(measure, checked)} for {label}")
    except TypedHealthError as exc:
        return f"未有儲存任何嘢。{exc}" if zh else f"{exc} Nothing was saved."
    apply(vault, changes, now=now)
    if zh:
        return "已儲存：" + "，".join(said) + "。講「還原」可以收回。"
    return "Saved: " + "; ".join(said) + ". Say 'undo' to take it back."


def find_typed(vault: Any, measure: str, day: date) -> float | None:
    return _get(vault, day.isoformat(), measure)


def chat_reply(vault: Any, words: Any, confirmed: tuple[date, str] | None, *, now: datetime, today: date,
               zh: bool) -> tuple[str, tuple[date, str] | None, list[str]]:
    """(reply, delete waiting for a yes, buttons) for what the owner typed in chat."""
    if confirmed:
        day, measure = confirmed
        value = _get(vault, day.isoformat(), measure)
        if value is None:
            return ("已經冇咗呢個紀錄。" if zh else "That number is already gone."), None, []
        apply(vault, [(day.isoformat(), measure, None)], now=now)
        what, label = describe(measure, value, zh=zh), day_label(day, zh=zh)
        return (f"已刪除：{what}（{label}）。講「還原」可以收回。" if zh
                else f"Deleted: {what} for {label}. Say 'undo' to take it back."), None, []
    if words.action == "save":
        return chat_save(vault, words.entries, now=now, today=today, zh=zh), None, []
    measure, _value, offset = words.entries[0]
    day = today - timedelta(days=offset)
    value = _get(vault, day.isoformat(), measure)
    name, name_zh, label = FIELDS[measure][0], FIELDS[measure][1], day_label(day, zh=zh)
    if value is None:
        return (f"{label}冇你輸入嘅{name_zh}，冇刪除任何嘢。" if zh
                else f"You have not typed {name} for {label}. Nothing was deleted."), None, []
    what = describe(measure, value, zh=zh)
    if zh:
        return f"要刪除你喺{label}輸入嘅{what}嗎？覆「好，刪除」確認。", (day, measure), ["好，刪除"]
    return f"Delete the {what} you typed for {label}? Reply 'yes' to delete it.", (day, measure), ["Yes, delete it"]
