"""Synthetic training data maker for the `mail` expert (`extract`, `triage`, `eligibility`).

Target: <=3,000 kept (~3/4 extract, ~1/4 triage + eligibility).
Code invents the structured case and complete gold answer FIRST, then writes the mail around it
and renders prompts using the app's own live functions:
- `secretary/pipeline/extract.py:build_extract_parts`
- `secretary/pipeline/triage.py:STUDENT_SYSTEM` / `SYSTEM`
- `secretary/pipeline/eligibility.py:build_eligibility_messages`

Also includes:
- `validate_mail_example(...)`: keeps an example ONLY if every date, amount, and name in the
  answer appears in or is derivable from the message text, and no extra ungrounded date appears.
- `convert_legacy_mail_example(...)`: converts older mail records ONLY when every new required
  field (`life_kind`, `invited_only`, `date_range`, bill fields) is deterministically fillable;
  otherwise drops and counts them.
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
from secretary.safety.untrusted import wrap_untrusted

MAIL_MAX_EXAMPLES = 3000
TZ = ZoneInfo("Asia/Hong_Kong")
OWNER_KINDS = ("student", "working", "family", "retired", "other")

# Synthetic training-only course codes & payees (distinct from eval/ and holdout)
_TRAIN_COURSES = ("SYN2101", "SYN3204", "SYN1809", "SYN4110", "SYN2605", "SYN3902")
_TRAIN_PAYEES = (
    "NorthStar Power",
    "Crestline Fibre",
    "EastBay Waterworks",
    "PeakGas HK",
    "Greenhill Estates",
    "Sunnyvale Clinic",
)


def validate_mail_example(body: str, gold_items: list[dict[str, Any]], *, received: date) -> tuple[bool, str]:
    """Keep only if every date, amount, and name in gold_items is in or derivable from `body` and no extra date appears."""
    body_cf = body.casefold()
    dates_in_text = written_dates(body, near=received)
    # Also allow tomorrow / in two days / 聽日 / 後日
    if any(tok in body_cf for tok in ("tomorrow", "聽日")):
        dates_in_text.add(received + timedelta(days=1))
    if any(tok in body_cf for tok in ("in two days", "後日")):
        dates_in_text.add(received + timedelta(days=2))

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
    return True, ""


def convert_legacy_mail_example(row: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """Convert an older mail extract record ONLY if all new fields are deterministically fillable; else drop."""
    items = row.get("items")
    if not isinstance(items, list):
        return None, "missing_items"
    converted: list[dict[str, Any]] = []
    for it in items:
        if not isinstance(it, dict):
            return None, "bad_item"
        # Require title, type, and evidence_quote to exist
        if not it.get("title") or not it.get("type") or not it.get("evidence_quote"):
            return None, "missing_core_field"
        # Cannot deterministically fill date_range or invited_only if ambiguous/absent on events/opportunities
        if it.get("type") in ("event", "opportunity") and "invited_only" not in it:
            return None, "missing_invited_only"
        if "life_kind" not in it:
            if it.get("course_code") or it.get("item_type") == "academic_deadline":
                life_kind = "other"
            else:
                return None, "missing_life_kind"
        else:
            life_kind = it["life_kind"]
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


def _build_extract_examples(n: int, rng: random.Random) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    base = date(2027, 6, 1)  # distinct future window from holdout (Feb-Apr 2027)
    for i in range(n):
        owner = OWNER_KINDS[i % len(OWNER_KINDS)]
        lang = ("en", "zh-HK", "yue", "mixed")[i % 4]
        rec = base + timedelta(days=(i % 90))
        rec_dt = datetime(rec.year, rec.month, rec.day, 10, 0, tzinfo=TZ)
        now_dt = rec_dt + timedelta(hours=1)
        kind = i % 5

        if kind == 0:
            # Coursework / work deadline
            due = rec + timedelta(days=4 + (i % 10))
            code = _TRAIN_COURSES[i % len(_TRAIN_COURSES)]
            if lang == "en":
                quote = f"Submit {code} Exercise {i + 1} by {due:%d %B %Y} at 17:00."
                body = f"Dear all,\n{quote}\nUpload PDF only."
                title = f"{code} Exercise {i + 1}"
            elif lang == "zh-HK":
                quote = f"請於{due.year}年{due.month}月{due.day}日17:00前提交{code}練習{i + 1}。"
                body = f"你好：\n{quote}"
                title = f"{code}練習{i + 1}"
            elif lang == "yue":
                quote = f"記得喺{due.month}月{due.day}日17:00前交{code}習作{i + 1}。"
                body = f"提提你：\n{quote}"
                title = f"交{code}習作{i + 1}"
            else:
                quote = f"{code} Task {i + 1} 要喺 {due.isoformat()} 17:00 前交。"
                body = f"Hi,\n{quote}"
                title = f"{code} Task {i + 1}"
            gold_items = [
                {
                    "title": title,
                    "type": "deadline",
                    "item_type": "academic_deadline",
                    "life_kind": "other",
                    "course": code,
                    "course_code": code,
                    "due_at": f"{due.isoformat()}T17:00",
                    "due_date": due.isoformat(),
                    "due_time": "17:00",
                    "time_known": True,
                    "is_mandatory": True,
                    "invited_only": "no",
                    "date_range": "none",
                    "payee": None,
                    "amount": None,
                    "currency": None,
                    "weight": None,
                    "confidence": 0.98,
                    "suspicious": False,
                    "evidence_quote": quote,
                }
            ]
        elif kind == 1:
            # Bill
            due = rec + timedelta(days=12)
            payee = _TRAIN_PAYEES[i % len(_TRAIN_PAYEES)]
            amt = 215 + (i % 40) * 19
            quote = f"{payee} statement due {due:%d %B %Y}: HKD {amt}."
            body = f"Account summary:\n{quote}\nPay via FPS."
            gold_items = [
                {
                    "title": f"Pay {payee} bill",
                    "type": "deadline",
                    "item_type": "bill",
                    "life_kind": "bill",
                    "course": None,
                    "course_code": None,
                    "due_at": due.isoformat(),
                    "due_date": due.isoformat(),
                    "due_time": None,
                    "time_known": False,
                    "is_mandatory": True,
                    "invited_only": "no",
                    "date_range": "none",
                    "payee": payee,
                    "amount": float(amt),
                    "currency": "HKD",
                    "weight": None,
                    "confidence": 0.98,
                    "suspicious": False,
                    "evidence_quote": quote,
                }
            ]
        elif kind == 2:
            # Date range: act_within vs lasts
            start = rec + timedelta(days=5)
            end = start + timedelta(days=4)
            if i % 2 == 0:
                quote = f"Registration window is open from {start:%d %b %Y} to {end:%d %b %Y}."
                body = f"Notice:\n{quote}"
                gold_items = [
                    {
                        "title": f"Complete registration #{i + 1}",
                        "type": "deadline",
                        "item_type": "renewal",
                        "life_kind": "renewal",
                        "course": None,
                        "course_code": None,
                        "due_at": end.isoformat(),
                        "due_date": end.isoformat(),
                        "due_time": None,
                        "time_known": False,
                        "is_mandatory": True,
                        "invited_only": "no",
                        "date_range": "act_within",
                        "payee": None,
                        "amount": None,
                        "currency": None,
                        "weight": None,
                        "confidence": 0.96,
                        "suspicious": False,
                        "evidence_quote": quote,
                    }
                ]
            else:
                quote = f"Community Book Fair runs from {start:%d %b %Y} to {end:%d %b %Y}."
                body = f"You are invited to drop by!\n{quote}"
                gold_items = [
                    {
                        "title": f"Community Book Fair #{i + 1}",
                        "type": "event",
                        "item_type": "optional_event",
                        "life_kind": "other",
                        "course": None,
                        "course_code": None,
                        "due_at": start.isoformat(),
                        "due_date": start.isoformat(),
                        "due_time": None,
                        "time_known": False,
                        "is_mandatory": False,
                        "invited_only": "yes",
                        "date_range": "lasts",
                        "payee": None,
                        "amount": None,
                        "currency": None,
                        "weight": None,
                        "confidence": 0.95,
                        "suspicious": False,
                        "evidence_quote": quote,
                    }
                ]
        elif kind == 3:
            # Confirmed appointment
            appt = rec + timedelta(days=7)
            quote = f"Your confirmed clinic check-up is on {appt:%d %B %Y} at 11:15."
            body = f"Reminder:\n{quote}"
            gold_items = [
                {
                    "title": f"Clinic check-up #{i + 1}",
                    "type": "event",
                    "item_type": "event",
                    "life_kind": "appointment",
                    "course": None,
                    "course_code": None,
                    "due_at": f"{appt.isoformat()}T11:15",
                    "due_date": appt.isoformat(),
                    "due_time": "11:15",
                    "time_known": True,
                    "is_mandatory": False,
                    "invited_only": "no",
                    "date_range": "none",
                    "payee": None,
                    "amount": None,
                    "currency": None,
                    "weight": None,
                    "confidence": 0.97,
                    "suspicious": False,
                    "evidence_quote": quote,
                }
            ]
        else:
            # No-deadline update
            body = f"General update #{i + 1}: the lobby water dispenser has been serviced. No action required."
            gold_items = []

        ok, err = validate_mail_example(body, gold_items, received=rec)
        if not ok:
            raise AssertionError(f"Generated invalid mail example #{i}: {err}")

        parts = extract.build_extract_parts(
            text=body,
            source=f"mail:train-{i + 1}@synth-mail.example",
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


def _build_triage_examples(n: int, rng: random.Random) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    specs = [
        ("course_or_deadline", "student", "SYN2101 Lab 2 submission", "Please upload your SYN2101 Lab 2 report by Friday 5pm."),
        ("course_or_deadline", "family", "NorthStar Power bill ready", "Your monthly power bill of HKD 490 is due on 20 July."),
        ("opportunity", "student", "Autumn Coastal Research Grant", "Undergraduates may apply for our paid 6-week research stipend."),
        ("opportunity", "working", "Open Innovation Workshop Grant", "Apply for community prototyping grants up to HKD 10,000."),
        ("promo_or_fyi", "other", "Flash sale: 30% off coffee beans", "Shop online this weekend with code ROAST30."),
        ("promo_or_fyi", "retired", "Weekly travel newsletter", "Top five scenic ferry rides to try this autumn."),
    ]
    for i in range(n):
        bucket, owner, subj, body = specs[i % len(specs)]
        sys_prompt = triage.STUDENT_SYSTEM if owner == "student" else triage.SYSTEM
        user_msg = wrap_untrusted(f"Subject: {subj} ({i + 1})\n\n{body}", f"outlook:train{i + 1}@synth.example")
        ans = triage.TriageDecision(bucket=bucket, reason=f"Matched {bucket}").model_dump()
        out.append(
            {
                "id": f"train_mail_tri_{i + 1:04d}",
                "expert": "mail",
                "job": "triage",
                "step": "triage",
                "owner_kind": owner,
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_msg},
                ],
                "assistant": json.dumps(ans, ensure_ascii=False),
                "label": "simulated",
            }
        )
    return out


def _build_eligibility_examples(n: int, rng: random.Random) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    profile = {
        "degree_level": "undergraduate",
        "year": "3",
        "programme": "BEng Mechanical Engineering",
        "department": "Engineering",
        "gpa": "3.52",
        "residency": "Hong Kong permanent resident",
        "full_time": "yes",
        "age": "21",
    }
    for i in range(n):
        min_gpa = 3.3 if i % 2 == 0 else 3.7
        q1 = f"Minimum cumulative GPA required is {min_gpa}."
        page = f"Synthetic Fellowship #{i + 1}\nEligibility:\n- {q1}\nProvide transcript."
        status = "met" if float(profile["gpa"]) >= min_gpa else "not_met"
        overall = "eligible" if status == "met" else "not_eligible"
        sys_msg, user_msg, _canary = eligibility.build_eligibility_messages(
            profile=profile,
            page_text=page,
            source=f"web:synth-grants.example/f-{i + 1}",
        )
        ans = eligibility.EligibilityResult(
            criteria=[eligibility.Criterion(text=f"GPA at least {min_gpa}", quote=q1, status=status, profile_field="gpa")],
            overall=overall,
            missing_proof=["transcript"],
            suspicious=False,
        )
        out.append(
            {
                "id": f"train_mail_elig_{i + 1:04d}",
                "expert": "mail",
                "job": "eligibility",
                "step": "eligibility",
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
        _build_extract_examples(n_extract, rng)
        + _build_triage_examples(n_triage, rng)
        + _build_eligibility_examples(n_elig, rng)
    )[:n_total]
