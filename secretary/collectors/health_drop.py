"""Streaming Apple Health export reader (export.zip or export.xml).

Privacy and safety guarantees:
- Streams straight from the zip entry with ElementTree.iterparse and clears elements as it goes.
  Never loads the whole XML into memory and never unpacks it to disk.
- Accepts Apple's normal internal DTD (`<!DOCTYPE HealthData [...]>`), but refuses external DTDs,
  ALL entity declarations (general and parameter, preventing billion-laughs / XXE), and external
  entity references via expat handlers.
- Enforces hard limits: 4 GB uncompressed XML, 10 minutes wall time, and zip-bomb ratio checks
  (both from header metadata and live while streaming).
- Reads ONLY: step count, resting heart rate, heart rate, sleep analysis, and Workout.
  Ignores everything else (including clinical records, routes, ECG files, and unknown types).
- Never deletes or modifies the student's export file.
- Never logs health figures, raw records, or health words.
"""
from __future__ import annotations

import io
import os
import posixpath
import threading
import time
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO, Callable
from xml.etree import ElementTree as ET
from xml.parsers import expat

MAX_XML_BYTES = 4 * 1024 * 1024 * 1024  # 4 GB uncompressed XML
MAX_DURATION_S = 600.0  # 10 minutes
MAX_ZIP_RATIO = 200.0
ZIP_RATIO_MIN_BYTES = 1 * 1024 * 1024  # check ratio once > 1 MB
MAX_ZIP_ENTRIES = 50_000
READ_CHUNK_BYTES = 64 * 1024
SUPPORTED_SUFFIXES = (".zip", ".xml")
UNENCRYPTED_FILE_NOTE = (
    "This app never deletes your export file. The file is not encrypted, "
    "so you can delete it once imported."
)

# Allowlisted Apple Health record types ONLY.
TYPE_STEPS = "HKQuantityTypeIdentifierStepCount"
TYPE_RESTING_HR = "HKQuantityTypeIdentifierRestingHeartRate"
TYPE_HEART_RATE = "HKQuantityTypeIdentifierHeartRate"
TYPE_SLEEP = "HKCategoryTypeIdentifierSleepAnalysis"
ALLOWED_RECORD_TYPES = frozenset((TYPE_STEPS, TYPE_RESTING_HR, TYPE_HEART_RATE, TYPE_SLEEP))

# Sleep stage values (Apple HealthKit). "Awake" is ignored.
ASLEEP_VALUES = frozenset((
    "HKCategoryValueSleepAnalysisAsleep",
    "HKCategoryValueSleepAnalysisAsleepUnspecified",
    "HKCategoryValueSleepAnalysisAsleepCore",
    "HKCategoryValueSleepAnalysisAsleepDeep",
    "HKCategoryValueSleepAnalysisAsleepREM",
))
IN_BED_VALUE = "HKCategoryValueSleepAnalysisInBed"
SLEEP_SESSION_GAP = timedelta(hours=2)

# Skip directories known to hold non-summary attachments (routes, ECG, etc.).
_SKIP_DIR_PARTS = frozenset(("__macosx", "electrocardiograms", "workout-routes", "clinical-records"))


class HealthImportError(ValueError):
    """Fixed owner-facing error for health export parsing. Never contains raw record data."""


class UnsafeXmlError(HealthImportError):
    """Raised when an XML file contains external DTDs, entities, or entity expansion."""


class ZipBombError(HealthImportError):
    """Raised when a zip archive exceeds safe compression ratio or size limits."""


class ImportCancelledError(HealthImportError):
    """Raised when the owner cancels a background import."""


class ImportLimitError(HealthImportError):
    """Raised when the 4 GB or 10 minute limit is reached."""


@dataclass
class _HrBucket:
    count: int = 0
    total: float = 0.0
    min_val: float = float("inf")
    max_val: float = float("-inf")

    def add(self, value: float) -> None:
        self.count += 1
        self.total += value
        if value < self.min_val:
            self.min_val = value
        if value > self.max_val:
            self.max_val = value


