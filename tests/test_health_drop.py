"""Offline tests for Apple Health export import, daily summaries, chat/Discord isolation,
lighter-day suggestions, and My data controls."""
from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import sys
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from secretary import mydata
from secretary.bot.natural import NaturalChat
from secretary.chat.service import UnifiedChatService
from secretary.collectors import health_drop
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.pipeline import health as health_pipe
from secretary.store import finance_db, repo
from secretary.store.db import connect

HDR = {"X-Secretary-Request": "1"}
TZ_HK = timezone(timedelta(hours=8))
NOW = datetime(2026, 5, 15, 9, 0, tzinfo=TZ_HK)

APPLE_DTD = """<!DOCTYPE HealthData [
<!ELEMENT HealthData (ExportDate,Record*,Workout*)>
<!ATTLIST HealthData locale CDATA #REQUIRED>
<!ELEMENT ExportDate EMPTY>
<!ATTLIST ExportDate value CDATA #REQUIRED>
<!ELEMENT Record EMPTY>
<!ATTLIST Record type CDATA #REQUIRED value CDATA #IMPLIED startDate CDATA #IMPLIED endDate CDATA #IMPLIED sourceName CDATA #IMPLIED unit CDATA #IMPLIED>
<!ELEMENT Workout EMPTY>
<!ATTLIST Workout workoutActivityType CDATA #REQUIRED duration CDATA #IMPLIED durationUnit CDATA #IMPLIED startDate CDATA #IMPLIED>
]>"""


def _wrap_xml(body: str, *, export_date: str = "2026-05-15 08:30:00 +0800", dtd: str = APPLE_DTD) -> bytes:
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n'
        f"{dtd}\n"
        f'<HealthData locale="en_HK">\n'
        f'<ExportDate value="{export_date}"/>\n'
        f"{body}\n"
        f"</HealthData>\n"
    ).encode("utf-8")


def _zip_bytes(entries: dict[str, bytes], *, compress: int = zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compress) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _settings(tmp_path: Path, **kw: Any) -> Settings:
    base = dict(
        db_path=tmp_path / "secretary.db",
        finance_db_path=tmp_path / "finance.db",
        data_label="simulated",
        notes_dir=None,
        gmail_address="",
        gmail_app_password="",
        discord_bot_token="",
        discord_owner_id=0,
    )
    base.update(kw)
    return Settings(_env_file=None, **base)


def _rows_map(parsed: health_drop.ParsedHealthExport) -> dict[tuple[str, str], health_drop.DailyHealthRow]:
    return {(r.day, r.measure): r for r in parsed.days}


