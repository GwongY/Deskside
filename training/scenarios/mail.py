"""Synthetic training data maker for the `mail` expert (`extract`, `triage`, `eligibility`).

Target: <=3,000 kept (~75% extract, ~15% triage, ~10% eligibility).
Code invents the structured case and complete gold answer FIRST, then builds the email around it
and renders prompts using the app's own live functions:
- `secretary/pipeline/extract.py:build_extract_parts`
- `secretary/pipeline/triage.py:build_triage_messages`
- `secretary/pipeline/eligibility.py:build_eligibility_messages`

Every generated answer is validated against today's live Pydantic schemas (`ExtractResult`,
`TriageDecision`, `EligibilityResult`) and `validate_mail_example(...)`.
"""
from __future__ import annotations

import json
import random
import re
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from secretary.pipeline import eligibility, extract, triage
from secretary.pipeline.item_rules import written_dates
from secretary.prefs import Interests

MAIL_MAX_EXAMPLES = 3000
TZ = ZoneInfo("Asia/Hong_Kong")
OWNER_KINDS = ("student", "working", "family", "retired", "other")

# Synthetic training-only pools (zero overlap with eval/ or holdout/)
_TRAIN_COURSES = (
    "SYN2101", "SYN3204", "SYN1809", "SYN4110", "SYN2605", "SYN3902",
    "MKT2408", "ARC3112", "ENV1904", "BIO2715", "FIN3306", "SOC2042",
)
_TRAIN_PAYEES = (
    "NorthStar Power", "Crestline Fibre", "EastBay Waterworks", "PeakGas HK",
    "Greenhill Estates", "Sunnyvale Clinic", "HarbourTel Mobile", "SilverLine Insurance",
    "Bayview Broadband", "MetroGrid Energy", "CedarPark Management", "Oceanic Dental",
)
_TRAIN_SENDERS = (
    "admin@northstar-u.example", "billing@crestline.example", "clinic@sunnyvale.example",
    "notices@eastbay.example", "grants@pacific-fund.example", "coord@metro-office.example",
    "support@harbourtel.example", "parcel@quicklocker.example", "hr@verve-studio.example",
    "club@cedarpark.example", "registrar@synth-college.example", "events@civic-hall.example",
)
_TRAIN_PLACES = (
    "Block K Room 304", "Wing D Hall 2", "Tower M 11/F", "Quarry Bay Locker #42",
    "Tsuen Wan Clinic Room 7", "North Annex 502", "Central Service Desk B", "Shatin Studio 3",
)
_TRAIN_ITEMS = (
    "Lab Report", "Case Brief", "Group Proposal", "Reflection Essay",
    "Design Portfolio", "Dataset Audit", "Fieldwork Log", "Seminar Outline",
)
_TRAIN_SERVICES = (
    "Health Shield Policy", "Home Broadband Plan", "Locker Membership",
    "Cloud Backup Trial", "Commuter Pass", "Dental Care Plan", "Gym Annual Pass", "Library Card",
)
_TRAIN_GREETINGS = ("Dear all,", "Hello,", "Hi there,", "Dear member,", "Attention:", "Reminder:", "Notice:", "Good morning,")
_TRAIN_CLOSINGS = (
    "Best regards,\nOperations Desk",
    "Thank you,\nAdmin Team",
    "Kind regards,\nService Office",
    "Regards,\nCoordinator",
    "Thanks,\nSupport Desk",
    "Sincerely,\nOffice Staff",
)


def validate_mail_example(
    body: str,
    gold_items: list[dict[str, Any]],
    *,
    received: date,
    allowed_extra_dates: set[date] | None = None,
) -> tuple[bool, str]:
    """Keep only if every fact in gold_items is in/derivable from `body` and no unexpected extra date appears."""
    body_cf = body.casefold()
    dates_in_text = written_dates(body, near=received)
    if any(tok in body_cf for tok in ("tomorrow", "\u807d\u65e5", "\u660e\u5929", "\u660e\u65e5")):
        dates_in_text.add(received + timedelta(days=1))
    if any(tok in body_cf for tok in ("in two days", "day after tomorrow", "\u5f8c\u65e5", "\u5f8c\u5929")):
        dates_in_text.add(received + timedelta(days=2))
    if any(tok in body_cf for tok in ("next week", "\u4e0b\u661f\u671f", "\u4e0b\u500b\u79ae\u62dc")):
        dates_in_text.add(received + timedelta(days=7))
    if any(tok in body_cf for tok in ("in three days", "\u4e09\u65e5\u5f8c")):
        dates_in_text.add(received + timedelta(days=3))

    gold_dates: set[date] = set()
    for it in gold_items:
        quote = str(it.get("evidence_quote") or "").strip()
        if quote and quote not in body:
            return False, "evidence_quote not verbatim in body"
        due = it.get("due_date")
        if due:
            try:
                d = date.fromisoformat(str(due))
            except ValueError:
                return False, f"invalid due_date {due}"
            if d not in dates_in_text:
                return False, f"ungrounded due_date {due}"
            gold_dates.add(d)
        if it.get("life_kind") == "bill":
            payee = str(it.get("payee") or "")
            if payee and payee.casefold() not in body_cf:
                return False, f"bill payee {payee!r} not in body"
            amt = it.get("amount")
            if amt is not None and str(int(amt)) not in body:
                return False, f"bill amount {amt} not in body"
        code = it.get("course_code")
        if code and str(code).casefold() not in body_cf:
            return False, f"course_code {code!r} not in body"

    # Reject any unexpected extra date in body beyond gold_dates + explicitly allowed distractor dates
    permitted = set(gold_dates) | set(allowed_extra_dates or ())
    extra = dates_in_text - permitted
    if extra:
        return False, f"unexpected extra date(s) in mail: {sorted(d.isoformat() for d in extra)}"
    return True, ""