@dataclass
class _WorkoutBucket:
    count: int = 0
    total_min: float = 0.0
    types: set[str] = field(default_factory=set)

    def add(self, duration_min: float, kind: str) -> None:
        self.count += 1
        self.total_min += max(0.0, duration_min)
        if kind:
            self.types.add(kind)


@dataclass
class DailyHealthRow:
    day: str  # YYYY-MM-DD in record's own timezone offset
    measure: str  # steps | resting_hr | heart_rate | sleep_min | sleep_in_bed_min | workouts
    value: float
    unit: str  # count | bpm | min | sessions
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class ParsedHealthExport:
    export_date: str  # YYYY-MM-DD
    days: list[DailyHealthRow]
    records_used: int
    records_skipped: int
    bytes_read: int
    in_bed_only_days: int = 0
    truncated: bool = False


def parse_apple_datetime(raw: str | None) -> datetime | None:
    """Parse timestamps like '2026-05-01 09:14:23 -0700', keeping the record's own offset."""
    if not raw:
        return None
    s = raw.strip()
    if len(s) < 19:
        return None
    try:
        # Standard Apple Health format: "YYYY-MM-DD HH:MM:SS +HHMM"
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S %z")
    except ValueError:
        pass
    try:
        norm = s[:-1] + "+00:00" if s.endswith("Z") else s
        dt = datetime.fromisoformat(norm)
        return dt if dt.tzinfo is not None else None
    except ValueError:
        return None


def _parse_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    try:
        val = float(raw)
    except ValueError:
        return None
    if val != val or val in (float("inf"), float("-inf")):  # NaN / inf
        return None
    return val


def _clean_workout_type(raw: str | None) -> str:
    if not raw:
        return "Other"
    name = raw.strip()
    for prefix in ("HKWorkoutActivityType",):
        if name.startswith(prefix):
            name = name[len(prefix):]
    return name[:60] or "Other"


def _duration_to_minutes(val: float, unit: str | None) -> float:
    u = (unit or "min").strip().lower()
    if u in ("s", "sec", "secs", "second", "seconds"):
        return val / 60.0
    if u in ("hr", "hrs", "hour", "hours", "h"):
        return val * 60.0
    return val