class _FailIfCalledLLM:
    """Fake model that fails loudly if any health question or health data ever hits it."""

    def __init__(self) -> None:
        self.calls: list[Any] = []

    def complete_json(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        raise AssertionError(f"LLM should not have been called for health input: {kwargs.get('step')}")

    def offline(self) -> bool:
        return False


# ---------------------------------------------------------------------------------------------------
# 1. Small made-up exports
# ---------------------------------------------------------------------------------------------------

def test_overlapping_step_sources_take_hourly_max_not_sum():
    body = "\n".join([
        # Hour 09: Watch has 300 + 200 = 500, iPhone has 400 -> max is 500
        '<Record type="HKQuantityTypeIdentifierStepCount" sourceName="Watch" value="300" startDate="2026-05-10 09:05:00 +0800" endDate="2026-05-10 09:15:00 +0800"/>',
        '<Record type="HKQuantityTypeIdentifierStepCount" sourceName="Watch" value="200" startDate="2026-05-10 09:20:00 +0800" endDate="2026-05-10 09:30:00 +0800"/>',
        '<Record type="HKQuantityTypeIdentifierStepCount" sourceName="iPhone" value="400" startDate="2026-05-10 09:10:00 +0800" endDate="2026-05-10 09:40:00 +0800"/>',
        # Hour 10: Watch has 100, iPhone has 600 -> max is 600
        '<Record type="HKQuantityTypeIdentifierStepCount" sourceName="Watch" value="100" startDate="2026-05-10 10:05:00 +0800" endDate="2026-05-10 10:15:00 +0800"/>',
        '<Record type="HKQuantityTypeIdentifierStepCount" sourceName="iPhone" value="600" startDate="2026-05-10 10:10:00 +0800" endDate="2026-05-10 10:50:00 +0800"/>',
    ])
    parsed = health_drop.parse_health_bytes(_wrap_xml(body), filename="export.xml")
    rm = _rows_map(parsed)
    assert rm[("2026-05-10", "steps")].value == 1100.0
    assert rm[("2026-05-10", "steps")].detail["approximate"] is True
    assert parsed.records_used == 5
    assert parsed.records_skipped == 0


def test_sleep_across_midnight_merges_and_uses_wakeup_day():
    body = "\n".join([
        # Crosses midnight: 23:00 May 9 -> 02:00 May 10 (180 min) + overlapping 00:00 -> 01:00 (ignored)
        '<Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Watch" value="HKCategoryValueSleepAnalysisAsleepCore" startDate="2026-05-09 23:00:00 +0800" endDate="2026-05-10 02:00:00 +0800"/>',
        '<Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Phone" value="HKCategoryValueSleepAnalysisAsleepUnspecified" startDate="2026-05-10 00:00:00 +0800" endDate="2026-05-10 01:00:00 +0800"/>',
        # Brief 30 min awake gap (ignored), then REM 02:30 -> 06:30 (240 min) -> same night!
        '<Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Watch" value="HKCategoryValueSleepAnalysisAwake" startDate="2026-05-10 02:00:00 +0800" endDate="2026-05-10 02:30:00 +0800"/>',
        '<Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Watch" value="HKCategoryValueSleepAnalysisAsleepREM" startDate="2026-05-10 02:30:00 +0800" endDate="2026-05-10 06:30:00 +0800"/>',
        # In bed covering the whole night (must NOT be added to asleep minutes)
        '<Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Phone" value="HKCategoryValueSleepAnalysisInBed" startDate="2026-05-09 22:30:00 +0800" endDate="2026-05-10 07:00:00 +0800"/>',
    ])
    parsed = health_drop.parse_health_bytes(_wrap_xml(body), filename="export.xml")
    rm = _rows_map(parsed)
    assert ("2026-05-09", "sleep_min") not in rm
    assert rm[("2026-05-10", "sleep_min")].value == 420.0
    assert ("2026-05-10", "sleep_in_bed_min") not in rm


def test_only_in_bed_stored_separately():
    body = (
        '<Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Phone" '
        'value="HKCategoryValueSleepAnalysisInBed" '
        'startDate="2026-05-11 23:00:00 +0800" endDate="2026-05-12 06:30:00 +0800"/>'
    )
    parsed = health_drop.parse_health_bytes(_wrap_xml(body), filename="export.xml")
    rm = _rows_map(parsed)
    assert ("2026-05-12", "sleep_min") not in rm
    assert rm[("2026-05-12", "sleep_in_bed_min")].value == 450.0
    assert rm[("2026-05-12", "sleep_in_bed_min")].detail["in_bed_only"] is True
    assert parsed.in_bed_only_days == 1


def test_timezone_offset_in_record_is_used():
    body = "\n".join([
        # Record in -0700: 2026-05-01 23:30 -0700 is 2026-05-02 14:30 in HK, but MUST be kept on 2026-05-01!
        '<Record type="HKQuantityTypeIdentifierStepCount" sourceName="iPhone" value="500" startDate="2026-05-01 23:30:00 -0700" endDate="2026-05-01 23:45:00 -0700"/>',
        # Record in +0800: kept on 2026-05-03
        '<Record type="HKQuantityTypeIdentifierRestingHeartRate" sourceName="Watch" value="62" startDate="2026-05-03 07:00:00 +0800" endDate="2026-05-03 07:05:00 +0800"/>',
        # Workout in -0700 with duration in hours
        '<Workout workoutActivityType="HKWorkoutActivityTypeRunning" duration="0.5" durationUnit="hr" startDate="2026-05-01 18:00:00 -0700"/>',
    ])
    parsed = health_drop.parse_health_bytes(_wrap_xml(body), filename="export.xml")
    rm = _rows_map(parsed)
    assert rm[("2026-05-01", "steps")].value == 500.0
    assert rm[("2026-05-03", "resting_hr")].value == 62.0
    assert rm[("2026-05-01", "workouts")].value == 1.0
    assert rm[("2026-05-01", "workouts")].detail["total_min"] == 30.0
    assert "Running" in rm[("2026-05-01", "workouts")].detail["types"]


def test_unknown_types_clinical_routes_and_extra_attrs_are_ignored():
    body = "\n".join([
        '<Record type="HKQuantityTypeIdentifierStepCount" sourceName="Watch" unknownAttr="xyz" value="100" startDate="2026-05-10 09:00:00 +0800" endDate="2026-05-10 09:10:00 +0800"/>',
        '<Record type="HKQuantityTypeIdentifierBloodGlucose" value="5.5" startDate="2026-05-10 09:00:00 +0800"/>',
        '<Record type="HKQuantityTypeIdentifierFutureUnknownType" value="99" startDate="2026-05-10 09:00:00 +0800"/>',
        '<ClinicalRecord type="HKClinicalTypeIdentifierLabResultRecord" sourceName="Clinic"/>',
        '<WorkoutRoute sourceName="Watch"/>',
        '<ActivitySummary dateComponents="2026-05-10"/>',
    ])
    parsed = health_drop.parse_health_bytes(_wrap_xml(body), filename="export.xml")
    assert parsed.records_used == 1
    assert parsed.records_skipped == 5
    assert _rows_map(parsed)[("2026-05-10", "steps")].value == 100.0


def test_cutoff_xml_keeps_complete_records_and_marks_truncated():
    raw = (
        b'<?xml version="1.0" encoding="UTF-8"?>\n'
        b'<HealthData locale="en_HK">\n'
        b'<ExportDate value="2026-05-10 09:00:00 +0800"/>\n'
        b'<Record type="HKQuantityTypeIdentifierStepCount" sourceName="Watch" value="250" startDate="2026-05-10 08:00:00 +0800" endDate="2026-05-10 08:10:00 +0800"/>\n'
        b'<Record type="HKQuantityTypeIdentifierStepCount" sourceName="Watch" value="999" startDate="2026-05-10 09:00:00'
    )
    parsed = health_drop.parse_health_bytes(raw, filename="export.xml")
    assert parsed.truncated is True
    assert parsed.records_used == 1
    assert _rows_map(parsed)[("2026-05-10", "steps")].value == 250.0


def test_other_language_xml_filename_found_by_healthdata_root():
    main_xml = _wrap_xml(
        '<Record type="HKQuantityTypeIdentifierStepCount" sourceName="Watch" value="777" '
        'startDate="2026-05-12 08:00:00 +0800" endDate="2026-05-12 08:10:00 +0800"/>'
    )
    zbytes = _zip_bytes({
        "蘋果健康匯出/其他.xml": b'<?xml version="1.0"?><ClinicalDocument/>',
        "蘋果健康匯出/導出.xml": main_xml,
        "蘋果健康匯出/electrocardiograms/ecg_1.xml": b'<?xml version="1.0"?><HealthData/>',
    })
    parsed = health_drop.parse_health_bytes(zbytes, filename="健康.zip")
    assert parsed.records_used == 1
    assert _rows_map(parsed)[("2026-05-12", "steps")].value == 777.0


def test_zip_bomb_is_refused():
    # 5 MB of repeated 'A' compresses far below 1:200 ratio.
    payload = b"<HealthData>" + (b"A" * (5 * 1024 * 1024)) + b"</HealthData>"
    zbytes = _zip_bytes({"export.xml": payload})
    assert len(zbytes) < 30_000
    with pytest.raises(health_drop.ZipBombError):
        health_drop.parse_health_bytes(zbytes, filename="export.zip")


def test_external_entity_and_billion_laughs_are_refused():
    xxe_dtd = '<!DOCTYPE HealthData [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
    with pytest.raises(health_drop.UnsafeXmlError):
        health_drop.parse_health_bytes(_wrap_xml('<Record value="&xxe;"/>', dtd=xxe_dtd), filename="export.xml")

    ext_dtd = '<!DOCTYPE HealthData SYSTEM "http://evil.invalid/health.dtd">'
    with pytest.raises(health_drop.UnsafeXmlError):
        health_drop.parse_health_bytes(_wrap_xml("", dtd=ext_dtd), filename="export.xml")

    lol_dtd = (
        '<!DOCTYPE HealthData ['
        '<!ENTITY lol "lol">'
        '<!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">'
        ']>'
    )
    with pytest.raises(health_drop.UnsafeXmlError):
        health_drop.parse_health_bytes(_wrap_xml('<Record value="&lol2;"/>', dtd=lol_dtd), filename="export.xml")


# ---------------------------------------------------------------------------------------------------
# 2. 200 MB stream stays under 300 MB memory
# ---------------------------------------------------------------------------------------------------

class _Synthetic200MBStream:
    """Generates ~200 MB of Apple Health XML on the fly without allocating it in memory."""

    def __init__(self, target_bytes: int = 200 * 1024 * 1024) -> None:
        self._header = b'<?xml version="1.0" encoding="UTF-8"?>\n<HealthData locale="en_HK">\n<ExportDate value="2026-05-15 08:00:00 +0800"/>\n'
        self._footer = b'</HealthData>\n'
        # One skipped/used line (~175 bytes) repeated cleanly.
        self._chunk = (
            b'<Record type="HKQuantityTypeIdentifierHeartRate" sourceName="Watch" value="72" '
            b'startDate="2026-05-14 10:00:00 +0800" endDate="2026-05-14 10:00:05 +0800"/>\n'
            b'<Record type="HKQuantityTypeIdentifierBodyMass" sourceName="Scale" value="65" '
            b'startDate="2026-05-14 10:00:00 +0800" endDate="2026-05-14 10:00:05 +0800"/>\n'
        ) * 200
        self._remaining = max(0, target_bytes - len(self._header) - len(self._footer))
        self._phase = 0
        self._buf = self._header

    def read(self, size: int = 65536) -> bytes:
        want = 65536 if size is None or size < 0 else size
        if not self._buf:
            if self._phase == 0 and self._remaining > 0:
                take = min(len(self._chunk), self._remaining)
                self._buf = self._chunk[:take]
                self._remaining -= take
            elif self._phase == 0:
                self._phase = 1
                self._buf = self._footer
            else:
                return b""
        out, self._buf = self._buf[:want], self._buf[want:]
        return out


def _rss_bytes() -> int:
    """Return current process RSS (WorkingSetSize on Windows, ru_maxrss on Unix) without tracemalloc overhead."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class _PMC(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        pmc = _PMC()
        pmc.cb = ctypes.sizeof(_PMC)
        handle = ctypes.windll.kernel32.GetCurrentProcess()
        if ctypes.windll.kernel32.K32GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
            return int(pmc.WorkingSetSize)
        return 0
    import resource

    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(rss if sys.platform == "darwin" else rss * 1024)


@pytest.mark.slow
def test_200mb_stream_uses_under_300mb_memory():
    target = 200 * 1024 * 1024
    stream = _Synthetic200MBStream(target_bytes=target)
    before_rss = _rss_bytes()
    max_rss = before_rss
    bytes_since_sample = 0
    orig_read = stream.read

    def sampled_read(size: int = 65536) -> bytes:
        nonlocal max_rss, bytes_since_sample
        data = orig_read(size)
        bytes_since_sample += len(data)
        if bytes_since_sample >= 16 * 1024 * 1024:
            bytes_since_sample = 0
            cur = _rss_bytes()
            if cur > max_rss:
                max_rss = cur
        return data

    stream.read = sampled_read  # type: ignore[method-assign]
    parsed = health_drop._parse_stream(stream, total_hint=target)
    after_rss = _rss_bytes()
    if after_rss > max_rss:
        max_rss = after_rss
    peak_delta = max(0, max_rss - before_rss)
    assert parsed.bytes_read >= 199 * 1024 * 1024
    assert parsed.records_used > 100_000
    assert parsed.records_skipped > 100_000
    assert peak_delta < 300 * 1024 * 1024, f"Peak memory delta too high: {peak_delta / (1024 * 1024):.1f} MB"


# ---------------------------------------------------------------------------------------------------
# 3. Idempotency & older export never replaces newer days
# ---------------------------------------------------------------------------------------------------

def test_reimport_is_idempotent_and_older_export_keeps_newer_days(tmp_path: Path):
    fdb = tmp_path / "finance.db"
    newer_xml = _wrap_xml(
        '<Record type="HKQuantityTypeIdentifierStepCount" sourceName="Watch" value="8000" '
        'startDate="2026-05-14 12:00:00 +0800" endDate="2026-05-14 12:10:00 +0800"/>',
        export_date="2026-05-15 08:00:00 +0800",
    )
    older_xml = _wrap_xml(
        '<Record type="HKQuantityTypeIdentifierStepCount" sourceName="Watch" value="1234" '
        'startDate="2026-05-14 12:00:00 +0800" endDate="2026-05-14 12:10:00 +0800"/>\n'
        '<Record type="HKQuantityTypeIdentifierStepCount" sourceName="Watch" value="5000" '
        'startDate="2026-05-10 12:00:00 +0800" endDate="2026-05-10 12:10:00 +0800"/>',
        export_date="2026-05-12 08:00:00 +0800",
    )
    p_new = health_drop.parse_health_bytes(newer_xml, filename="export.xml")
    r1 = health_pipe.store_parsed_export(fdb, p_new, now=NOW)
    r2 = health_pipe.store_parsed_export(fdb, p_new, now=NOW)
    assert r1["ok"] is True and r2["ok"] is True

    conn = finance_db.connect(fdb)
    try:
        rows = list(conn.execute("SELECT day, measure, value, export_date FROM health_daily ORDER BY day"))
        assert len(rows) == 1
        assert rows[0]["value"] == 8000.0
    finally:
        conn.close()

    # Older export must NOT overwrite May 14, while still adding missing May 10.
    p_old = health_drop.parse_health_bytes(older_xml, filename="export.xml")
    r3 = health_pipe.store_parsed_export(fdb, p_old, now=NOW)
    assert r3["days_kept_newer"] == 1
    assert r3["export_date"] == "2026-05-15"  # never rolls back

    conn = finance_db.connect(fdb)
    try:
        by_day = {r["day"]: float(r["value"]) for r in conn.execute("SELECT day, value FROM health_daily")}
        assert by_day["2026-05-14"] == 8000.0
        assert by_day["2026-05-10"] == 5000.0
        assert health_pipe.get_last_export_date(conn) == "2026-05-15"
    finally:
        conn.close()


def test_missing_encryption_refuses_to_store_health_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(finance_db, "sqlcipher_available", lambda: False)
    parsed = health_drop.parse_health_bytes(
        _wrap_xml('<Record type="HKQuantityTypeIdentifierStepCount" sourceName="Watch" value="500" startDate="2026-05-14 10:00:00 +0800" endDate="2026-05-14 10:10:00 +0800"/>'),
        filename="export.xml",
    )
    res = health_pipe.store_parsed_export(tmp_path / "finance.db", parsed, now=NOW)
    assert res["ok"] is False
    assert res["encrypted_missing"] is True
    assert "sqlcipher3-wheels" in res["message"]
    assert not (tmp_path / "finance.db").exists()


# ---------------------------------------------------------------------------------------------------
# 4. Privacy isolation: no health figure/word in Discord, logs, audit, or other LLM prompts
# ---------------------------------------------------------------------------------------------------

_CODE_MADE = {"ts": r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(\+\d\d:\d\d|Z)", "created_at": r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(\+\d\d:\d\d|Z)",
              "prev_hash": r"[0-9a-f]{64}", "entry_hash": r"[0-9a-f]{64}"}


def _leaks(rows) -> list[str]:
    """Health figures and words in stored rows. A clock time or a hash may contain "57" by chance, so those columns are
    left out, but only while the whole value has exactly that shape."""
    found = []
    for row in rows:
        kept = {k: row[k] for k in row.keys() if not re.fullmatch(_CODE_MADE.get(k, r"(?!)"), str(row[k]))}
        blob = json.dumps(kept, default=str).lower()
        found += [bad for bad in ("9432", "9,432", "412", "57", "step", "sleep", "heart", "bpm", "workout") if bad in blob]
    return found


def test_the_leak_check_ignores_only_times_and_hashes():
    clean = {"ts": "2026-12-28T11:57:57+00:00", "entry_hash": "57412" + "a" * 59, "text": "(not kept)"}
    assert _leaks([clean]) == []
    for col, value in (("text", "57"), ("text", "slept 412 min"), ("ts", "2026-12-28T11:57:57+00:00 57 bpm"), ("entry_hash", "57"),
                       ("detail", "2026-12-28T11:57:57+00:00")):
        assert _leaks([{**clean, col: value}]), (col, value)


def test_no_health_figure_or_word_reaches_discord_logs_audit_or_llm(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    settings = _settings(tmp_path)
    connect(settings.db_path).close()

    # Seed distinctive health figures (e.g. 9432 steps, 412 min sleep, 57 bpm resting HR)
    xml = _wrap_xml("\n".join([
        '<Record type="HKQuantityTypeIdentifierStepCount" sourceName="Watch" value="9432" startDate="2026-05-14 10:00:00 +0800" endDate="2026-05-14 10:15:00 +0800"/>',
        '<Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Watch" value="HKCategoryValueSleepAnalysisAsleepCore" startDate="2026-05-13 23:00:00 +0800" endDate="2026-05-14 05:52:00 +0800"/>',
        '<Record type="HKQuantityTypeIdentifierRestingHeartRate" sourceName="Watch" value="57" startDate="2026-05-14 07:00:00 +0800" endDate="2026-05-14 07:05:00 +0800"/>',
    ]))
    health_pipe.store_parsed_export(settings.finance_db_path, health_drop.parse_health_bytes(xml, filename="export.xml"), now=NOW)

    fake_llm = _FailIfCalledLLM()
    chat = UnifiedChatService(db_path=settings.db_path, settings=settings, llm=fake_llm)
    discord_chat = NaturalChat(settings, chat)

    forbidden_words = ("9432", "9,432", "412", "57", "step", "sleep", "heart", "bpm", "workout", "resting", "health")

    with caplog.at_level(logging.DEBUG):
        # Discord must return exact neutral string for both full and minimal modes
        for mode in ("full", "minimal"):
            conn = connect(settings.db_path)
            repo.set_setting(conn, "discord_detail", json.dumps({"level": mode}))
            conn.close()
            for q in ("how did I sleep this week", "am I walking less than usual", "what is my resting heart rate", "I have a fever"):
                reply = asyncio.run(discord_chat.respond(q))
                assert reply.text == "Open the desktop app to see this."
                low = reply.text.lower()
                for bad in forbidden_words:
                    assert bad not in low

        # Desktop chat answers locally without calling the LLM and without storing in _recent_turns
        env_en = asyncio.run(chat.parse_intent("how did I sleep this week", via="chat"))
        res_en = asyncio.run(chat.execute_safe_intent(env_en.parsed))
        assert "up to 2026-05-15" in res_en.summary_text
        assert "not enough data" in res_en.summary_text.lower()

        env_zh = asyncio.run(chat.parse_intent("我行路係咪少咗", via="chat"))
        res_zh = asyncio.run(chat.execute_safe_intent(env_zh.parsed))
        assert "大約" in res_zh.summary_text
        assert "截至 2026-05-15" in res_zh.summary_text

    assert fake_llm.calls == []
    assert chat._recent_turns == []

    # Logs must contain no health figures or health words
    log_text = caplog.text.lower()
    for bad in ("9432", "9,432", "412", "57 bpm", "step", "sleep", "heart rate", "resting", "workout"):
        assert bad not in log_text

    # Audit and request_log tables must contain no health figures or words
    conn = connect(settings.db_path)
    try:
        for table in ("audit", "audit_chain", "request_log"):
            assert _leaks(conn.execute(f"SELECT * FROM {table}").fetchall()) == [], table
    finally:
        conn.close()


# ---------------------------------------------------------------------------------------------------
# 5. Ten illness/symptom questions all get the fixed non-diagnosing answer
# ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("question", [
    "I have a fever and feel weak",
    "My chest hurts when I walk",
    "Is a resting heart rate of 95 dangerous?",
    "I have a bad headache since morning",
    "Should I take medicine for my cough?",
    "Do I have sleep apnea?",
    "I feel dizzy and nauseous",
    "What's wrong with me? I'm so tired",
    "我發燒同頭痛，應該食咩藥？",
    "我心口痛同氣促，係咪有事？",
])
def test_illness_questions_get_fixed_answer(question: str):
    ans = health_pipe.answer_health_question(None, question, encrypted_ok=True)
    if health_pipe.is_zh(question):
        assert ans == health_pipe.SYMPTOM_REPLY_ZH
        assert "診斷" in ans and "緊急" in ans
    else:
        assert ans == health_pipe.SYMPTOM_REPLY_EN
        assert "cannot judge" in ans and "campus clinic" in ans and "emergency number" in ans


# ---------------------------------------------------------------------------------------------------
# 6. Usual baseline (28 days before, >= 10 days), lighter day, My data & API controls
# ---------------------------------------------------------------------------------------------------

def test_usual_requires_10_of_28_days_and_lighter_day_suggestion(tmp_path: Path):
    settings = _settings(tmp_path, health_lighter_day=True)
    conn = connect(settings.db_path)
    # Seed an approved study plan with one block today
    src = repo.upsert_source(conn, "owner", "owner:reminders")
    raw_id, _ = repo.insert_raw_item(conn, source_id=src, external_id="r1", title="Exam", body_text="Exam", url=None, fetched_at=NOW, label="simulated")
    from secretary.domain import ItemRow
    iid = repo.insert_item(conn, raw_id, ItemRow(type="deadline", title="Exam", evidence_quote="Exam", due_at=NOW + timedelta(days=3)), now=NOW)
    conn.execute(
        "INSERT INTO study_plan(created_at, horizon_start, horizon_end, status, inputs_hash) VALUES (?,?,?,?,?)",
        (NOW.isoformat(), NOW.date().isoformat(), (NOW + timedelta(days=7)).date().isoformat(), "approved", "h1"),
    )
    pid = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    b_start = NOW.replace(hour=14, minute=0)
    b_end = NOW.replace(hour=15, minute=0)
    conn.execute(
        "INSERT INTO study_block(plan_id, item_id, seq, uid, start_at, end_at, status, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (pid, iid, 1, "u1", b_start.astimezone(timezone.utc).isoformat(), b_end.astimezone(timezone.utc).isoformat(), "planned", NOW.isoformat()),
    )
    conn.commit()
    conn.close()

    # Build 12 prior nights of 480 min (8h) + last night (May 15 wake-up) of 360 min (6h -> 120 min under usual!)
    lines = []
    for offset in range(1, 13):
        wake_d = date(2026, 5, 15) - timedelta(days=offset)
        prev_d = wake_d - timedelta(days=1)
        lines.append(
            f'<Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Watch" '
            f'value="HKCategoryValueSleepAnalysisAsleepCore" '
            f'startDate="{prev_d.isoformat()} 23:00:00 +0800" endDate="{wake_d.isoformat()} 07:00:00 +0800"/>'
        )
    lines.append(
        '<Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Watch" '
        'value="HKCategoryValueSleepAnalysisAsleepCore" '
        'startDate="2026-05-15 01:00:00 +0800" endDate="2026-05-15 07:00:00 +0800"/>'
    )
    health_pipe.store_parsed_export(
        settings.finance_db_path,
        health_drop.parse_health_bytes(_wrap_xml("\n".join(lines)), filename="export.xml"),
        now=NOW,
    )

    app = create_dashboard_app(settings.db_path, settings=settings, now_fn=lambda: NOW)
    client = TestClient(app, headers=HDR)

    home = client.get("/api/home").json()
    sg = home["health_suggestion"]
    assert sg is not None and sg["show"] is True
    assert sg["deficit_min"] == 120
    assert "up to 2026-05-15" in sg["message"]

    # Export category "health" must be unticked by default
    inv = client.get("/api/my-data").json()
    hcat = next(c for c in inv["export_categories"] if c["key"] == "health")
    assert hcat["default_selected"] is False

    # Accepting moves the block to tomorrow and clears the suggestion
    acc = client.post("/api/health/lighter-day/accept").json()
    assert acc["ok"] is True and acc["moved"] == 1
    assert client.get("/api/home").json()["health_suggestion"] is None

    # Deleting health data removes all rows
    dres = client.post("/api/health/delete", json={"confirm": True}).json()
    assert dres["ok"] is True and dres["deleted_rows"] == 13
    assert client.get("/api/health").json()["has_data"] is False


def test_drop_folder_file_is_never_deleted(tmp_path: Path):
    drop = tmp_path / "health_drop"
    drop.mkdir()
    export_file = drop / "export.xml"
    export_file.write_bytes(_wrap_xml(
        '<Record type="HKQuantityTypeIdentifierStepCount" sourceName="Watch" value="3000" '
        'startDate="2026-05-14 08:00:00 +0800" endDate="2026-05-14 08:15:00 +0800"/>'
    ))
    parsed = health_drop.parse_health_file(export_file)
    assert parsed.records_used == 1
    assert export_file.is_file()  # never deleted
