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
    """Build diverse extract examples focusing on easy-to-misread date/action cases and no-deadline mails."""
    out: list[dict[str, Any]] = []
    base = date(2027, 6, 1)  # distinct future window from holdout (Feb-Apr 2027)
    # 18 distinct extract builders, ~1/3 explicitly no-deadline (posted/class/event/paid/fyi dates)
    builders = (
        "ext_course_deadline",
        "ext_posted_only_noop",
        "ext_class_date_noop",
        "ext_event_fyi_noop",
        "ext_posted_plus_deadline",
        "ext_moved_deadline",
        "ext_range_act_within",
        "ext_range_lasts_optional",
        "ext_relative_date",
        "ext_two_dates_same_mail",
        "ext_bill_unpaid",
        "ext_bill_already_paid_noop",
        "ext_renewal_mandatory",
        "ext_appointment_confirmed",
        "ext_pickup_deadline",
        "ext_routine_notice_noop",
        "ext_minutes_recap_noop",
        "ext_cancelled_event_noop",
    )

    for i in range(n):
        bname = builders[i % len(builders)]
        v = (i // len(builders)) % 4  # 4 distinct phrasing variants per builder x 4 languages
        owner = OWNER_KINDS[i % len(OWNER_KINDS)]
        lang = ("en", "zh-HK", "yue", "mixed")[(i // len(builders) + i) % 4]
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
        sender = _TRAIN_SENDERS[i % len(_TRAIN_SENDERS)]
        case_summary = ""

        if bname == "ext_course_deadline":
            due = rec + timedelta(days=4 + (i % 10))
            if lang == "en":
                templates = (
                    (f"Submit {code} {itm_name} by {due:%d %B %Y} at {hh}.", "Upload PDF only."),
                    (f"Please hand in your {code} {itm_name} before {due:%d %b %Y} {hh}.", "Late files lose marks."),
                    (f"Final submission for {code} {itm_name} closes on {due:%d %B %Y} at {hh}.", "Check your group list."),
                    (f"Turn in {code} {itm_name} no later than {due:%d %B %Y} ({hh}).", "Portal closes automatically."),
                )
                quote, extra_line = templates[v]
                body = f"{greet}\n{quote}\n{extra_line}\n{close}"
                title = f"{code} {itm_name}"
            elif lang == "zh-HK":
                templates = (
                    f"請於{due.year}年{due.month}月{due.day}日{hh}前提交{code} {itm_name}。",
                    f"{code} {itm_name}的最後遞交時間為{due.year}年{due.month}月{due.day}日 {hh}。",
                    f"各位同學，請在{due.year}年{due.month}月{due.day}日{hh}之前上載{code} {itm_name}。",
                    f"提醒：{code} {itm_name}須於{due.year}年{due.month}月{due.day}日 {hh} 截收。",
                )
                quote = templates[v]
                body = f"你好：\n{quote}\n{close}"
                title = f"{code} {itm_name}"
            elif lang == "yue":
                templates = (
                    f"記得喺{due.year}年{due.month}月{due.day}日{hh}前交{code} {itm_name}。",
                    f"{code} 份 {itm_name} 要喺{due.year}年{due.month}月{due.day}日 {hh} 之前 upload。",
                    f"唔好唔記得 {due.year}年{due.month}月{due.day}日{hh} 截數交 {code} {itm_name}。",
                    f"提提你，{code} {itm_name} 最後期限係{due.year}年{due.month}月{due.day}日 {hh}。",
                )
                quote = templates[v]
                body = f"提提你：\n{quote}"
                title = f"交{code} {itm_name}"
            else:
                templates = (
                    f"{code} {itm_name} 要喺 {due.isoformat()} {hh} 前交。",
                    f"Reminder: {code} {itm_name} 截止係 {due:%d %b %Y} {hh}。",
                    f"Please upload {code} {itm_name}，限期 {due.isoformat()} {hh}。",
                    f"{code} {itm_name} 最後遞交：{due:%d %B %Y} at {hh}。",
                )
                quote = templates[v]
                body = f"{greet}\n{quote}"
                title = f"{code} {itm_name}"
            gold_items = [
                _make_item(
                    title=title, item_type_broad="deadline", item_type="academic_deadline", life_kind="none",
                    course=code, course_code=code, due_at=f"{due.isoformat()}T{hh}",
                    due_date=due.isoformat(), due_time=hh, time_known=True, is_mandatory=True,
                    evidence_quote=quote,
                )
            ]
            case_summary = f"Mandatory course deadline for {code} {itm_name} due {due.isoformat()} at {hh}."

        elif bname == "ext_posted_only_noop":
            posted = rec - timedelta(days=1 + (v % 3))
            allowed_extra.add(posted)
            if lang == "en":
                variants = (
                    f"Lecture slides for {code} were posted on {posted:%d %B %Y}. For reference only; no submission is needed.",
                    f"Updated reading list for {code} uploaded on {posted:%d %b %Y} at {place}. Nothing to hand in.",
                    f"Note: {code} sample answers were published on {posted:%d %B %Y}. No action required.",
                    f"Course handbook for {code} went live on {posted:%d %b %Y}. You do not need to reply or submit anything.",
                )
                body = f"{greet}\n{variants[v]}\n{close}"
            elif lang == "zh-HK":
                variants = (
                    f"{code}講義已於{posted.year}年{posted.month}月{posted.day}日上載，僅供參考，毋須遞交功課。",
                    f"通告：{code}參考資料已於{posted.year}年{posted.month}月{posted.day}日發布，無需採取任何行動。",
                    f"{code}溫習筆記在{posted.year}年{posted.month}月{posted.day}日已張貼於平台，不設提交要求。",
                    f"本課程{code}於{posted.year}年{posted.month}月{posted.day}日更新了教材，同學毋須回覆。",
                )
                body = f"各位好：\n{variants[v]}\n{close}"
            elif lang == "yue":
                variants = (
                    f"{code} 份 notes 已經喺{posted.year}年{posted.month}月{posted.day}日放咗上網，睇下就得，唔使交任何嘢。",
                    f"講聲你知，{code} 講義 {posted.year}年{posted.month}月{posted.day}日 post 咗出嚟，冇功課要交。",
                    f"{code} 練習題答案喺{posted.year}年{posted.month}月{posted.day}日出咗，參考用，唔使覆。",
                    f"溫書資料（{code}）{posted.year}年{posted.month}月{posted.day}日已上載，冇 deadline。",
                )
                body = f"通知：\n{variants[v]}"
            else:
                variants = (
                    f"{code} slides posted on {posted:%d %b %Y}，純參考，唔使交嘢。",
                    f"FYI: {code} notes uploaded {posted.isoformat()}，no submission needed。",
                    f"{code} 教材已於 {posted:%d %B %Y} 發布，nothing to submit。",
                    f"Updated {code} handout posted {posted.isoformat()}，毋須回覆或遞交。",
                )
                body = f"{greet}\n{variants[v]}"
            gold_items = []
            case_summary = f"No deadline: {code} material posted on {posted.isoformat()}, reference only."

        elif bname == "ext_class_date_noop":
            class_d = rec + timedelta(days=2 + (v % 5))
            allowed_extra.add(class_d)
            if lang == "en":
                variants = (
                    f"Regular {code} lecture meets as usual on {class_d:%d %B %Y} at {place}. No homework is due.",
                    f"Reminder of our normal {code} tutorial session on {class_d:%d %b %Y} in {place}. Nothing to prepare.",
                    f"Guest speaker will join the {code} class on {class_d:%d %B %Y} at {place}. Attendance is part of normal class, no submission.",
                    f"The {code} studio session on {class_d:%d %b %Y} will cover chapter 5 in {place}. No assignment due.",
                )
                body = f"{greet}\n{variants[v]}\n{close}"
            elif lang == "zh-HK":
                variants = (
                    f"{code}常規課堂將於{class_d.year}年{class_d.month}月{class_d.day}日在{place}如常上課，並無功課截止。",
                    f"提醒：{code}導修課於{class_d.year}年{class_d.month}月{class_d.day}日照常舉行，地點{place}，毋須交件。",
                    f"{class_d.year}年{class_d.month}月{class_d.day}日之{code}課堂將講解新章節，無需提交報告。",
                    f"{code}小組討論課如期於{class_d.year}年{class_d.month}月{class_d.day}日在{place}進行，無截止項目。",
                )
                body = f"你好：\n{variants[v]}\n{close}"
            elif lang == "yue":
                variants = (
                    f"{code} 堂課喺{class_d.year}年{class_d.month}月{class_d.day}日照常喺{place}上，冇功課要交。",
                    f"下堂 {code} tutorial 係{class_d.year}年{class_d.month}月{class_d.day}日，去{place}上堂就得，唔使交任何報告。",
                    f"{class_d.year}年{class_d.month}月{class_d.day}日 {code} 講新課題，純上堂，冇嘢要 submit。",
                    f"提下大家 {code} {class_d.year}年{class_d.month}月{class_d.day}日如常上堂，地點係{place}。",
                )
                body = f"各位：\n{variants[v]}"
            else:
                variants = (
                    f"{code} normal lecture on {class_d:%d %b %Y} at {place}，冇功課交。",
                    f"{code} 導修課照常喺 {class_d.isoformat()} 上堂，no assignment due。",
                    f"Class info: {code} on {class_d:%d %B %Y} ({place})，純上課通知。",
                    f"{code} tutorial {class_d.isoformat()} at {place}，無需遞交任何文件。",
                )
                body = f"{greet}\n{variants[v]}"
            gold_items = []
            case_summary = f"No deadline: routine {code} class session on {class_d.isoformat()} at {place}."

        elif bname == "ext_event_fyi_noop":
            ev_d = rec + timedelta(days=5 + (v % 8))
            allowed_extra.add(ev_d)
            if lang == "en":
                variants = (
                    f"Community book swap takes place on {ev_d:%d %B %Y} at {place}. Drop in if you happen to be nearby; no RSVP needed.",
                    f"Campus jazz afternoon on {ev_d:%d %b %Y} in {place}. Open lawn seating, no registration required.",
                    f"Monthly coffee chat at {place} on {ev_d:%d %B %Y}. Purely casual FYI, nothing required.",
                    f"Neighbourhood photo display opens at {place} on {ev_d:%d %b %Y}. Feel free to pass by anytime.",
                )
                body = f"{greet}\n{variants[v]}\n{close}"
            elif lang == "zh-HK":
                variants = (
                    f"社區漂書活動將於{ev_d.year}年{ev_d.month}月{ev_d.day}日在{place}舉行，自由參加，毋須報名。",
                    f"資訊分享：{place}將於{ev_d.year}年{ev_d.month}月{ev_d.day}日舉辦午間音樂會，無需登記。",
                    f"輕鬆茶聚定於{ev_d.year}年{ev_d.month}月{ev_d.day}日假{place}進行，純屬通知，不必回覆。",
                    f"{place}於{ev_d.year}年{ev_d.month}月{ev_d.day}日設有攝影展覽，歡迎順道參觀。",
                )
                body = f"你好：\n{variants[v]}\n{close}"
            elif lang == "yue":
                variants = (
                    f"{ev_d.year}年{ev_d.month}月{ev_d.day}日喺{place}有個免費換書會，得閒先去，唔使報名。",
                    f"分享下：{place} {ev_d.year}年{ev_d.month}月{ev_d.day}日有音樂表演，自由入場，唔使覆。",
                    f"{ev_d.year}年{ev_d.month}月{ev_d.day}日 {place} 有街坊咖啡聚會，純 FYI 冇嘢要做。",
                    f"路過可以睇下：{ev_d.year}年{ev_d.month}月{ev_d.day}日 {place} 有相展，唔使登記。",
                )
                body = f"資訊：\n{variants[v]}"
            else:
                variants = (
                    f"FYI: {place} coffee chat on {ev_d:%d %b %Y}，自由參加唔使 RSVP。",
                    f"Open lawn music on {ev_d.isoformat()} at {place}，純資訊分享。",
                    f"{place} 攝影展 {ev_d:%d %B %Y} 開幕，drop in anytime，no action needed。",
                    f"Casual book swap ({ev_d.isoformat()}) at {place}，毋須報名或回覆。",
                )
                body = f"{greet}\n{variants[v]}"
            gold_items = []
            case_summary = f"No deadline: casual FYI event on {ev_d.isoformat()} at {place}, no action needed."

        elif bname == "ext_posted_plus_deadline":
            posted = rec - timedelta(days=1)
            due = rec + timedelta(days=6 + (i % 7))
            allowed_extra.add(posted)
            if lang == "en":
                variants = (
                    f"Posted {posted:%d %b %Y}: submit {code} {itm_name} by {due:%d %B %Y} at {hh}.",
                    f"Published on {posted:%d %B %Y}. Please upload {code} {itm_name} before {due:%d %b %Y} {hh}.",
                    f"Brief released {posted:%d %b %Y}; your {code} {itm_name} is due on {due:%d %B %Y} at {hh}.",
                    f"Notice dated {posted:%d %B %Y}: turn in {code} {itm_name} by {due:%d %b %Y} ({hh}).",
                )
                quote = variants[v]
                body = f"{greet}\n{quote}\n{close}"
            elif lang == "zh-HK":
                variants = (
                    f"於{posted.year}年{posted.month}月{posted.day}日發布：請於{due.year}年{due.month}月{due.day}日{hh}前遞交{code} {itm_name}。",
                    f"張貼日期：{posted.year}年{posted.month}月{posted.day}日。{code} {itm_name}須於{due.year}年{due.month}月{due.day}日 {hh} 前提交。",
                    f"題目已於{posted.year}年{posted.month}月{posted.day}日公布，請在{due.year}年{due.month}月{due.day}日{hh}前交回{code} {itm_name}。",
                    f"{posted.year}年{posted.month}月{posted.day}日通告：{code} {itm_name}截止時間為{due.year}年{due.month}月{due.day}日{hh}。",
                )
                quote = variants[v]
                body = f"你好：\n{quote}\n{close}"
            elif lang == "yue":
                variants = (
                    f"{posted.year}年{posted.month}月{posted.day}日出咗題目：{code} {itm_name} 要喺{due.year}年{due.month}月{due.day}日{hh}前交。",
                    f"份功課 {posted.year}年{posted.month}月{posted.day}日 post 咗，記得{due.year}年{due.month}月{due.day}日 {hh} 前交 {code} {itm_name}。",
                    f"張貼日期係{posted.year}年{posted.month}月{posted.day}日，而 {code} {itm_name} 截數係{due.year}年{due.month}月{due.day}日{hh}。",
                    f"{posted.year}年{posted.month}月{posted.day}日發布嘅 {code} {itm_name}，死線係{due.year}年{due.month}月{due.day}日 {hh}。",
                )
                quote = variants[v]
                body = f"通知：\n{quote}"
            else:
                variants = (
                    f"Posted {posted:%d %b %Y}：{code} {itm_name} deadline 係 {due.isoformat()} {hh}。",
                    f"已於 {posted.isoformat()} 上載題目，submit {code} {itm_name} by {due:%d %B %Y} at {hh}。",
                    f"Notice ({posted:%d %b %Y}): 請喺 {due.isoformat()} {hh} 前交 {code} {itm_name}。",
                    f"Released {posted.isoformat()}；{code} {itm_name} 最後限期 {due:%d %b %Y} {hh}。",
                )
                quote = variants[v]
                body = f"{greet}\n{quote}"
            gold_items = [
                _make_item(
                    title=f"{code} {itm_name}", item_type_broad="deadline", item_type="academic_deadline", life_kind="none",
                    course=code, course_code=code, due_at=f"{due.isoformat()}T{hh}",
                    due_date=due.isoformat(), due_time=hh, time_known=True, is_mandatory=True,
                    evidence_quote=quote,
                )
            ]
            case_summary = f"Posted on {posted.isoformat()} (not deadline); {code} {itm_name} due {due.isoformat()} at {hh}."

        elif bname == "ext_moved_deadline":
            old_d = rec + timedelta(days=3)
            new_d = rec + timedelta(days=8 + (i % 5))
            allowed_extra.add(old_d)
            if lang == "zh-HK":
                variants = (
                    f"{code} {itm_name}截止日期由{old_d.year}年{old_d.month}月{old_d.day}日延期至{new_d.year}年{new_d.month}月{new_d.day}日{hh}。",
                    f"原定{old_d.year}年{old_d.month}月{old_d.day}日遞交的{code} {itm_name}，現改期至{new_d.year}年{new_d.month}月{new_d.day}日 {hh}。",
                    f"更新：{code} {itm_name}不再於{old_d.year}年{old_d.month}月{old_d.day}日截收，新限期為{new_d.year}年{new_d.month}月{new_d.day}日{hh}。",
                    f"經調整後，{code} {itm_name}由{old_d.year}年{old_d.month}月{old_d.day}日延後至{new_d.year}年{new_d.month}月{new_d.day}日 {hh} 提交。",
                )
                quote = variants[v]
                body = f"通知：\n{quote}\n{close}"
            elif lang == "yue":
                variants = (
                    f"{code} {itm_name} 唔使{old_d.year}年{old_d.month}月{old_d.day}日交喇，改咗去{new_d.year}年{new_d.month}月{new_d.day}日{hh}。",
                    f"份 {code} {itm_name} 由{old_d.year}年{old_d.month}月{old_d.day}日推遲到{new_d.year}年{new_d.month}月{new_d.day}日 {hh} 交。",
                    f"改期通知：{code} {itm_name} 新死線係{new_d.year}年{new_d.month}月{new_d.day}日{hh}（原本係{old_d.year}年{old_d.month}月{old_d.day}日）。",
                    f"好消息，{code} {itm_name} 延咗期，由{old_d.year}年{old_d.month}月{old_d.day}日改到{new_d.year}年{new_d.month}月{new_d.day}日 {hh}。",
                )
                quote = variants[v]
                body = f"更新：\n{quote}"
            elif lang == "mixed":
                variants = (
                    f"{code} {itm_name} deadline 由 {old_d:%d %b %Y} 改去 {new_d:%d %B %Y} {hh}。",
                    f"Extension: {code} {itm_name} moved from {old_d.isoformat()} 至 {new_d.isoformat()} {hh}。",
                    f"原本 {old_d:%d %b %Y} 交嘅 {code} {itm_name}，現改期 to {new_d:%d %B %Y} at {hh}。",
                    f"{code} {itm_name} 延期通知：new due date is {new_d.isoformat()} {hh} (was {old_d.isoformat()})。",
                )
                quote = variants[v]
                body = f"{greet}\n{quote}"
            else:
                variants = (
                    f"The {code} {itm_name} deadline has moved from {old_d:%d %b %Y} to {new_d:%d %B %Y} at {hh}.",
                    f"Extension granted: {code} {itm_name} is no longer due {old_d:%d %B %Y}; submit by {new_d:%d %b %Y} {hh}.",
                    f"Revised due date for {code} {itm_name}: {new_d:%d %B %Y} at {hh} (previously {old_d:%d %b %Y}).",
                    f"We pushed back {code} {itm_name} from {old_d:%d %b %Y} to {new_d:%d %B %Y} ({hh}).",
                )
                quote = variants[v]
                body = f"{greet}\n{quote}\n{close}"
            gold_items = [
                _make_item(
                    title=f"{code} {itm_name} (revised)", item_type_broad="deadline", item_type="schedule_change", life_kind="none",
                    course=code, course_code=code, due_at=f"{new_d.isoformat()}T{hh}",
                    due_date=new_d.isoformat(), due_time=hh, time_known=True, is_mandatory=True,
                    evidence_quote=quote,
                )
            ]
            case_summary = f"Moved deadline for {code} {itm_name}: old {old_d.isoformat()} -> new {new_d.isoformat()} at {hh}."

        elif bname == "ext_range_act_within":
            start = rec + timedelta(days=4)
            end = start + timedelta(days=5)
            allowed_extra.add(start)
            if lang == "en":
                variants = (
                    f"{svc} renewal window is open from {start:%d %b %Y} to {end:%d %b %Y}; complete it before closing.",
                    f"Renew your {svc} online between {start:%d %B %Y} and {end:%d %B %Y}.",
                    f"Action window for {svc} runs {start:%d %b %Y} to {end:%d %b %Y}; submit before it closes.",
                    f"You must finish {svc} renewal during {start:%d %b %Y}–{end:%d %b %Y}.",
                )
                quote = variants[v]
                body = f"{greet}\n{quote}\n{close}"
            elif lang == "zh-HK":
                variants = (
                    f"{svc}續期時段為{start.year}年{start.month}月{start.day}日至{end.year}年{end.month}月{end.day}日，請於截止前完成。",
                    f"請於{start.year}年{start.month}月{start.day}日至{end.year}年{end.month}月{end.day}日期間辦理{svc}續期。",
                    f"{svc}網上續期由{start.year}年{start.month}月{start.day}日開放至{end.year}年{end.month}月{end.day}日，逾時不候。",
                    f"必須在{start.year}年{start.month}月{start.day}日至{end.year}年{end.month}月{end.day}日內確認{svc}續約。",
                )
                quote = variants[v]
                body = f"你好：\n{quote}\n{close}"
            elif lang == "yue":
                variants = (
                    f"{svc} 續期由{start.year}年{start.month}月{start.day}日開到{end.year}年{end.month}月{end.day}日，記得喺完結前搞掂。",
                    f"你要喺{start.year}年{start.month}月{start.day}日至{end.year}年{end.month}月{end.day}日之間幫 {svc} 續期。",
                    f"{svc} 申請期係{start.year}年{start.month}月{start.day}日到{end.year}年{end.month}月{end.day}日，遲咗就斷約。",
                    f"提提你，{start.year}年{start.month}月{start.day}日至{end.year}年{end.month}月{end.day}日內要完成 {svc} 續期。",
                )
                quote = variants[v]
                body = f"通知：\n{quote}"
            else:
                variants = (
                    f"{svc} renewal window: {start:%d %b %Y} to {end:%d %b %Y}，請喺限期前完成。",
                    f"請喺 {start.isoformat()} 至 {end.isoformat()} 之間 renew {svc}。",
                    f"{svc} 續期開放時間 {start:%d %b %Y}–{end:%d %b %Y}，must finish before closing。",
                    f"Action needed: {svc} 續期由 {start.isoformat()} 到 {end.isoformat()}。",
                )
                quote = variants[v]
                body = f"{greet}\n{quote}"
            gold_items = [
                _make_item(
                    title=f"Renew {svc}", item_type_broad="deadline", item_type="admin_action", life_kind="renewal",
                    due_at=end.isoformat(), due_date=end.isoformat(), is_mandatory=True,
                    date_range="act_within", evidence_quote=quote,
                )
            ]
            case_summary = f"Act-within renewal window for {svc}: {start.isoformat()} to {end.isoformat()} (due {end.isoformat()})."

        elif bname == "ext_range_lasts_optional":
            start = rec + timedelta(days=6)
            end = start + timedelta(days=3)
            allowed_extra.add(end)
            if lang == "en":
                variants = (
                    f"Autumn Maker Fair at {place} runs from {start:%d %b %Y} to {end:%d %b %Y}; all are welcome.",
                    f"Open Craft Showcase at {place} lasts from {start:%d %B %Y} to {end:%d %B %Y}.",
                    f"You are invited to the Harbour Design Expo at {place}, {start:%d %b %Y} to {end:%d %b %Y}.",
                    f"Community Tech Festival at {place} takes place from {start:%d %b %Y} to {end:%d %b %Y}; feel free to attend.",
                )
                quote = variants[v]
                body = f"{greet}\nYou are invited to drop by.\n{quote}\n{close}"
                ev_title = ("Autumn Maker Fair", "Open Craft Showcase", "Harbour Design Expo", "Community Tech Festival")[v]
            elif lang == "zh-HK":
                variants = (
                    f"{place}將於{start.year}年{start.month}月{start.day}日至{end.year}年{end.month}月{end.day}日舉辦創意市集，歡迎參加。",
                    f"海濱設計展定於{start.year}年{start.month}月{start.day}日至{end.year}年{end.month}月{end.day}日在{place}舉行，誠邀蒞臨。",
                    f"社區科技節將於{start.year}年{start.month}月{start.day}日至{end.year}年{end.month}月{end.day}日假{place}開放，自由入場。",
                    f"手作展覽會由{start.year}年{start.month}月{start.day}日至{end.year}年{end.month}月{end.day}日於{place}舉行，歡迎到場。",
                )
                quote = variants[v]
                body = f"你好：\n誠邀參加。\n{quote}\n{close}"
                ev_title = ("創意市集", "海濱設計展", "社區科技節", "手作展覽會")[v]
            elif lang == "yue":
                variants = (
                    f"{place} 喺{start.year}年{start.month}月{start.day}日至{end.year}年{end.month}月{end.day}日有手作市集，歡迎大家嚟行下。",
                    f"設計展由{start.year}年{start.month}月{start.day}日搞到{end.year}年{end.month}月{end.day}日，地點{place}，有興趣可以嚟。",
                    f"{place} 科技嘉年華喺{start.year}年{start.month}月{start.day}日至{end.year}年{end.month}月{end.day}日舉行，誠邀參與。",
                    f"創意展期係{start.year}年{start.month}月{start.day}日至{end.year}年{end.month}月{end.day}日（{place}），歡迎順便睇下。",
                )
                quote = variants[v]
                body = f"邀請：\n{quote}"
                ev_title = ("手作市集", "設計展", "科技嘉年華", "創意展")[v]
            else:
                variants = (
                    f"Maker Fair at {place}: {start:%d %b %Y} to {end:%d %b %Y}，歡迎參加。",
                    f"邀請你參加 {place} Design Expo，由 {start.isoformat()} 至 {end.isoformat()}。",
                    f"Open Showcase ({place}) runs {start:%d %b %Y} to {end:%d %b %Y}，自由入場。",
                    f"{place} 社區市集 {start.isoformat()}–{end.isoformat()}，all are welcome。",
                )
                quote = variants[v]
                body = f"{greet}\n{quote}"
                ev_title = ("Maker Fair", "Design Expo", "Open Showcase", "社區市集")[v]
            gold_items = [
                _make_item(
                    title=f"{ev_title} ({place})", item_type_broad="event", item_type="optional_event", life_kind="none",
                    due_at=start.isoformat(), due_date=start.isoformat(), is_mandatory=False,
                    invited_only="yes", date_range="lasts", evidence_quote=quote,
                )
            ]
            case_summary = f"Optional event lasting {start.isoformat()} to {end.isoformat()} at {place} (starts {start.isoformat()})."

        elif bname == "ext_relative_date":
            offset = (1, 2, 3, 7)[v]
            due = rec + timedelta(days=offset)
            if lang == "en":
                rel = {1: "tomorrow", 2: "in two days", 3: "in three days", 7: "next week"}[offset]
                quote = f"Please confirm {svc} details {rel} before {hh}."
                body = f"{greet}\n{quote}\n{close}"
            elif lang == "zh-HK":
                rel = {1: "明日", 2: "後日", 3: "三日後", 7: "下星期"}[offset]
                quote = f"請於{rel}{hh}前確認{svc}資料。"
                body = f"你好：\n{quote}\n{close}"
            elif lang == "yue":
                rel = {1: "聽日", 2: "後日", 3: "三日後", 7: "下個禮拜"}[offset]
                quote = f"記得{rel}{hh}前確認{svc}安排。"
                body = f"提提你：\n{quote}"
            else:
                rel = {1: "聽日", 2: "in two days", 3: "in three days", 7: "next week"}[offset]
                quote = f"Please confirm {svc} {rel} before {hh}."
                body = f"{greet}\n{quote}"
            gold_items = [
                _make_item(
                    title=f"Confirm {svc}", item_type_broad="deadline", item_type="admin_action", life_kind="renewal",
                    due_at=f"{due.isoformat()}T{hh}", due_date=due.isoformat(), due_time=hh,
                    time_known=True, is_mandatory=True, evidence_quote=quote,
                )
            ]
            case_summary = f"Relative date ({rel} from {rec.isoformat()} = {due.isoformat()} at {hh}) to confirm {svc}."

        elif bname == "ext_two_dates_same_mail":
            d1 = rec + timedelta(days=4 + (v % 3))
            d2 = d1 + timedelta(days=5 + (v % 4))
            if lang == "en":
                q1 = f"Submit {code} draft outline by {d1:%d %B %Y}."
                q2 = f"Upload final {code} {itm_name} by {d2:%d %B %Y} at {hh}."
                intros = ("Two milestones ahead:", "Please note both deadlines:", "Upcoming schedule:", "Two required submissions:")
                body = f"{greet}\n{intros[v]}\n1) {q1}\n2) {q2}\n{close}"
            elif lang == "zh-HK":
                q1 = f"請於{d1.year}年{d1.month}月{d1.day}日前提交{code}大綱初稿。"
                q2 = f"最終版{code} {itm_name}須於{d2.year}年{d2.month}月{d2.day}日{hh}前上載。"
                intros = ("有兩項截止日期：", "請留意以下兩個限期：", "重要遞交安排：", "兩步提交時間：")
                body = f"你好：\n{intros[v]}\n1) {q1}\n2) {q2}\n{close}"
            elif lang == "yue":
                q1 = f"{code} 初稿大綱要喺{d1.year}年{d1.month}月{d1.day}日前交。"
                q2 = f"正式版 {code} {itm_name} 截數係{d2.year}年{d2.month}月{d2.day}日{hh}。"
                intros = ("有兩個死線要記住：", "以下兩樣嘢都要交：", "提醒你兩個限期：", "分兩次交：")
                body = f"提提你：\n{intros[v]}\n- {q1}\n- {q2}"
            else:
                q1 = f"Submit {code} outline by {d1:%d %b %Y}。"
                q2 = f"正式版 {code} {itm_name} 要喺 {d2.isoformat()} {hh} 前 upload。"
                intros = ("Two deadlines:", "有兩個限期：", "Milestones:", "兩項截止：")
                body = f"{greet}\n{intros[v]}\n1) {q1}\n2) {q2}"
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
            case_summary = f"Two deadlines in one mail: {code} draft outline ({d1.isoformat()}) and final {itm_name} ({d2.isoformat()} {hh})."

        elif bname == "ext_bill_unpaid":
            due = rec + timedelta(days=10 + (v % 5))
            if lang == "zh-HK":
                variants = (
                    f"{payee}賬單金額 HKD {amt}，請於{due.year}年{due.month}月{due.day}日前繳付。",
                    f"本期{payee}應繳總額為 HKD {amt}，最後付款日為{due.year}年{due.month}月{due.day}日。",
                    f"提醒：請在{due.year}年{due.month}月{due.day}日或之前清繳{payee} HKD {amt} 賬單。",
                    f"{payee}月結單已發出：HKD {amt}，到期日{due.year}年{due.month}月{due.day}日。",
                )
                quote = variants[v]
                body = f"賬單通知：\n{quote}\n{close}"
            elif lang == "yue":
                variants = (
                    f"{payee} 張單今期要交 HKD {amt}，記得{due.year}年{due.month}月{due.day}日前找數。",
                    f"{payee} 結單出咗：HKD {amt}，最遲{due.year}年{due.month}月{due.day}日交。",
                    f"提提你 {payee} 仲未交 HKD {amt}，截數係{due.year}年{due.month}月{due.day}日。",
                    f"今個月 {payee} 費用係 HKD {amt}，請喺{due.year}年{due.month}月{due.day}日前用轉數快交。",
                )
                quote = variants[v]
                body = f"找數提醒：\n{quote}"
            elif lang == "mixed":
                variants = (
                    f"{payee} statement due {due.isoformat()}：金額 HKD {amt}，請記得找數。",
                    f"Unpaid {payee} 賬單 HKD {amt}，到期日 {due:%d %b %Y}。",
                    f"{payee} 今期 bill 係 HKD {amt}，due on {due:%d %B %Y}。",
                    f"Payment reminder: {payee} HKD {amt} 要喺 {due.isoformat()} 前交。",
                )
                quote = variants[v]
                body = f"{greet}\n{quote}"
            else:
                variants = (
                    f"{payee} statement due {due:%d %B %Y}: HKD {amt}.",
                    f"Your {payee} bill of HKD {amt} is payable on or before {due:%d %b %Y}.",
                    f"Payment due: settle HKD {amt} with {payee} by {due:%d %B %Y}.",
                    f"Monthly invoice from {payee}: HKD {amt} due {due:%d %b %Y}.",
                )
                quote = variants[v]
                body = f"{greet}\n{quote}\nPay via FPS.\n{close}"
            gold_items = [
                _make_item(
                    title=f"Pay {payee} bill", item_type_broad="deadline", item_type="admin_action", life_kind="bill",
                    due_at=due.isoformat(), due_date=due.isoformat(), is_mandatory=True,
                    payee=payee, amount=float(amt), currency="HKD", evidence_quote=quote,
                )
            ]
            case_summary = f"Unpaid bill to {payee} for HKD {amt} due {due.isoformat()}."

        elif bname == "ext_bill_already_paid_noop":
            paid_d = rec - timedelta(days=1 + (v % 3))
            allowed_extra.add(paid_d)
            if lang == "en":
                variants = (
                    f"Auto-pay confirmation: your {payee} payment of HKD {amt} cleared on {paid_d:%d %B %Y}. No action is needed.",
                    f"Receipt from {payee}: we received HKD {amt} on {paid_d:%d %b %Y}. Your balance is zero.",
                    f"Thank you for paying {payee} HKD {amt} on {paid_d:%d %B %Y}. Keep this receipt for your records.",
                    f"Direct debit for {payee} (HKD {amt}) succeeded on {paid_d:%d %b %Y}. Nothing further to do.",
                )
                body = f"{greet}\n{variants[v]}\n{close}"
            elif lang == "zh-HK":
                variants = (
                    f"自動轉賬確認：{payee}已於{paid_d.year}年{paid_d.month}月{paid_d.day}日成功扣款 HKD {amt}，毋須任何操作。",
                    f"{payee}收據：本司已於{paid_d.year}年{paid_d.month}月{paid_d.day}日收妥 HKD {amt}，結欠為零。",
                    f"多謝繳付{payee} HKD {amt}（{paid_d.year}年{paid_d.month}月{paid_d.day}日已清繳），無需再付款。",
                    f"付款完成通知：{payee}賬單 HKD {amt} 已於{paid_d.year}年{paid_d.month}月{paid_d.day}日結算。",
                )
                body = f"你好：\n{variants[v]}\n{close}"
            elif lang == "yue":
                variants = (
                    f"{payee} 自動轉賬喺{paid_d.year}年{paid_d.month}月{paid_d.day}日扣咗 HKD {amt}，已經搞掂唔使理。",
                    f"收據：{payee} HKD {amt} 喺{paid_d.year}年{paid_d.month}月{paid_d.day}日找咗數，唔使再交。",
                    f"通知你一聲，{payee} 張 HKD {amt} 單 {paid_d.year}年{paid_d.month}月{paid_d.day}日過咗數，冇嘢要做。",
                    f"{payee} 已經收到你{paid_d.year}年{paid_d.month}月{paid_d.day}日交嘅 HKD {amt}，多謝。",
                )
                body = f"付款收據：\n{variants[v]}"
            else:
                variants = (
                    f"Auto-pay receipt: {payee} HKD {amt} 已於 {paid_d.isoformat()} 扣數，no action needed。",
                    f"Paid in full: {payee} HKD {amt} ({paid_d:%d %b %Y})，已經清數唔使再交。",
                    f"{payee} 收據：HKD {amt} cleared on {paid_d:%d %B %Y}，balance is zero。",
                    f"Direct debit OK: {payee} HKD {amt} on {paid_d.isoformat()}，無需跟進。",
                )
                body = f"{greet}\n{variants[v]}"
            gold_items = []
            case_summary = f"No deadline: already-paid {payee} receipt of HKD {amt} cleared on {paid_d.isoformat()}."

        elif bname == "ext_renewal_mandatory":
            due = rec + timedelta(days=9 + (v % 4))
            if lang == "en":
                variants = (
                    f"Your {svc} expires on {due:%d %B %Y}; renew before then to avoid interruption.",
                    f"Mandatory renewal: extend your {svc} by {due:%d %b %Y} so service continues.",
                    f"Action required: {svc} coverage ends on {due:%d %B %Y} unless renewed.",
                    f"Please renew your {svc} on or before {due:%d %b %Y}.",
                )
                quote = variants[v]
                body = f"{greet}\n{quote}\n{close}"
            elif lang == "zh-HK":
                variants = (
                    f"閣下的{svc}將於{due.year}年{due.month}月{due.day}日到期，請於到期前續期以免中斷服務。",
                    f"續約提醒：請在{due.year}年{due.month}月{due.day}日前為{svc}辦理續期。",
                    f"重要：{svc}將於{due.year}年{due.month}月{due.day}日失效，屆時須完成續期。",
                    f"請於{due.year}年{due.month}月{due.day}日或之前續訂{svc}。",
                )
                quote = variants[v]
                body = f"你好：\n{quote}\n{close}"
            elif lang == "yue":
                variants = (
                    f"你個 {svc} 喺{due.year}年{due.month}月{due.day}日到期，記得之前續期唔好斷。",
                    f"提提你，{svc} {due.year}年{due.month}月{due.day}日就完約，要喺之前續返。",
                    f"{svc} 最後續期日係{due.year}年{due.month}月{due.day}日，唔續就會停用。",
                    f"請喺{due.year}年{due.month}月{due.day}日前搞掂 {svc} 續約。",
                )
                quote = variants[v]
                body = f"續期提醒：\n{quote}"
            else:
                variants = (
                    f"Your {svc} 喺 {due.isoformat()} 到期，renew before then。",
                    f"續期通知：{svc} expires on {due:%d %b %Y}，請記得續約。",
                    f"Action required: {svc} 要喺 {due:%d %B %Y} 前續期。",
                    f"{svc} renewal due {due.isoformat()}，唔續會停服務。",
                )
                quote = variants[v]
                body = f"{greet}\n{quote}"
            gold_items = [
                _make_item(
                    title=f"Renew {svc}", item_type_broad="deadline", item_type="admin_action", life_kind="renewal",
                    due_at=due.isoformat(), due_date=due.isoformat(), is_mandatory=True,
                    evidence_quote=quote,
                )
            ]
            case_summary = f"Mandatory renewal for {svc} due {due.isoformat()}."

        elif bname == "ext_appointment_confirmed":
            appt = rec + timedelta(days=7 + (v % 4))
            if lang == "en":
                variants = (
                    f"Your confirmed appointment with {payee} at {place} is on {appt:%d %B %Y} at {hh}.",
                    f"Booking confirmed: see {payee} at {place} on {appt:%d %b %Y} ({hh}).",
                    f"Appointment reminder for {payee} ({place}): {appt:%d %B %Y} at {hh}.",
                    f"We look forward to your {payee} visit at {place} on {appt:%d %b %Y} at {hh}.",
                )
                quote = variants[v]
                body = f"{greet}\n{quote}\n{close}"
            elif lang == "zh-HK":
                variants = (
                    f"已確認閣下於{appt.year}年{appt.month}月{appt.day}日{hh}在{place}的{payee}預約。",
                    f"預約提醒：{payee}服務定於{appt.year}年{appt.month}月{appt.day}日 {hh}（地點：{place}）。",
                    f"您的{payee}覆診時間已確認為{appt.year}年{appt.month}月{appt.day}日{hh}，地點{place}。",
                    f"請準時於{appt.year}年{appt.month}月{appt.day}日 {hh} 前往{place}出席{payee}預約。",
                )
                quote = variants[v]
                body = f"預約確認：\n{quote}\n{close}"
            elif lang == "yue":
                variants = (
                    f"已經幫你 confirm 咗{appt.year}年{appt.month}月{appt.day}日{hh}去{place}見{payee}。",
                    f"提提你，{payee} 個 booking 係{appt.year}年{appt.month}月{appt.day}日 {hh}，地點{place}。",
                    f"你約咗 {payee} 喺{appt.year}年{appt.month}月{appt.day}日{hh}（{place}），記得準時。",
                    f"確認預約：{appt.year}年{appt.month}月{appt.day}日 {hh}，{place} {payee}。",
                )
                quote = variants[v]
                body = f"預約通知：\n{quote}"
            else:
                variants = (
                    f"Confirmed booking: {payee} at {place}，時間 {appt.isoformat()} {hh}。",
                    f"你的 {payee} appointment 已確認於 {appt:%d %b %Y} at {hh} ({place})。",
                    f"Reminder: {appt.isoformat()} {hh} 去 {place} 見 {payee}。",
                    f"{payee} 預約確認：{appt:%d %B %Y} {hh} at {place}。",
                )
                quote = variants[v]
                body = f"{greet}\n{quote}"
            gold_items = [
                _make_item(
                    title=f"{payee} appointment", item_type_broad="event", item_type="admin_action", life_kind="appointment",
                    due_at=f"{appt.isoformat()}T{hh}", due_date=appt.isoformat(), due_time=hh,
                    time_known=True, is_mandatory=True, evidence_quote=quote,
                )
            ]
            case_summary = f"Confirmed appointment with {payee} at {place} on {appt.isoformat()} at {hh}."

        elif bname == "ext_pickup_deadline":
            due = rec + timedelta(days=3 + (v % 3))
            if lang == "en":
                variants = (
                    f"Collect your parcel at {place} by {due:%d %B %Y} at {hh}.",
                    f"Your package is waiting at {place}; pick it up before {due:%d %b %Y} {hh}.",
                    f"Locker pickup notice: retrieve your item from {place} no later than {due:%d %B %Y} ({hh}).",
                    f"Please collect your order at {place} before {due:%d %b %Y} at {hh} to avoid return.",
                )
                quote = variants[v]
                body = f"{greet}\n{quote}\n{close}"
            elif lang == "zh-HK":
                variants = (
                    f"請於{due.year}年{due.month}月{due.day}日{hh}前到{place}領取包裹。",
                    f"您的貨件已抵達{place}，最後取件時間為{due.year}年{due.month}月{due.day}日 {hh}。",
                    f"取件通知：請在{due.year}年{due.month}月{due.day}日{hh}之前於{place}提取郵件。",
                    f"包裹現存放於{place}，請務必於{due.year}年{due.month}月{due.day}日 {hh} 前領取。",
                )
                quote = variants[v]
                body = f"取件提醒：\n{quote}\n{close}"
            elif lang == "yue":
                variants = (
                    f"你件貨到咗{place}，記得{due.year}年{due.month}月{due.day}日{hh}前去攞。",
                    f"快啲去{place}攞包裹，最遲{due.year}年{due.month}月{due.day}日 {hh}，唔係會退返。",
                    f"提提你，{place} 有你件件，{due.year}年{due.month}月{due.day}日{hh}前要拎。",
                    f"自提點通知：請喺{due.year}年{due.month}月{due.day}日 {hh} 前去{place}取件。",
                )
                quote = variants[v]
                body = f"取件通知：\n{quote}"
            else:
                variants = (
                    f"Parcel ready at {place}，請喺 {due.isoformat()} {hh} 前取件。",
                    f"Collect your package at {place} before {due:%d %b %Y} {hh}，逾期退件。",
                    f"你件 parcel 到咗 {place}，deadline 係 {due:%d %B %Y} at {hh}。",
                    f"Pickup reminder ({place}): 最後領取時間 {due.isoformat()} {hh}。",
                )
                quote = variants[v]
                body = f"{greet}\n{quote}"
            gold_items = [
                _make_item(
                    title=f"Parcel pickup at {place}", item_type_broad="deadline", item_type="admin_action", life_kind="pickup",
                    due_at=f"{due.isoformat()}T{hh}", due_date=due.isoformat(), due_time=hh,
                    time_known=True, is_mandatory=True, evidence_quote=quote,
                )
            ]
            case_summary = f"Parcel pickup at {place} due {due.isoformat()} at {hh}."

        elif bname == "ext_routine_notice_noop":
            done_d = rec - timedelta(days=1 + (v % 4))
            allowed_extra.add(done_d)
            if lang == "en":
                variants = (
                    f"Building notice: routine corridor lighting inspection at {place} finished cleanly on {done_d:%d %B %Y}. Nothing for you to do.",
                    f"Maintenance summary: lift servicing at {place} was completed on {done_d:%d %b %Y}. No action required.",
                    f"Estate update: water tank cleaning at {place} concluded on {done_d:%d %B %Y}. For your information only.",
                    f"System log: overnight backup for {svc} succeeded on {done_d:%d %b %Y}. No reply needed.",
                )
                body = f"{greet}\n{variants[v]}\n{close}"
            elif lang == "zh-HK":
                variants = (
                    f"大廈通告：{place}走廊照明例行檢查已於{done_d.year}年{done_d.month}月{done_d.day}日完成，住戶毋須跟進。",
                    f"管理處資訊：{place}升降機保養於{done_d.year}年{done_d.month}月{done_d.day}日順利結束，僅供知悉。",
                    f"系統報告：{svc}備份工作已於{done_d.year}年{done_d.month}月{done_d.day}日自動完成，無需任何操作。",
                    f"物業通告：{place}水缸清洗已於{done_d.year}年{done_d.month}月{done_d.day}日完結，不必回覆。",
                )
                body = f"通告：\n{variants[v]}\n{close}"
            elif lang == "yue":
                variants = (
                    f"{place} 走廊換燈工程已經喺{done_d.year}年{done_d.month}月{done_d.day}日做完，冇嘢要你做。",
                    f"講聲你知，{place} 檢查升降機喺{done_d.year}年{done_d.month}月{done_d.day}日搞掂晒，純通知。",
                    f"{svc} 自動備份{done_d.year}年{done_d.month}月{done_d.day}日完成咗，唔使覆。",
                    f"{place} 洗水缸喺{done_d.year}年{done_d.month}月{done_d.day}日做完，一切正常。",
                )
                body = f"大廈資訊：\n{variants[v]}"
            else:
                variants = (
                    f"Routine check at {place} finished on {done_d:%d %b %Y}，冇嘢要做。",
                    f"FYI: {svc} backup completed {done_d.isoformat()}，毋須跟進。",
                    f"{place} 維修已於 {done_d:%d %B %Y} 完成，nothing for you to do。",
                    f"Estate update ({done_d.isoformat()}): {place} 一切正常，no reply needed。",
                )
                body = f"{greet}\n{variants[v]}"
            gold_items = []
            case_summary = f"No deadline: routine completed notice from {done_d.isoformat()}, nothing to do."

        elif bname == "ext_minutes_recap_noop":
            past_d = rec - timedelta(days=2 + (v % 5))
            allowed_extra.add(past_d)
            if lang == "en":
                variants = (
                    f"Attached are the minutes from our {past_d:%d %B %Y} meeting at {place}. Kept for archive only; no follow-up assigned to you.",
                    f"Recap of the {past_d:%d %b %Y} team sync: all action items are already closed. No tasks for you.",
                    f"Notes from the {past_d:%d %B %Y} parents briefing at {place} are archived below. Nothing you need to submit.",
                    f"Summary of the {past_d:%d %b %Y} club review: thank you all for joining. No further steps needed.",
                )
                body = f"{greet}\n{variants[v]}\n{close}"
            elif lang == "zh-HK":
                variants = (
                    f"附上{past_d.year}年{past_d.month}月{past_d.day}日於{place}舉行會議的紀錄，僅作存檔，閣下無須跟進。",
                    f"{past_d.year}年{past_d.month}月{past_d.day}日小組會議摘要：所有事項均已處理完畢，毋須行動。",
                    f"檢討會紀錄（{past_d.year}年{past_d.month}月{past_d.day}日）供參閱，沒有待辦項目。",
                    f"感謝出席{past_d.year}年{past_d.month}月{past_d.day}日簡報會，紀錄純供參考，無需回覆。",
                )
                body = f"各位好：\n{variants[v]}\n{close}"
            elif lang == "yue":
                variants = (
                    f"呢份係{past_d.year}年{past_d.month}月{past_d.day}日開會嘅紀錄，存檔用，冇嘢派俾你做。",
                    f"{past_d.year}年{past_d.month}月{past_d.day}日個會嘅 recap：全部嘢搞掂晒，唔使跟進。",
                    f"多謝大家{past_d.year}年{past_d.month}月{past_d.day}日嚟{place}開會，份筆記睇完唔使覆。",
                    f"{past_d.year}年{past_d.month}月{past_d.day}日總結純參考，你冇任何待辦事項。",
                )
                body = f"會議紀錄：\n{variants[v]}"
            else:
                variants = (
                    f"Minutes from {past_d:%d %b %Y} meeting at {place}，存檔用，no action for you。",
                    f"Recap ({past_d.isoformat()}): 所有事項已完成，nothing to submit。",
                    f"{past_d:%d %B %Y} 會議總結，純參考，no follow-up needed。",
                    f"Notes from {past_d.isoformat()} briefing，毋須跟進或回覆。",
                )
                body = f"{greet}\n{variants[v]}"
            gold_items = []
            case_summary = f"No deadline: meeting minutes recap from {past_d.isoformat()}, nothing assigned."

        else:  # ext_cancelled_event_noop
            cancel_d = rec + timedelta(days=4 + (v % 6))
            allowed_extra.add(cancel_d)
            if lang == "en":
                variants = (
                    f"The optional workshop originally planned for {cancel_d:%d %B %Y} at {place} has been cancelled. No action is needed from you.",
                    f"Cancellation notice: the {cancel_d:%d %b %Y} coffee meetup at {place} will not take place. Nothing to do.",
                    f"Please disregard the earlier invite for {cancel_d:%d %B %Y} at {place}; the event is off.",
                    f"The {cancel_d:%d %b %Y} walking tour from {place} is called off due to maintenance. No reply required.",
                )
                body = f"{greet}\n{variants[v]}\n{close}"
            elif lang == "zh-HK":
                variants = (
                    f"原定於{cancel_d.year}年{cancel_d.month}月{cancel_d.day}日在{place}舉行的工作坊經已取消，毋須採取任何行動。",
                    f"取消通知：{cancel_d.year}年{cancel_d.month}月{cancel_d.day}日之茶聚不會舉行，不必回覆。",
                    f"原訂{cancel_d.year}年{cancel_d.month}月{cancel_d.day}日於{place}的導賞團現已取消，無需跟進。",
                    f"請忽略早前的{cancel_d.year}年{cancel_d.month}月{cancel_d.day}日活動邀請，活動已告取消。",
                )
                body = f"通知：\n{variants[v]}\n{close}"
            elif lang == "yue":
                variants = (
                    f"原本{cancel_d.year}年{cancel_d.month}月{cancel_d.day}日喺{place}搞嘅工作坊取消咗，唔使理。",
                    f"講聲你知，{cancel_d.year}年{cancel_d.month}月{cancel_d.day}日個聚會唔搞喇，冇嘢要做。",
                    f"{place} {cancel_d.year}年{cancel_d.month}月{cancel_d.day}日活動已經 cancel，唔使覆。",
                    f"早排約{cancel_d.year}年{cancel_d.month}月{cancel_d.day}日嘅參觀取消咗，純通知。",
                )
                body = f"取消通知：\n{variants[v]}"
            else:
                variants = (
                    f"Cancelled: {cancel_d:%d %b %Y} workshop at {place} 已取消，no action needed。",
                    f"原定 {cancel_d.isoformat()} 嘅聚會已經 cancel，唔使回覆。",
                    f"Event on {cancel_d:%d %B %Y} at {place} is off，毋須跟進。",
                    f"取消通知 ({cancel_d.isoformat()})：活動唔搞喇，nothing to do。",
                )
                body = f"{greet}\n{variants[v]}"
            gold_items = []
            case_summary = f"No deadline: event on {cancel_d.isoformat()} at {place} was cancelled, nothing to do."

        # Validate against live ExtractResult schema + grounding rules
        extract.ExtractResult.model_validate({"items": gold_items})
        ok, err = validate_mail_example(body, gold_items, received=rec, allowed_extra_dates=allowed_extra)
        if not ok:
            raise AssertionError(f"Generated invalid mail example #{i} ({bname}): {err}")

        source_str = f"mail:{sender}"
        parts = extract.build_extract_parts(
            text=body,
            source=source_str,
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
                "builder": f"{bname}_{lang}_v{v}",
                "seed": seed + i * 13,
                "owner_kind": owner,
                "lang": lang,
                "messages": [
                    {"role": "system", "content": p0.system},
                    {"role": "user", "content": p0.user},
                ],
                "assistant": json.dumps({"items": gold_items}, ensure_ascii=False),
                "mail_case": {
                    "job": "extract",
                    "source": source_str,
                    "received": rec_dt.isoformat(),
                    "now": now_dt.isoformat(),
                    "owner_kind": owner,
                    "lang": lang,
                    "summary": case_summary,
                    "allowed_extra_dates": sorted(d.isoformat() for d in allowed_extra),
                    "gold_items": gold_items,
                },
                "label": "simulated",
            }
        )
    return out


def build_mail_teacher_prompt(example: dict[str, Any]) -> tuple[str, str]:
    """Build (instructions, user_input) asking the teacher to write ONLY the mail text around a code-invented case."""
    job = str(example.get("job") or example.get("step") or "extract")
    case = example.get("mail_case") or {}
    if job == "extract" and case:
        gold_items = case.get("gold_items", [])
        allowed_extra = case.get("allowed_extra_dates", [])
        instructions = (
            "You write one realistic synthetic email body in the requested language around a fixed structured answer. "
            "RULES: (1) Output ONLY the plain email body text (no JSON, no markdown fences, no commentary). "
            "(2) Every item's exact `evidence_quote` MUST appear verbatim inside the email body. "
            "(3) Every payee, amount, course_code, and due_date must match the answer. "
            "(4) Do NOT invent any extra calendar dates beyond the due dates and allowed distractor dates."
        )
        user_input = json.dumps(
            {
                "language": case.get("lang", "en"),
                "owner_kind": case.get("owner_kind", "student"),
                "received": case.get("received", ""),
                "scenario_summary": case.get("summary", ""),
                "allowed_distractor_dates": allowed_extra,
                "required_gold_answer": {"items": gold_items},
            },
            ensure_ascii=False,
            indent=2,
        )
        return instructions, user_input
    # Fallback for triage/eligibility when teacher rewrites/paraphrases or verifies
    msgs = example.get("messages") or []
    sys_txt = "\n".join(str(m["content"]) for m in msgs if m.get("role") == "system")
    usr_txt = "\n\n".join(f"{m['role']}: {m['content']}" for m in msgs if m.get("role") != "system")
    return sys_txt, usr_txt


def apply_teacher_mail_body(example: dict[str, Any], raw_body: str) -> tuple[bool, str, dict[str, Any] | None]:
    """Verify a teacher-written email body against `mail_case` and re-render live `extract` messages."""
    body = (raw_body or "").strip()
    if not body:
        return False, "empty_mail_body", None
    case = example.get("mail_case")
    if not isinstance(case, dict) or case.get("job") != "extract":
        return False, "missing_mail_case", None
    gold_items = list(case.get("gold_items") or [])
    rec_dt = datetime.fromisoformat(str(case["received"]))
    now_dt = datetime.fromisoformat(str(case["now"]))
    allowed_extra = {date.fromisoformat(d) for d in (case.get("allowed_extra_dates") or ())}
    ok, err = validate_mail_example(body, gold_items, received=rec_dt.date(), allowed_extra_dates=allowed_extra)
    if not ok:
        return False, f"mail_body_invalid:{err}", None
    parts = extract.build_extract_parts(
        text=body,
        source=str(case["source"]),
        received=rec_dt,
        now=now_dt,
        tz=TZ,
        owner_kind=str(case.get("owner_kind", "student")),
    )
    if not parts:
        return False, "extract_parts_empty", None
    p0 = parts[0]
    updated = {
        **example,
        "messages": [
            {"role": "system", "content": p0.system},
            {"role": "user", "content": p0.user},
        ],
        "assistant": json.dumps({"items": gold_items}, ensure_ascii=False),
    }
    return True, "", updated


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