def _merge_intervals(intervals: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """Merge overlapping or touching intervals sorted by start time (timezone-aware)."""
    if not intervals:
        return []
    ordered = sorted(intervals, key=lambda pair: pair[0])
    merged: list[tuple[datetime, datetime]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            if end > prev_end:
                merged[-1] = (prev_start, end)
        else:
            merged.append((start, end))
    return merged


def _group_sleep_sessions_by_wake_day(
    intervals: list[tuple[datetime, datetime]],
) -> dict[str, float]:
    """Merge overlapping periods, cluster into nights (gap <= 2h), assign each night to its wake-up date."""
    merged = _merge_intervals(intervals)
    if not merged:
        return {}
    by_day: dict[str, float] = defaultdict(float)
    sess_start, sess_end = merged[0]
    sess_minutes = (sess_end - sess_start).total_seconds() / 60.0

    for start, end in merged[1:]:
        if start - sess_end <= SLEEP_SESSION_GAP:
            sess_minutes += (end - start).total_seconds() / 60.0
            if end > sess_end:
                sess_end = end
        else:
            wake_day = sess_end.date().isoformat()
            by_day[wake_day] += sess_minutes
            sess_start, sess_end = start, end
            sess_minutes = (end - start).total_seconds() / 60.0

    wake_day = sess_end.date().isoformat()
    by_day[wake_day] += sess_minutes
    return by_day


def _make_safe_xml_parser() -> ET.XMLParser:
    """Build an ElementTree XMLParser whose underlying expat parser accepts Apple's normal internal
    HealthData DTD but refuses external DTDs, ALL entity declarations, and external entity refs."""
    parser = ET.XMLParser()
    ep = parser.parser  # underlying xml.parsers.expat.XMLParserType
    ep.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)

    def _refuse_entity(*_args: Any) -> None:
        raise UnsafeXmlError("XML entity declarations and entity expansion are not allowed.")

    def _refuse_external(*_args: Any) -> int:
        raise UnsafeXmlError("XML external entities are not allowed.")

    def _check_doctype(doctype_name: str, system_id: str | None, public_id: str | None, _has_internal: int) -> None:
        if system_id is not None or public_id is not None:
            raise UnsafeXmlError("External DTD references are not allowed.")
        if doctype_name != "HealthData":
            raise UnsafeXmlError("Unexpected document type declaration.")

    ep.StartDoctypeDeclHandler = _check_doctype
    ep.EntityDeclHandler = _refuse_entity
    ep.UnparsedEntityDeclHandler = _refuse_entity
    ep.ExternalEntityRefHandler = _refuse_external
    return parser


class _LimitedStream:
    """Streaming wrapper enforcing byte cap, wall-clock timeout, cancellation, and live zip-bomb ratio."""

    def __init__(
        self,
        raw: BinaryIO,
        *,
        max_bytes: int = MAX_XML_BYTES,
        max_duration_s: float = MAX_DURATION_S,
        compressed_size: int | None = None,
        cancel_event: threading.Event | None = None,
        on_progress: Callable[[int, int], None] | None = None,
        total_hint: int = 0,
    ) -> None:
        self._raw = raw
        self._max_bytes = max_bytes
        self._deadline = time.monotonic() + max_duration_s
        self._compressed_size = compressed_size
        self._cancel = cancel_event
        self._on_progress = on_progress
        self._total_hint = total_hint
        self.bytes_read = 0
        self._last_report = 0

    def read(self, size: int = -1) -> bytes:
        if self._cancel is not None and self._cancel.is_set():
            raise ImportCancelledError("Import cancelled.")
        if time.monotonic() > self._deadline:
            raise ImportLimitError("Import stopped: exceeded the 10-minute time limit.")
        want = READ_CHUNK_BYTES if size is None or size < 0 else min(size, READ_CHUNK_BYTES)
        chunk = self._raw.read(want)
        if not chunk:
            return b""
        self.bytes_read += len(chunk)
        if self.bytes_read > self._max_bytes:
            raise ImportLimitError("Import stopped: XML exceeds the 4 GB limit.")
        if (
            self._compressed_size is not None
            and self._compressed_size > 0
            and self.bytes_read > ZIP_RATIO_MIN_BYTES
            and (self.bytes_read / self._compressed_size) > MAX_ZIP_RATIO
        ):
            raise ZipBombError("Import stopped: zip compression ratio exceeds safe limits.")
        if self._on_progress is not None and (self.bytes_read - self._last_report >= 512 * 1024):
            self._last_report = self.bytes_read
            self._on_progress(self.bytes_read, self._total_hint)
        return chunk


def _check_zip_info(info: zipfile.ZipInfo) -> None:
    if info.flag_bits & 0x1:
        raise HealthImportError("Encrypted zip entries are not supported.")
    if info.file_size > MAX_XML_BYTES:
        raise ImportLimitError("Import stopped: XML inside the zip exceeds the 4 GB limit.")
    if info.file_size > ZIP_RATIO_MIN_BYTES:
        if info.compress_size <= 0 or (info.file_size / info.compress_size) > MAX_ZIP_RATIO:
            raise ZipBombError("Import stopped: zip compression ratio exceeds safe limits.")


def _is_candidate_xml_entry(info: zipfile.ZipInfo) -> bool:
    if info.is_dir():
        return False
    name = info.filename.replace("\\", "/")
    if ".." in name.split("/"):
        return False
    lower = name.lower()
    if not lower.endswith(".xml"):
        return False
    base = posixpath.basename(lower)
    if base.startswith("._"):
        return False
    parts = [p for p in lower.split("/") if p]
    if any(p in _SKIP_DIR_PARTS for p in parts[:-1]):
        return False
    return True


def _has_healthdata_root(zf: zipfile.ZipFile, info: zipfile.ZipInfo, *, max_duration_s: float) -> bool:
    """Safely peek the opening XML of a zip entry to confirm its root element is HealthData."""
    _check_zip_info(info)
    try:
        with zf.open(info, "r") as raw:
            stream = _LimitedStream(
                raw,
                max_bytes=min(MAX_XML_BYTES, 2 * 1024 * 1024),
                max_duration_s=min(max_duration_s, 30.0),
                compressed_size=info.compress_size,
            )
            parser = _make_safe_xml_parser()
            ctx = ET.iterparse(stream, events=("start",), parser=parser)
            for _event, elem in ctx:
                return elem.tag == "HealthData"
    except UnsafeXmlError:
        raise
    except ZipBombError:
        raise
    except ImportLimitError:
        return False
    except (ET.ParseError, zipfile.BadZipFile, OSError, RuntimeError):
        return False
    return False


def find_health_xml_entry(zf: zipfile.ZipFile, *, max_duration_s: float = MAX_DURATION_S) -> zipfile.ZipInfo:
    """Find the main HealthData XML entry regardless of export language filename."""
    infos = zf.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        raise ZipBombError("Import stopped: zip contains too many files.")
    candidates = [i for i in infos if _is_candidate_xml_entry(i)]
    if not candidates:
        raise HealthImportError("No XML file was found in the zip archive.")
    # Prefer larger XML files first (the main export is almost always the largest XML, e.g. > export_cda.xml).
    candidates.sort(key=lambda i: (-i.file_size, i.filename))
    for info in candidates:
        if _has_healthdata_root(zf, info, max_duration_s=max_duration_s):
            return info
    raise HealthImportError("Could not find a HealthData export file inside the zip.")


def _parse_stream(
    raw: BinaryIO,
    *,
    compressed_size: int | None = None,
    total_hint: int = 0,
    max_bytes: int = MAX_XML_BYTES,
    max_duration_s: float = MAX_DURATION_S,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> ParsedHealthExport:
    """Stream-parse a HealthData XML binary stream into daily summary rows."""
    limited = _LimitedStream(
        raw,
        max_bytes=max_bytes,
        max_duration_s=max_duration_s,
        compressed_size=compressed_size,
        cancel_event=cancel_event,
        on_progress=on_progress,
        total_hint=total_hint,
    )
    parser = _make_safe_xml_parser()

    export_date: str | None = None
    latest_record_day: str | None = None
    records_used = 0
    records_skipped = 0
    seen_root = False
    truncated = False

    # Aggregators (O(days + day*hour*sources) memory).
    # steps_by_hour[(day, hour)][source] -> sum for that source in that hour
    steps_by_hour: dict[tuple[str, int], dict[str, float]] = defaultdict(lambda: defaultdict(float))
    resting_hr: dict[str, _HrBucket] = defaultdict(_HrBucket)
    heart_rate: dict[str, _HrBucket] = defaultdict(_HrBucket)
    asleep_intervals: list[tuple[datetime, datetime]] = []
    in_bed_intervals: list[tuple[datetime, datetime]] = []
    workouts: dict[str, _WorkoutBucket] = defaultdict(_WorkoutBucket)

    root: ET.Element | None = None
    depth = 0
    count_since_check = 0

    try:
        for event, elem in ET.iterparse(limited, events=("start", "end"), parser=parser):
            if event == "start":
                depth += 1
                if not seen_root:
                    seen_root = True
                    if elem.tag != "HealthData":
                        raise HealthImportError("This XML file does not have a HealthData root element.")
                    root = elem
                continue

            # event == "end"
            depth -= 1
            count_since_check += 1
            if count_since_check >= 2000:
                count_since_check = 0
                if cancel_event is not None and cancel_event.is_set():
                    raise ImportCancelledError("Import cancelled.")
                if time.monotonic() > limited._deadline:
                    raise ImportLimitError("Import stopped: exceeded the 10-minute time limit.")

            if depth == 1:
                tag = elem.tag
                attrib = elem.attrib
                if tag == "ExportDate":
                    dt = parse_apple_datetime(attrib.get("value"))
                    if dt is not None:
                        export_date = dt.date().isoformat()
                elif tag == "Record":
                    rtype = attrib.get("type")
                    if rtype not in ALLOWED_RECORD_TYPES:
                        records_skipped += 1
                    elif rtype == TYPE_STEPS:
                        dt_s = parse_apple_datetime(attrib.get("startDate"))
                        val = _parse_float(attrib.get("value"))
                        if dt_s is None or val is None or val < 0:
                            records_skipped += 1
                        else:
                            day = dt_s.date().isoformat()
                            if latest_record_day is None or day > latest_record_day:
                                latest_record_day = day
                            source = (attrib.get("sourceName") or attrib.get("device") or "unknown").strip()[:120]
                            steps_by_hour[(day, dt_s.hour)][source] += val
                            records_used += 1
                    elif rtype == TYPE_RESTING_HR:
                        dt_s = parse_apple_datetime(attrib.get("startDate"))
                        val = _parse_float(attrib.get("value"))
                        if dt_s is None or val is None or val <= 0:
                            records_skipped += 1
                        else:
                            day = dt_s.date().isoformat()
                            if latest_record_day is None or day > latest_record_day:
                                latest_record_day = day
                            resting_hr[day].add(val)
                            records_used += 1
                    elif rtype == TYPE_HEART_RATE:
                        dt_s = parse_apple_datetime(attrib.get("startDate"))
                        val = _parse_float(attrib.get("value"))
                        if dt_s is None or val is None or val <= 0:
                            records_skipped += 1
                        else:
                            day = dt_s.date().isoformat()
                            if latest_record_day is None or day > latest_record_day:
                                latest_record_day = day
                            heart_rate[day].add(val)
                            records_used += 1
                    elif rtype == TYPE_SLEEP:
                        stage = (attrib.get("value") or "").strip()
                        dt_s = parse_apple_datetime(attrib.get("startDate"))
                        dt_e = parse_apple_datetime(attrib.get("endDate"))
                        if dt_s is None or dt_e is None or dt_e <= dt_s:
                            records_skipped += 1
                        elif stage in ASLEEP_VALUES:
                            wake = dt_e.date().isoformat()
                            if latest_record_day is None or wake > latest_record_day:
                                latest_record_day = wake
                            asleep_intervals.append((dt_s, dt_e))
                            records_used += 1
                        elif stage == IN_BED_VALUE:
                            wake = dt_e.date().isoformat()
                            if latest_record_day is None or wake > latest_record_day:
                                latest_record_day = wake
                            in_bed_intervals.append((dt_s, dt_e))
                            records_used += 1
                        else:
                            # Awake or unknown sleep stage
                            records_skipped += 1
                elif tag == "Workout":
                    dt_s = parse_apple_datetime(attrib.get("startDate"))
                    dur = _parse_float(attrib.get("duration"))
                    if dt_s is None or dur is None or dur < 0:
                        records_skipped += 1
                    else:
                        day = dt_s.date().isoformat()
                        if latest_record_day is None or day > latest_record_day:
                            latest_record_day = day
                        dur_min = _duration_to_minutes(dur, attrib.get("durationUnit"))
                        wtype = _clean_workout_type(attrib.get("workoutActivityType"))
                        workouts[day].add(dur_min, wtype)
                        records_used += 1
                else:
                    # Ignore ActivitySummary, ClinicalRecord, Correlation, Me, etc.
                    records_skipped += 1

                elem.clear()
                if root is not None:
                    root.clear()
            elif depth > 1:
                elem.clear()
    except (UnsafeXmlError, ZipBombError, ImportCancelledError, ImportLimitError):
        raise
    except ET.ParseError as exc:
        if not seen_root:
            raise HealthImportError("This file is not valid HealthData XML.") from exc
        # A cut-off file: keep whatever complete records were already read and mark truncated=True.
        truncated = True
    except (zipfile.BadZipFile, OSError, EOFError, RuntimeError) as exc:
        if not seen_root:
            raise HealthImportError("Could not read the export file.") from exc
        truncated = True

    if not seen_root:
        raise HealthImportError("This XML file is empty or missing a HealthData root element.")

    if on_progress is not None:
        on_progress(limited.bytes_read, total_hint or limited.bytes_read)

    # Collapse hourly step buckets: for each (day, hour), take max across sources (never sum sources).
    steps_by_day: dict[str, float] = defaultdict(float)
    for (day, _hour), src_map in steps_by_hour.items():
        if src_map:
            steps_by_day[day] += max(src_map.values())

    asleep_by_day = _group_sleep_sessions_by_wake_day(asleep_intervals)
    in_bed_by_day = _group_sleep_sessions_by_wake_day(in_bed_intervals)

    days: list[DailyHealthRow] = []
    for day, total_steps in sorted(steps_by_day.items()):
        days.append(DailyHealthRow(
            day=day,
            measure="steps",
            value=round(total_steps, 1),
            unit="count",
            detail={"approximate": True},
        ))

    for day, bucket in sorted(resting_hr.items()):
        days.append(DailyHealthRow(
            day=day,
            measure="resting_hr",
            value=round(bucket.total / bucket.count, 1),
            unit="bpm",
            detail={
                "count": bucket.count,
                "min": round(bucket.min_val, 1),
                "max": round(bucket.max_val, 1),
            },
        ))

    for day, bucket in sorted(heart_rate.items()):
        days.append(DailyHealthRow(
            day=day,
            measure="heart_rate",
            value=round(bucket.total / bucket.count, 1),
            unit="bpm",
            detail={
                "count": bucket.count,
                "min": round(bucket.min_val, 1),
                "max": round(bucket.max_val, 1),
            },
        ))

    in_bed_only_days = 0
    for day, mins in sorted(asleep_by_day.items()):
        days.append(DailyHealthRow(
            day=day,
            measure="sleep_min",
            value=round(mins, 1),
            unit="min",
            detail={"asleep_only": True},
        ))

    for day, mins in sorted(in_bed_by_day.items()):
        if day not in asleep_by_day:
            in_bed_only_days += 1
            days.append(DailyHealthRow(
                day=day,
                measure="sleep_in_bed_min",
                value=round(mins, 1),
                unit="min",
                detail={"in_bed_only": True},
            ))

    for day, bucket in sorted(workouts.items()):
        days.append(DailyHealthRow(
            day=day,
            measure="workouts",
            value=float(bucket.count),
            unit="sessions",
            detail={
                "total_min": round(bucket.total_min, 1),
                "types": sorted(bucket.types)[:10],
            },
        ))

    final_export_date = export_date or latest_record_day or datetime.now().date().isoformat()
    return ParsedHealthExport(
        export_date=final_export_date,
        days=days,
        records_used=records_used,
        records_skipped=records_skipped,
        bytes_read=limited.bytes_read,
        in_bed_only_days=in_bed_only_days,
        truncated=truncated,
    )


def parse_health_bytes(
    data: bytes,
    *,
    filename: str = "export.zip",
    max_bytes: int = MAX_XML_BYTES,
    max_duration_s: float = MAX_DURATION_S,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> ParsedHealthExport:
    """Parse uploaded export.zip or export.xml bytes in memory without unpacking to disk."""
    buf = io.BytesIO(data)
    if zipfile.is_zipfile(buf) or filename.lower().endswith(".zip"):
        buf.seek(0)
        try:
            with zipfile.ZipFile(buf, "r") as zf:
                entry = find_health_xml_entry(zf, max_duration_s=max_duration_s)
                _check_zip_info(entry)
                with zf.open(entry, "r") as raw:
                    return _parse_stream(
                        raw,
                        compressed_size=entry.compress_size,
                        total_hint=entry.file_size,
                        max_bytes=max_bytes,
                        max_duration_s=max_duration_s,
                        cancel_event=cancel_event,
                        on_progress=on_progress,
                    )
        except zipfile.BadZipFile as exc:
            raise HealthImportError("That zip file is damaged.") from exc
    buf.seek(0)
    return _parse_stream(
        buf,
        total_hint=len(data),
        max_bytes=max_bytes,
        max_duration_s=max_duration_s,
        cancel_event=cancel_event,
        on_progress=on_progress,
    )


def parse_health_file(
    path: Path | str,
    *,
    max_bytes: int = MAX_XML_BYTES,
    max_duration_s: float = MAX_DURATION_S,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> ParsedHealthExport:
    """Stream-parse an export.zip or export.xml file from disk without unpacking it."""
    p = Path(path)
    if not p.is_file():
        raise HealthImportError("Export file not found.")
    size = p.stat().st_size
    if p.suffix.lower() not in SUPPORTED_SUFFIXES:
        raise HealthImportError("Choose a .zip or .xml file exported from the Health app.")
    if p.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(p, "r") as zf:
                entry = find_health_xml_entry(zf, max_duration_s=max_duration_s)
                _check_zip_info(entry)
                with zf.open(entry, "r") as raw:
                    return _parse_stream(
                        raw,
                        compressed_size=entry.compress_size,
                        total_hint=entry.file_size,
                        max_bytes=max_bytes,
                        max_duration_s=max_duration_s,
                        cancel_event=cancel_event,
                        on_progress=on_progress,
                    )
        except zipfile.BadZipFile as exc:
            raise HealthImportError("That zip file is damaged.") from exc
    with p.open("rb") as raw:
        return _parse_stream(
            raw,
            total_hint=size,
            max_bytes=max_bytes,
            max_duration_s=max_duration_s,
            cancel_event=cancel_event,
            on_progress=on_progress,
        )


def find_drop_files(drop_dir: Path | str | None) -> list[Path]:
    """List export.zip / export.xml files in the configured drop folder (newest first)."""
    if drop_dir is None or not str(drop_dir).strip():
        return []
    folder = Path(drop_dir)
    if not folder.is_dir():
        return []
    files = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_SUFFIXES]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return files


class HealthImportManager:
    """Runs one background health export import at a time with progress reporting and Cancel."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._status: dict[str, Any] = {
            "state": "idle",  # idle | running | done | cancelled | error
            "progress_bytes": 0,
            "total_bytes": 0,
            "records_used": 0,
            "records_skipped": 0,
            "days_written": 0,
            "days_kept_newer": 0,
            "in_bed_only_days": 0,
            "truncated": False,
            "export_date": None,
            "message": "",
            "file_note": UNENCRYPTED_FILE_NOTE,
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._status)

    def is_running(self) -> bool:
        with self._lock:
            return self._status["state"] == "running"

    def cancel(self) -> bool:
        with self._lock:
            if self._status["state"] != "running":
                return False
            self._cancel_event.set()
            return True

    def start(self, worker: Callable[[threading.Event, Callable[[int, int], None]], dict[str, Any]]) -> bool:
        """Launch a background import. Returns False if one is already running."""
        with self._lock:
            if self._status["state"] == "running":
                return False
            self._cancel_event = threading.Event()
            cancel_ev = self._cancel_event
            self._status = {
                "state": "running",
                "progress_bytes": 0,
                "total_bytes": 0,
                "records_used": 0,
                "records_skipped": 0,
                "days_written": 0,
                "days_kept_newer": 0,
                "in_bed_only_days": 0,
                "truncated": False,
                "export_date": None,
                "message": "Reading export file...",
                "file_note": UNENCRYPTED_FILE_NOTE,
            }

        def _on_progress(done: int, total: int) -> None:
            with self._lock:
                self._status["progress_bytes"] = done
                self._status["total_bytes"] = total

        def _run() -> None:
            try:
                result = worker(cancel_ev, _on_progress)
            except ImportCancelledError:
                with self._lock:
                    self._status.update(state="cancelled", message="Import cancelled.")
                return
            except HealthImportError as exc:
                with self._lock:
                    self._status.update(state="error", message=str(exc))
                return
            except Exception:  # noqa: BLE001 - never leak internals or health data in status
                with self._lock:
                    self._status.update(state="error", message="Could not import that file.")
                return
            with self._lock:
                self._status.update(
                    state="done",
                    records_used=int(result.get("records_used", 0)),
                    records_skipped=int(result.get("records_skipped", 0)),
                    days_written=int(result.get("days_written", 0)),
                    days_kept_newer=int(result.get("days_kept_newer", 0)),
                    in_bed_only_days=int(result.get("in_bed_only_days", 0)),
                    truncated=bool(result.get("truncated", False)),
                    export_date=result.get("export_date"),
                    message=str(result.get("message") or "Import finished."),
                    file_note=UNENCRYPTED_FILE_NOTE,
                )

        t = threading.Thread(target=_run, daemon=True, name="health-import-worker")
        with self._lock:
            self._thread = t
        t.start()
        return True