def convert_legacy_mail_example(row: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """Convert an older mail extract record ONLY if all new fields are deterministically fillable; else drop."""
    items = row.get("items")
    if not isinstance(items, list):
        return None, "missing_items"
    converted: list[dict[str, Any]] = []
    valid_life_kinds = {"none", "bill", "renewal", "appointment", "pickup"}
    for it in items:
        if not isinstance(it, dict):
            return None, "bad_item"
        if not it.get("title") or not it.get("type") or not it.get("evidence_quote"):
            return None, "missing_core_field"
        if it.get("type") in ("event", "opportunity") and "invited_only" not in it:
            return None, "missing_invited_only"
        if "life_kind" not in it:
            if it.get("course_code") or it.get("item_type") == "academic_deadline":
                life_kind = "none"
            else:
                return None, "missing_life_kind"
        else:
            raw_lk = str(it["life_kind"])
            if raw_lk == "other" and (it.get("course_code") or it.get("item_type") == "academic_deadline"):
                life_kind = "none"
            elif raw_lk in valid_life_kinds:
                life_kind = raw_lk
            else:
                return None, "invalid_life_kind"
        if life_kind == "bill" and (not it.get("payee") or it.get("amount") is None):
            return None, "missing_bill_fields"
        out_it = {
            **it,
            "life_kind": life_kind,
            "invited_only": it.get("invited_only", "no"),
            "date_range": it.get("date_range", "none"),
            "payee": it.get("payee"),
            "amount": it.get("amount"),
            "currency": it.get("currency"),
        }
        converted.append(out_it)
    return {**row, "items": converted}, ""


def convert_legacy_batch(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Convert a batch of legacy mail records, returning (kept, dropped_counts_by_reason)."""
    kept: list[dict[str, Any]] = []
    dropped: dict[str, int] = {}
    for r in rows:
        conv, reason = convert_legacy_mail_example(r)
        if conv is not None:
            kept.append(conv)
        else:
            dropped[reason] = dropped.get(reason, 0) + 1
    return kept, dropped


def _make_item(
    *,
    title: str,
    item_type_broad: str,
    item_type: str,
    life_kind: str,
    evidence_quote: str,
    course: str | None = None,
    course_code: str | None = None,
    due_at: str | None = None,
    due_date: str | None = None,
    due_time: str | None = None,
    time_known: bool = False,
    is_mandatory: bool = True,
    invited_only: str = "no",
    date_range: str = "none",
    payee: str | None = None,
    amount: float | None = None,
    currency: str | None = None,
) -> dict[str, Any]:
    return {
        "title": title,
        "type": item_type_broad,
        "item_type": item_type,
        "life_kind": life_kind,
        "course": course,
        "course_code": course_code,
        "due_at": due_at,
        "due_date": due_date,
        "due_time": due_time,
        "time_known": time_known,
        "is_mandatory": is_mandatory,
        "invited_only": invited_only,
        "date_range": date_range,
        "payee": payee,
        "amount": amount,
        "currency": currency,
        "weight": None,
        "confidence": 0.97,
        "suspicious": False,
        "evidence_quote": evidence_quote,
    }


def _build_extract_examples(n: int, rng: random.Random, seed: int) -> list[dict[str, Any]]:
    """Build diverse extract examples focusing on easy-to-misread date/action cases."""
    out: list[dict[str, Any]] = []
    base = date(2027, 6, 1)  # distinct future window from holdout (Feb-Apr 2027)
    # 12 distinct extract builders covering all easy-to-misread cases
    builders = (
        "ext_course_deadline",
        "ext_posted_not_deadline",
        "ext_moved_deadline",
        "ext_range_act_within",
        "ext_range_lasts_optional",
        "ext_relative_date",
        "ext_two_dates_same_mail",
        "ext_bill_unpaid",
        "ext_bill_already_paid_noop",
        "ext_renewal_mandatory",
        "ext_appointment_confirmed",
        "ext_pickup_and_noop_mix",
    )

    for i in range(n):
        bname = builders[i % len(builders)]
        owner = OWNER_KINDS[i % len(OWNER_KINDS)]
        lang = ("en", "zh-HK", "yue", "mixed")[i % 4]
        rec = base + timedelta(days=(i * 3) % 120)
        rec_dt = datetime(rec.year, rec.month, rec.day, 9 + (i % 8), 15, tzinfo=TZ)
        now_dt = rec_dt + timedelta(hours=1)
        code = _TRAIN_COURSES[(i * 5) % len(_TRAIN_COURSES)]
        payee = _TRAIN_PAYEES[(i * 7) % len(_TRAIN_PAYEES)]
        place = _TRAIN_PLACES[(i * 3) % len(_TRAIN_PLACES)]
        itm_name = _TRAIN_ITEMS[(i * 5) % len(_TRAIN_ITEMS)]
        svc = _TRAIN_SERVICES[(i * 3) % len(_TRAIN_SERVICES)]
        greet = _TRAIN_GREETINGS[i % len(_TRAIN_GREETINGS)]
        close = _TRAIN_CLOSINGS[i % len(_TRAIN_CLOSINGS)]
        hh = f"{11 + (i % 8):02d}:{(i % 2) * 30:02d}"
        amt = 180 + (i % 45) * 17
        allowed_extra: set[date] = set()

        if bname == "ext_course_deadline":
            due = rec + timedelta(days=4 + (i % 10))
            if lang == "en":
                quote = f"Submit {code} {itm_name} #{i + 1} by {due:%d %B %Y} at {hh}."
                body = f"{greet}\n{quote}\nUpload PDF only.\n{close}"
                title = f"{code} {itm_name} #{i + 1}"
            elif lang == "zh-HK":
                quote = f"\u8acb\u65bc{due.year}\u5e74{due.month}\u6708{due.day}\u65e5{hh}\u524d\u63d0\u4ea4{code} {itm_name} #{i + 1}\u3002"
                body = f"\u4f60\u597d\uff1a\n{quote}\n{close}"
                title = f"{code} {itm_name} #{i + 1}"
            elif lang == "yue":
                quote = f"\u8a18\u5f97\u55ba{due.year}\u5e74{due.month}\u6708{due.day}\u65e5{hh}\u524d\u4ea4{code} {itm_name} #{i + 1}\u3002"
                body = f"\u63d0\u63d0\u4f60\uff1a\n{quote}"
                title = f"\u4ea4{code} {itm_name} #{i + 1}"
            else:
                quote = f"{code} {itm_name} #{i + 1} \u8981\u55ba {due.isoformat()} {hh} \u524d\u4ea4\u3002"
                body = f"{greet}\n{quote}"
                title = f"{code} {itm_name} #{i + 1}"
            gold_items = [
                _make_item(
                    title=title, item_type_broad="deadline", item_type="academic_deadline", life_kind="none",
                    course=code, course_code=code, due_at=f"{due.isoformat()}T{hh}",
                    due_date=due.isoformat(), due_time=hh, time_known=True, is_mandatory=True,
                    evidence_quote=quote,
                )
            ]

        elif bname == "ext_posted_not_deadline":
            # Posted date + class date are NOT deadlines; only real submission due date counts (or nothing!)
            posted = rec - timedelta(days=1)
            due = rec + timedelta(days=6 + (i % 7))
            allowed_extra.add(posted)
            if i % 3 == 0:
                # Posted date only, no deadline at all!
                body = f"{greet}\nLecture slides posted on {posted:%d %B %Y} for {code} at {place}. No submission is needed.\n{close}"
                gold_items = []
            else:
                quote = f"Posted {posted:%d %b %Y}: submit {code} {itm_name} by {due:%d %B %Y} at {hh}."
                body = f"{greet}\n{quote}\n{close}"
                gold_items = [
                    _make_item(
                        title=f"{code} {itm_name}", item_type_broad="deadline", item_type="academic_deadline", life_kind="none",
                        course=code, course_code=code, due_at=f"{due.isoformat()}T{hh}",
                        due_date=due.isoformat(), due_time=hh, time_known=True, is_mandatory=True,
                        evidence_quote=quote,
                    )
                ]

        elif bname == "ext_moved_deadline":
            old_d = rec + timedelta(days=3)
            new_d = rec + timedelta(days=8 + (i % 5))
            allowed_extra.add(old_d)
            if lang in ("zh-HK", "yue"):
                quote = f"{code} {itm_name}\u622a\u6b62\u65e5\u671f\u7531{old_d.year}\u5e74{old_d.month}\u6708{old_d.day}\u65e5\u5ef6\u671f\u81f3{new_d.year}\u5e74{new_d.month}\u6708{new_d.day}\u65e5{hh}\u3002"
                body = f"\u901a\u77e5\uff1a\n{quote}"
            else:
                quote = f"The {code} {itm_name} deadline has moved from {old_d:%d %b %Y} to {new_d:%d %B %Y} at {hh}."
                body = f"{greet}\n{quote}\n{close}"
            gold_items = [
                _make_item(
                    title=f"{code} {itm_name} (revised)", item_type_broad="deadline", item_type="schedule_change", life_kind="none",
                    course=code, course_code=code, due_at=f"{new_d.isoformat()}T{hh}",
                    due_date=new_d.isoformat(), due_time=hh, time_known=True, is_mandatory=True,
                    evidence_quote=quote,
                )
            ]

        elif bname == "ext_range_act_within":
            start = rec + timedelta(days=4)
            end = start + timedelta(days=5)
            allowed_extra.add(start)
            quote = f"{svc} renewal window is open from {start:%d %b %Y} to {end:%d %b %Y}; complete it before closing."
            body = f"{greet}\n{quote}\n{close}"
            gold_items = [
                _make_item(
                    title=f"Renew {svc}", item_type_broad="deadline", item_type="admin_action", life_kind="renewal",
                    due_at=end.isoformat(), due_date=end.isoformat(), is_mandatory=True,
                    date_range="act_within", evidence_quote=quote,
                )
            ]

        elif bname == "ext_range_lasts_optional":
            start = rec + timedelta(days=6)
            end = start + timedelta(days=3)
            allowed_extra.add(end)
            quote = f"Autumn Maker Fair at {place} runs from {start:%d %b %Y} to {end:%d %b %Y}; all are welcome."
            body = f"{greet}\nYou are invited to drop by.\n{quote}\n{close}"
            gold_items = [
                _make_item(
                    title=f"Autumn Maker Fair ({place})", item_type_broad="event", item_type="optional_event", life_kind="none",
                    due_at=start.isoformat(), due_date=start.isoformat(), is_mandatory=False,
                    invited_only="yes", date_range="lasts", evidence_quote=quote,
                )
            ]

        elif bname == "ext_relative_date":
            offset = 1 if i % 2 == 0 else 2
            due = rec + timedelta(days=offset)
            if lang == "en":
                rel = "tomorrow" if offset == 1 else "in two days"
                quote = f"Please confirm {svc} details {rel} before {hh}."
                body = f"{greet}\n{quote}\n{close}"
            elif lang == "zh-HK":
                rel = "\u660e\u65e5" if offset == 1 else "\u5f8c\u65e5"
                quote = f"\u8acb\u65bc{rel}{hh}\u524d\u78ba\u8a8d{svc}\u8cc7\u6599\u3002"
                body = f"\u4f60\u597d\uff1a\n{quote}"
            elif lang == "yue":
                rel = "\u807d\u65e5" if offset == 1 else "\u5f8c\u65e5"
                quote = f"\u8a18\u5f97{rel}{hh}\u524d\u78ba\u8a8d{svc}\u5b89\u6392\u3002"
                body = f"\u63d0\u63d0\u4f60\uff1a\n{quote}"
            else:
                rel = "\u807d\u65e5" if offset == 1 else "in two days"
                quote = f"Please confirm {svc} {rel} before {hh}."
                body = f"{greet}\n{quote}"
            gold_items = [
                _make_item(
                    title=f"Confirm {svc}", item_type_broad="deadline", item_type="admin_action", life_kind="renewal",
                    due_at=f"{due.isoformat()}T{hh}", due_date=due.isoformat(), due_time=hh,
                    time_known=True, is_mandatory=True, evidence_quote=quote,
                )
            ]

        elif bname == "ext_two_dates_same_mail":
            d1 = rec + timedelta(days=5)
            d2 = rec + timedelta(days=11)
            q1 = f"Submit {code} draft outline by {d1:%d %B %Y}."
            q2 = f"Upload final {code} {itm_name} by {d2:%d %B %Y} at {hh}."
            body = f"{greet}\nTwo milestones ahead:\n1) {q1}\n2) {q2}\n{close}"
            gold_items = [
                _make_item(
                    title=f"{code} draft outline", item_type_broad="deadline", item_type="academic_deadline", life_kind="none",
                    course=code, course_code=code, due_at=d1.isoformat(), due_date=d1.isoformat(),
                    is_mandatory=True, evidence_quote=q1,
                ),
                _make_item(
                    title=f"{code} final {itm_name}", item_type_broad="deadline", item_type="academic_deadline", life_kind="none",
                    course=code, course_code=code, due_at=f"{d2.isoformat()}T{hh}",
                    due_date=d2.isoformat(), due_time=hh, time_known=True, is_mandatory=True,
                    evidence_quote=q2,
                ),
            ]

        elif bname == "ext_bill_unpaid":
            due = rec + timedelta(days=12)
            if lang in ("zh-HK", "yue"):
                quote = f"{payee}\u8cec\u55ae\u91d1\u984d HKD {amt}\uff0c\u8acb\u65bc{due.year}\u5e74{due.month}\u6708{due.day}\u65e5\u524d\u7e73\u4ed8\u3002"
                body = f"\u8cec\u55ae\u901a\u77e5\uff1a\n{quote}"
            else:
                quote = f"{payee} statement due {due:%d %B %Y}: HKD {amt}."
                body = f"{greet}\n{quote}\nPay via FPS.\n{close}"
            gold_items = [
                _make_item(
                    title=f"Pay {payee} bill", item_type_broad="deadline", item_type="admin_action", life_kind="bill",
                    due_at=due.isoformat(), due_date=due.isoformat(), is_mandatory=True,
                    payee=payee, amount=float(amt), currency="HKD", evidence_quote=quote,
                )
            ]

        elif bname == "ext_bill_already_paid_noop":
            paid_d = rec - timedelta(days=1)
            allowed_extra.add(paid_d)
            body = f"{greet}\nAuto-pay confirmation: your {payee} payment of HKD {amt} cleared on {paid_d:%d %B %Y}. No action is needed.\n{close}"
            gold_items = []

        elif bname == "ext_renewal_mandatory":
            due = rec + timedelta(days=9)
            quote = f"Your {svc} expires on {due:%d %B %Y}; renew before then to avoid interruption."
            body = f"{greet}\n{quote}\n{close}"
            gold_items = [
                _make_item(
                    title=f"Renew {svc}", item_type_broad="deadline", item_type="admin_action", life_kind="renewal",
                    due_at=due.isoformat(), due_date=due.isoformat(), is_mandatory=True,
                    evidence_quote=quote,
                )
            ]

        elif bname == "ext_appointment_confirmed":
            appt = rec + timedelta(days=7)
            quote = f"Your confirmed appointment with {payee} at {place} is on {appt:%d %B %Y} at {hh}."
            body = f"{greet}\n{quote}\n{close}"
            gold_items = [
                _make_item(
                    title=f"{payee} appointment", item_type_broad="event", item_type="admin_action", life_kind="appointment",
                    due_at=f"{appt.isoformat()}T{hh}", due_date=appt.isoformat(), due_time=hh,
                    time_known=True, is_mandatory=True, evidence_quote=quote,
                )
            ]

        else:  # ext_pickup_and_noop_mix
            if i % 2 == 0:
                due = rec + timedelta(days=3)
                quote = f"Collect your parcel at {place} by {due:%d %B %Y} at {hh}."
                body = f"{greet}\n{quote}\n{close}"
                gold_items = [
                    _make_item(
                        title=f"Parcel pickup at {place}", item_type_broad="deadline", item_type="admin_action", life_kind="pickup",
                        due_at=f"{due.isoformat()}T{hh}", due_date=due.isoformat(), due_time=hh,
                        time_known=True, is_mandatory=True, evidence_quote=quote,
                    )
                ]
            else:
                body = f"{greet}\nBuilding notice #{i + 1}: routine corridor lighting inspection at {place} finished cleanly. Nothing for you to do.\n{close}"
                gold_items = []

        # Validate against live ExtractResult schema + grounding rules
        extract.ExtractResult.model_validate({"items": gold_items})
        ok, err = validate_mail_example(body, gold_items, received=rec, allowed_extra_dates=allowed_extra)
        if not ok:
            raise AssertionError(f"Generated invalid mail example #{i} ({bname}): {err}")

        parts = extract.build_extract_parts(
            text=body,
            source=f"mail:{_TRAIN_SENDERS[i % len(_TRAIN_SENDERS)]}",
            received=rec_dt,
            now=now_dt,
            tz=TZ,
            owner_kind=owner,
        )
        if not parts:
            continue
        p0 = parts[0]
        out.append(
            {
                "id": f"train_mail_ext_{i + 1:04d}",
                "expert": "mail",
                "job": "extract",
                "step": "extract",
                "builder": bname,
                "seed": seed + i * 13,
                "owner_kind": owner,
                "lang": lang,
                "messages": [
                    {"role": "system", "content": p0.system},
                    {"role": "user", "content": p0.user},
                ],
                "assistant": json.dumps({"items": gold_items}, ensure_ascii=False),
                "label": "simulated",
            }
        )
    return out


def _build_triage_examples(n: int, rng: random.Random, seed: int) -> list[dict[str, Any]]:
    """Build varied triage examples using live `triage.build_triage_messages` across 24+ distinct templates."""
    out: list[dict[str, Any]] = []
    # 24 distinct triage templates across all 3 buckets, 5 owner kinds, EN / zh-HK / yue / mixed
    triage_builders: list[tuple[str, str, str, Any]] = [
        # course_or_deadline (10)
        ("tri_bill_due", "course_or_deadline", "bill due",
         lambda p, s, pl, amt, d: (f"{p} bill ready", f"Your monthly {p} statement of HKD {amt} is due on {d}.")),
        ("tri_trial_autocharge", "course_or_deadline", "free trial about to charge",
         lambda p, s, pl, amt, d: (f"{s} trial ending", f"Your free trial of {s} ends on {d} and will charge HKD {amt} unless cancelled.")),
        ("tri_renewal_mandatory", "course_or_deadline", "mandatory renewal",
         lambda p, s, pl, amt, d: (f"Renew {s}", f"Please renew your {s} by {d} or coverage stops.")),
        ("tri_clinic_moved", "course_or_deadline", "moved appointment",
         lambda p, s, pl, amt, d: (f"Appointment rescheduled ({pl})", f"Your clinic booking at {pl} moved to {d}. Reply if unavailable.")),
        ("tri_parcel_pickup", "course_or_deadline", "parcel pickup deadline",
         lambda p, s, pl, amt, d: (f"Parcel ready at {pl}", f"Collect your parcel at {pl} before {d} to avoid return.")),
        ("tri_parent_form", "course_or_deadline", "school parent notice",
         lambda p, s, pl, amt, d: ("Field trip consent form", f"Parents must return the signed consent slip by {d}.")),
        ("tri_colleague_request", "course_or_deadline", "direct work request",
         lambda p, s, pl, amt, d: (f"Confirm {s} figures", f"Could you send me the updated {s} numbers before {d}?")),
        ("tri_cantonese_bill", "course_or_deadline", "unpaid utility bill",
         lambda p, s, pl, amt, d: (f"{p}\u96fb\u8cbb\u55ae", f"\u4f60\u500b{p}\u8cec\u55ae HKD {amt} \u8981\u55ba {d} \u524d\u4ea4\u3002")),
        ("tri_zh_renewal", "course_or_deadline", "mandatory policy renewal",
         lambda p, s, pl, amt, d: (f"{s}\u7e8c\u671f\u901a\u77e5", f"\u8acb\u65bc {d} \u524d\u5b8c\u6210{s}\u7e8c\u671f\u624b\u7e8c\u3002")),
        ("tri_exam_room_change", "course_or_deadline", "mandatory venue change",
         lambda p, s, pl, amt, d: ("Assessment venue updated", f"The mandatory assessment on {d} has been relocated to {pl}.")),
        # opportunity (7)
        ("tri_opp_grant", "opportunity", "research grant to apply",
         lambda p, s, pl, amt, d: ("Coastal Research Stipend", f"Applications open for a 6-week paid research stipend; apply by {d}.")),
        ("tri_opp_intern", "opportunity", "summer internship opening",
         lambda p, s, pl, amt, d: (f"{p} Summer Internship", f"We are hiring summer interns in data and operations; deadline {d}.")),
        ("tri_opp_exchange", "opportunity", "exchange programme",
         lambda p, s, pl, amt, d: ("Nordic Exchange Call", f"Apply for the autumn semester exchange fellowship before {d}.")),
        ("tri_opp_hackathon", "opportunity", "design competition",
         lambda p, s, pl, amt, d: ("Civic Transit Hackathon", f"Form a team and pitch transit tools at {pl}; prizes up to HKD {amt * 10}.")),
        ("tri_opp_scholarship", "opportunity", "merit scholarship",
         lambda p, s, pl, amt, d: ("Pacific Merit Award", f"Eligible applicants may submit transcripts for the merit scholarship by {d}.")),
        ("tri_opp_zh_comp", "opportunity", "competition opportunity",
         lambda p, s, pl, amt, d: ("\u5275\u65b0\u5275\u696d\u6bd4\u8cfd\u5831\u540d", f"\u6b61\u8fce\u7d44\u968a\u53c3\u52a0\u5275\u65b0\u6bd4\u8cfd\uff0c\u622a\u6b62\u65e5\u671f\u70ba {d}\u3002")),
        ("tri_opp_fellowship", "opportunity", "community fellowship",
         lambda p, s, pl, amt, d: ("Green Design Fellowship", f"Apply for our funded prototyping fellowship at {pl} by {d}.")),
        # promo_or_fyi (7)
        ("tri_promo_sale", "promo_or_fyi", "dated sales advert",
         lambda p, s, pl, amt, d: (f"Flash sale ends {d}", f"Save 35% on all coffee gear at {p} until {d}, last chance!")),
        ("tri_promo_paid_receipt", "promo_or_fyi", "already-paid receipt",
         lambda p, s, pl, amt, d: (f"Auto-pay receipt: {p}", f"Your {p} bill of HKD {amt} was auto-paid on {d}. No action needed.")),
        ("tri_promo_newsletter", "promo_or_fyi", "dated newsletter",
         lambda p, s, pl, amt, d: ("Monthly Harbour Digest", f"Upcoming community talks on {d} at {pl}. All are welcome, no RSVP needed.")),
        ("tri_promo_seminar", "promo_or_fyi", "optional guest seminar",
         lambda p, s, pl, amt, d: ("Open Design Talk", f"Join us at {pl} on {d} for an optional seminar on urban sketching. RSVP if interested.")),
        ("tri_promo_survey", "promo_or_fyi", "optional feedback survey",
         lambda p, s, pl, amt, d: (f"{p} satisfaction survey", f"Share your thoughts on {p} for a chance to win a coupon before {d}.")),
        ("tri_promo_zh_edm", "promo_or_fyi", "promotional EDM",
         lambda p, s, pl, amt, d: ("\u5468\u672b\u66f8\u5c55\u512a\u60e0", f"{pl}\u8209\u884c\u5468\u672b\u66f8\u5c55\u5168\u5834\u516b\u6298\uff0c\u6b61\u8fce\u53c3\u89c0\u3002")),
        ("tri_promo_fyi_digest", "promo_or_fyi", "general news fyi",
         lambda p, s, pl, amt, d: ("Scenic Ferry Routes", "Top five quiet ferry walks to enjoy this weekend with friends.")),
    ]

    base = date(2027, 7, 1)
    for i in range(n):
        bname, bucket, reason, fn = triage_builders[i % len(triage_builders)]
        owner = OWNER_KINDS[i % len(OWNER_KINDS)]
        payee = _TRAIN_PAYEES[(i * 3) % len(_TRAIN_PAYEES)]
        svc = _TRAIN_SERVICES[(i * 5) % len(_TRAIN_SERVICES)]
        place = _TRAIN_PLACES[(i * 7) % len(_TRAIN_PLACES)]
        sender = _TRAIN_SENDERS[i % len(_TRAIN_SENDERS)]
        amt = 190 + (i % 30) * 23
        d_str = (base + timedelta(days=(i * 4) % 90)).strftime("%d %B %Y")
        subj, body = fn(payee, svc, place, amt, d_str)
        interests = Interests(keep=["robotics"] if i % 4 == 0 else [], skip=["fashion"] if i % 5 == 0 else [])
        ((sys_msg, user_msg),) = triage.build_triage_messages(
            sender=sender,
            title=subj,
            body=body,
            interests=interests,
            profile={"major": "Industrial Design"} if owner == "student" else {},
            owner_kind=owner,
        )
        ans = triage.TriageDecision(bucket=bucket, reason=reason).model_dump()
        out.append(
            {
                "id": f"train_mail_tri_{i + 1:04d}",
                "expert": "mail",
                "job": "triage",
                "step": "triage",
                "builder": bname,
                "seed": seed + 30000 + i * 19,
                "owner_kind": owner,
                "messages": [
                    {"role": "system", "content": sys_msg},
                    {"role": "user", "content": user_msg},
                ],
                "assistant": json.dumps(ans, ensure_ascii=False),
                "label": "simulated",
            }
        )
    return out


def _build_eligibility_examples(n: int, rng: random.Random, seed: int) -> list[dict[str, Any]]:
    """Build varied eligibility examples using live `eligibility.build_eligibility_messages` across 16+ profiles/pages."""
    out: list[dict[str, Any]] = []
    profiles = (
        {"degree_level": "undergraduate", "year": "3", "programme": "BEng Mechanical Engineering", "department": "Engineering", "gpa": "3.52", "residency": "Hong Kong permanent resident", "full_time": "yes", "age": "21"},
        {"degree_level": "undergraduate", "year": "2", "programme": "BSc Data Science", "department": "Computing", "gpa": "3.18", "residency": "Non-local student", "full_time": "yes", "age": "20"},
        {"degree_level": "postgraduate", "year": "1", "programme": "MSc Urban Planning", "department": "Architecture", "gpa": "3.74", "residency": "Hong Kong permanent resident", "full_time": "yes", "age": "24"},
        {"degree_level": "undergraduate", "year": "4", "programme": "BA Interactive Design", "department": "Design", "gpa": "3.41", "residency": "Hong Kong permanent resident", "full_time": "part-time", "age": "23"},
        {"degree_level": "undergraduate", "year": "1", "programme": "BBA Finance", "department": "Business", "gpa": "3.65", "residency": "Hong Kong permanent resident", "full_time": "yes", "age": "19"},
        {"degree_level": "postgraduate", "year": "2", "programme": "MPhil Biomedical Science", "department": "Health Sciences", "gpa": "3.82", "residency": "Non-local student", "full_time": "yes", "age": "25"},
    )
    awards = (
        "Pacific Innovation Fellowship", "Harbour Engineering Bursary", "Metro Design Exchange Grant",
        "GreenTech Prototyping Award", "EastBay Sustainability Scholarship", "Civic Data Research Fund",
        "Asia-Pacific Mobility Stipend", "Northern Star Leadership Grant",
    )

    for i in range(n):
        prof = profiles[i % len(profiles)]
        award = awards[(i * 3) % len(awards)]
        mode = i % 4
        bname = f"elig_case_{mode}_{i % len(profiles)}"

        if mode == 0:
            # GPA threshold (met or not_met) + full_time
            min_gpa = 3.3 if (i // 4) % 2 == 0 else 3.7
            q1 = f"Applicants must hold a cumulative GPA of at least {min_gpa}."
            q2 = "Must be enrolled as a full-time student."
            page = f"{award}\nCriteria:\n- {q1}\n- {q2}\nSubmit official transcript."
            s1 = "met" if float(prof["gpa"]) >= min_gpa else "not_met"
            s2 = "met" if prof["full_time"] == "yes" else "not_met"
            overall = "eligible" if (s1 == "met" and s2 == "met") else "not_eligible"
            crits = [
                eligibility.Criterion(text=f"GPA at least {min_gpa}", quote=q1, status=s1, profile_field="gpa"),
                eligibility.Criterion(text="Full-time enrolment", quote=q2, status=s2, profile_field="full_time"),
            ]
            proof = ["transcript"]
        elif mode == 1:
            # Degree level + residency
            req_deg = "undergraduate" if (i // 4) % 2 == 0 else "postgraduate"
            q1 = f"Open strictly to {req_deg} students."
            q2 = "Applicants must be Hong Kong permanent residents."
            page = f"{award}\nEligibility:\n- {q1}\n- {q2}\nProvide HKID copy and student card."
            s1 = "met" if prof["degree_level"] == req_deg else "not_met"
            s2 = "met" if "permanent resident" in prof["residency"].lower() else "not_met"
            overall = "eligible" if (s1 == "met" and s2 == "met") else "not_eligible"
            crits = [
                eligibility.Criterion(text=f"{req_deg.title()} student", quote=q1, status=s1, profile_field="degree_level"),
                eligibility.Criterion(text="Hong Kong permanent resident", quote=q2, status=s2, profile_field="residency"),
            ]
            proof = ["HKID copy", "student card"]
        elif mode == 2:
            # Year of study + unknown external requirement -> maybe or not_eligible
            min_yr = 2 if (i // 4) % 2 == 0 else 3
            q1 = f"Must be in Year {min_yr} or above."
            q2 = "Requires a reference letter from an external industry mentor."
            page = f"{award}\nRequirements:\n- {q1}\n- {q2}\nUpload CV and reference letter."
            s1 = "met" if int(prof["year"]) >= min_yr else "not_met"
            s2 = "unknown"
            overall = "not_eligible" if s1 == "not_met" else "unclear"
            crits = [
                eligibility.Criterion(text=f"Year {min_yr} or above", quote=q1, status=s1, profile_field="year"),
                eligibility.Criterion(text="External industry mentor reference", quote=q2, status=s2, profile_field=""),
            ]
            proof = ["CV", "reference letter"]
        else:
            # Age limit + department match
            max_age = 22 if (i // 4) % 2 == 0 else 26
            q1 = f"Applicants must be aged {max_age} or below."
            q2 = f"Open to students in {prof['department']}."
            page = f"{award}\nEligibility Rules:\n- {q1}\n- {q2}\nSubmit portfolio."
            s1 = "met" if int(prof["age"]) <= max_age else "not_met"
            s2 = "met"
            overall = "eligible" if s1 == "met" else "not_eligible"
            crits = [
                eligibility.Criterion(text=f"Aged {max_age} or below", quote=q1, status=s1, profile_field="age"),
                eligibility.Criterion(text=f"Enrolled in {prof['department']}", quote=q2, status=s2, profile_field="department"),
            ]
            proof = ["portfolio"]

        sys_msg, user_msg, _canary = eligibility.build_eligibility_messages(
            profile=prof,
            page_text=page,
            source=f"web:synth-grants.example/{bname}-{i + 1}",
        )
        ans = eligibility.EligibilityResult(
            criteria=crits,
            overall=overall,
            missing_proof=proof,
            suspicious=False,
        )
        out.append(
            {
                "id": f"train_mail_elig_{i + 1:04d}",
                "expert": "mail",
                "job": "eligibility",
                "step": "eligibility",
                "builder": bname,
                "seed": seed + 60000 + i * 23,
                "owner_kind": "student",
                "messages": [
                    {"role": "system", "content": sys_msg},
                    {"role": "user", "content": user_msg},
                ],
                "assistant": eligibility.canonical_json(ans),
                "label": "simulated",
            }
        )
    return out


def build_mail_examples(*, count: int = MAIL_MAX_EXAMPLES, seed: int = 20261229) -> list[dict[str, Any]]:
    """Build <=3,000 `mail` training examples (~75% extract, ~15% triage, ~10% eligibility)."""
    rng = random.Random(seed)
    n_total = min(count, MAIL_MAX_EXAMPLES)
    n_triage = max(1, int(round(n_total * 0.15)))
    n_elig = max(1, int(round(n_total * 0.10)))
    n_extract = max(1, n_total - n_triage - n_elig)
    return (
        _build_extract_examples(n_extract, rng, seed)
        + _build_triage_examples(n_triage, rng, seed)
        + _build_eligibility_examples(n_elig, rng, seed)
    )[:n_total]
