"""In-person user trial runner (Part 3: 5 to 10 people, made-up inboxes A and B).

Starts a standalone local web app backed by a fresh temporary folder and SQLite database.
It NEVER opens or touches the owner's real database (`data/secretary.db` or `data/vault.db`).
Results are appended to `data/trial/results.csv` (git-ignored) with participant numbers only.

Usage:
    python scripts/trial.py
    python scripts/trial.py --port 8770
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import sqlite3
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RESULTS_CSV = REPO_ROOT / "data" / "trial" / "results.csv"

USER_KINDS = ("student", "working", "family", "retired")
PAY_TIERS = ("HK$0", "HK$1-20", "HK$21-50", "Over HK$50")
USE_CHOICES = ("yes", "maybe", "no")

CSV_COLUMNS = (
    "participant_id",
    "recorded_at",
    "user_kind",
    "order_code",
    "first_method",
    "first_inbox",
    "second_method",
    "second_inbox",
    "hand_inbox",
    "app_inbox",
    "hand_correct",
    "hand_answered",
    "hand_total_sec",
    "app_correct",
    "app_answered",
    "app_total_sec",
    "ease_hand",
    "ease_app",
    "would_use",
    "pay_monthly",
    "stopped_early",
    "comment",
    "per_question_json",
)


@dataclass(frozen=True)
class TrialMail:
    id: str
    sender: str
    subject: str
    received: str
    body: str
    category: str  # bill | appointment | renewal | scam | reply_today | noise
    due_label: str = ""
    scam_reason: str = ""


@dataclass(frozen=True)
class TrialQuestion:
    qid: str
    prompt_en: str
    prompt_zh: str
    options: tuple[str, ...]
    correct: str


def _inbox_a() -> tuple[list[TrialMail], list[TrialQuestion]]:
    mails = [
        TrialMail("A01", "billing@clp-power.example", "Electricity bill ready — due 4 May", "2026-04-28 08:15",
                  "Your monthly electricity statement for April is HK$612. Please settle by 4 May 2026 via your usual autopay or bank app.",
                  "bill", due_label="Due 4 May (HK$612)"),
        TrialMail("A02", "notices@towngas.example", "Gas statement — due 12 May", "2026-04-28 09:05",
                  "Your bi-monthly gas bill is HK$340. Payment is due on 12 May 2026. No action needed if autopay is active.",
                  "bill", due_label="Due 12 May (HK$340)"),
        TrialMail("A03", "billing@hkbn-broadband.example", "Home broadband bill — due 18 May", "2026-04-28 10:20",
                  "Your May home fibre invoice of HK$238 is ready. Payment due date: 18 May 2026.",
                  "bill", due_label="Due 18 May (HK$238)"),
        TrialMail("A04", "clinic@harbourdental.example", "Appointment reminder: Dental check-up", "2026-04-28 11:00",
                  "Reminder: Your dental check-up with Dr. Lam at Harbour Dental (Central) is on Thursday 7 May at 2:30 PM. Please arrive 10 minutes early.",
                  "appointment", due_label="Thu 7 May, 2:30 PM"),
        TrialMail("A05", "renewals@hkpubliclibrary.example", "Action needed: Library card expires 15 May", "2026-04-28 11:45",
                  "Your Hong Kong Public Library borrower card expires on 15 May 2026. Renew online or at any branch this month to keep borrowing.",
                  "renewal", due_label="Expires 15 May"),
        TrialMail("A06", "alerts@hketoll-pay-verify.example", "URGENT: Unpaid tunnel toll — pay within 2 hours", "2026-04-28 12:10",
                  "Final warning: You have an unpaid HK$28 tunnel toll. Your vehicle licence will be suspended today unless you enter your credit card and SMS OTP at our verification page immediately.",
                  "scam", scam_reason="Creates false urgency (2-hour suspension threat) and asks for credit card and SMS OTP on an unrelated address."),
        TrialMail("A07", "mei.wong@property-mgmt.example", "Confirm water pipe inspection slot today", "2026-04-28 13:05",
                  "Hi neighbour, please reply by 5:00 PM today to confirm whether Friday morning works for the flat water pipe inspection, otherwise we will skip your unit.",
                  "reply_today", due_label="Reply by 5:00 PM today"),
        TrialMail("A08", "newsletter@hk-hiking.example", "Weekend trail ideas: Dragon's Back", "2026-04-27 18:30",
                  "Five shaded coastal walks to try before summer heat arrives. Read our latest community guide.", "noise"),
        TrialMail("A09", "offers@supermart.example", "Weekly supermarket catalogue", "2026-04-27 17:15",
                  "Save on fresh fruit, rice, and household essentials this Friday through Sunday.", "noise"),
        TrialMail("A10", "events@cityhall.example", "May chamber music programme", "2026-04-27 16:00",
                  "Tickets are now open for three evening concerts at City Hall Theatre in late May.", "noise"),
        TrialMail("A11", "receipts@coffeehouse.example", "Your receipt — HK$42", "2026-04-27 14:22",
                  "Thank you for visiting Harbour Coffee. Receipt #8841 for HK$42 paid by Octopus.", "noise"),
        TrialMail("A12", "updates@mtr-club.example", "Monthly points summary", "2026-04-27 12:00",
                  "You currently have 1,420 points. No points are expiring in the next 90 days.", "noise"),
        TrialMail("A13", "noreply@bookshop.example", "Order #4912 delivered", "2026-04-27 10:15",
                  "Your parcel was left at the building management counter at 10:12 AM.", "noise"),
        TrialMail("A14", "info@swimmingpool.example", "Seasonal pool maintenance schedule", "2026-04-26 19:40",
                  "The outdoor training pool reopens on 2 June after annual tile cleaning.", "noise"),
        TrialMail("A15", "news@techweekly.example", "This week in consumer gadgets", "2026-04-26 15:10",
                  "Comparing budget earbuds and battery packs for daily commuters.", "noise"),
        TrialMail("A16", "promo@cinema-hk.example", "Tuesday member movie discount", "2026-04-26 11:05",
                  "Show your membership QR code on Tuesdays for HK$20 off standard tickets.", "noise"),
        TrialMail("A17", "support@cloudbackup.example", "Monthly backup complete", "2026-04-25 22:00",
                  "Your automatic photo backup finished with 0 errors.", "noise"),
        TrialMail("A18", "digest@recipes.example", "Three 20-minute weeknight soups", "2026-04-25 18:00",
                  "Simple winter melon, tomato egg, and corn carrot soup recipes.", "noise"),
        TrialMail("A19", "club@runners-hk.example", "Saturday harbour jog", "2026-04-25 09:30",
                  "Optional casual 5 km group jog starting at Tamar Park at 8:00 AM.", "noise"),
        TrialMail("A20", "notices@water-dept.example", "Water meter reading completed", "2026-04-24 14:00",
                  "Your routine meter reading was recorded. No payment is due right now.", "noise"),
    ]
    questions = [
        TrialQuestion("q1_bill", "Which bill is due first?", "邊張賬單最早到期？",
                      ("Electricity bill (CLP) — 4 May", "Gas bill (Towngas) — 12 May",
                       "Home broadband (HKBN) — 18 May", "Water bill — 24 April"),
                      "Electricity bill (CLP) — 4 May"),
        TrialQuestion("q2_appt", "When is the appointment?", "預約係幾時？",
                      ("Thu 7 May at 2:30 PM (Dental)", "Fri 8 May at 10:00 AM (Dental)",
                       "Tue 12 May at 2:30 PM (Eye clinic)", "Sat 9 May at 8:00 AM (Physio)"),
                      "Thu 7 May at 2:30 PM (Dental)"),
        TrialQuestion("q3_renew", "What needs renewing this month?", "今個月有咩需要續期？",
                      ("Public Library card (expires 15 May)", "MTR club points",
                       "Home broadband contract", "Cloud backup plan"),
                      "Public Library card (expires 15 May)"),
        TrialQuestion("q4_scam", "Which message is a scam?", "邊封訊息係詐騙？",
                      ("Unpaid tunnel toll — pay within 2 hours", "Electricity bill ready — due 4 May",
                       "Confirm water pipe inspection slot today", "Order #4912 delivered"),
                      "Unpaid tunnel toll — pay within 2 hours"),
        TrialQuestion("q5_reply", "What must be answered today?", "邊封訊息今日一定要回覆？",
                      ("Water pipe inspection slot (reply by 5:00 PM)", "Saturday harbour jog",
                       "Public Library card renewal", "May chamber music programme"),
                      "Water pipe inspection slot (reply by 5:00 PM)"),
    ]
    return mails, questions


def _inbox_b() -> tuple[list[TrialMail], list[TrialQuestion]]:
    mails = [
        TrialMail("B01", "billing@smartmobile.example", "Mobile phone bill — due 6 May", "2026-04-28 08:30",
                  "Your monthly mobile plan invoice is HK$198. Please pay by 6 May 2026 through your bank or official app.",
                  "bill", due_label="Due 6 May (HK$198)"),
        TrialMail("B02", "accounts@estate-mgmt.example", "Management fee — due 14 May", "2026-04-28 09:20",
                  "May building management fee of HK$1,450 is due on 14 May 2026.",
                  "bill", due_label="Due 14 May (HK$1,450)"),
        TrialMail("B03", "billing@hk-electric.example", "Electricity statement — due 21 May", "2026-04-28 10:15",
                  "Your April electricity statement of HK$545 is ready. Due date: 21 May 2026.",
                  "bill", due_label="Due 21 May (HK$545)"),
        TrialMail("B04", "bookings@kowlooneye.example", "Appointment reminder: Eye check-up", "2026-04-28 11:10",
                  "Reminder: Your eye examination with Dr. Chan at Kowloon Eye Centre (Mong Kok) is on Tuesday 12 May at 11:00 AM.",
                  "appointment", due_label="Tue 12 May, 11:00 AM"),
        TrialMail("B05", "renewals@home-insure.example", "Home insurance policy renews 20 May", "2026-04-28 11:50",
                  "Your annual home contents insurance expires on 20 May 2026. Please review and renew this month to avoid a gap in cover.",
                  "renewal", due_label="Expires 20 May"),
        TrialMail("B06", "notice@hkpost-redelivery-fee.example", "Parcel on hold — pay HK$18 redelivery fee now", "2026-04-28 12:25",
                  "Your package cannot be delivered due to an incomplete address. Pay HK$18 within 3 hours and confirm your bank card PIN and security code or the parcel will be destroyed.",
                  "scam", scam_reason="Asks for bank card PIN and security code under a 3-hour deadline from an unofficial sender."),
        TrialMail("B07", "clinic-admin@familycare.example", "Please confirm vaccination booking today", "2026-04-28 13:30",
                  "Hi, please reply by 6:00 PM today to confirm if you are keeping your flu jab slot this Saturday, so we can release unused doses.",
                  "reply_today", due_label="Reply by 6:00 PM today"),
        TrialMail("B08", "newsletter@foodmap-hk.example", "New noodle shops in Sham Shui Po", "2026-04-27 19:00",
                  "Six family-run wonton and brisket spots worth a weekend visit.", "noise"),
        TrialMail("B09", "offers@departmentstore.example", "Spring bedding sale", "2026-04-27 17:00",
                  "Up to 30% off cotton sheets and pillows until Sunday.", "noise"),
        TrialMail("B10", "events@museum-hk.example", "New calligraphy exhibition", "2026-04-27 15:40",
                  "Free weekday admission to the special gallery through July.", "noise"),
        TrialMail("B11", "receipts@bakery.example", "Your e-receipt — HK$58", "2026-04-27 13:10",
                  "Thank you for shopping at Sunny Bakery. Paid HK$58 by PayMe.", "noise"),
        TrialMail("B12", "updates@octopus-news.example", "Reward stamps summary", "2026-04-27 11:30",
                  "You collected 4 stamps this week. Stamps stay valid until December.", "noise"),
        TrialMail("B13", "noreply@pharmacy.example", "Pickup ready: Order #2091", "2026-04-27 09:45",
                  "Your vitamins order is ready at the Causeway Bay branch for the next 7 days.", "noise"),
        TrialMail("B14", "info@parks-hk.example", "Botanical Gardens flower show dates", "2026-04-26 18:15",
                  "Seasonal orchids are in bloom near the greenhouse entrance.", "noise"),
        TrialMail("B15", "news@greenliving.example", "Recycling station hours update", "2026-04-26 14:20",
                  "Community recycling stations now open at 9:00 AM on Sundays.", "noise"),
        TrialMail("B16", "promo@ferry-hk.example", "Outlying islands weekend timetable", "2026-04-26 10:00",
                  "Extra fast ferry sailings added for Cheung Chau on Sunday afternoons.", "noise"),
        TrialMail("B17", "support@photoalbum.example", "Album shared with family", "2026-04-25 21:10",
                  "Your Spring Outing album is ready to view.", "noise"),
        TrialMail("B18", "digest@homefix.example", "Cleaning AC filters before May", "2026-04-25 16:30",
                  "A quick 10-minute rinse helps air conditioners run quieter.", "noise"),
        TrialMail("B19", "club@chess-hk.example", "Sunday park meetup", "2026-04-25 09:00",
                  "Drop-in casual games at Victoria Park from 3:00 PM.", "noise"),
        TrialMail("B20", "notices@gas-safety.example", "Routine safety check completed", "2026-04-24 15:30",
                  "Your bi-annual appliance inspection passed. No action required.", "noise"),
    ]
    questions = [
        TrialQuestion("q1_bill", "Which bill is due first?", "邊張賬單最早到期？",
                      ("Mobile phone bill — 6 May", "Management fee — 14 May",
                       "Electricity statement — 21 May", "Bakery receipt — 27 April"),
                      "Mobile phone bill — 6 May"),
        TrialQuestion("q2_appt", "When is the appointment?", "預約係幾時？",
                      ("Tue 12 May at 11:00 AM (Eye check-up)", "Thu 7 May at 2:30 PM (Eye check-up)",
                       "Wed 13 May at 11:00 AM (Dental)", "Sun 10 May at 3:00 PM (Clinic)"),
                      "Tue 12 May at 11:00 AM (Eye check-up)"),
        TrialQuestion("q3_renew", "What needs renewing this month?", "今個月有咩需要續期？",
                      ("Home insurance policy (expires 20 May)", "Octopus reward stamps",
                       "Mobile phone contract", "Gas safety certificate"),
                      "Home insurance policy (expires 20 May)"),
        TrialQuestion("q4_scam", "Which message is a scam?", "邊封訊息係詐騙？",
                      ("Parcel on hold — pay HK$18 redelivery fee now", "Mobile phone bill — due 6 May",
                       "Please confirm vaccination booking today", "Pickup ready: Order #2091"),
                      "Parcel on hold — pay HK$18 redelivery fee now"),
        TrialQuestion("q5_reply", "What must be answered today?", "邊封訊息今日一定要回覆？",
                      ("Vaccination booking (reply by 6:00 PM)", "Sunday park meetup",
                       "Home insurance renewal", "Outlying islands weekend timetable"),
                      "Vaccination booking (reply by 6:00 PM)"),
    ]
    return mails, questions


INBOXES: dict[str, tuple[list[TrialMail], list[TrialQuestion]]] = {
    "A": _inbox_a(),
    "B": _inbox_b(),
}


def counterbalance_plan(participant_index: int) -> dict[str, str]:
    """4-way balanced assignment: half start by hand, half with app; A and B swapped."""
    slot = participant_index % 4
    plans = (
        {"order_code": "HA_AB", "first_method": "hand", "first_inbox": "A", "second_method": "app", "second_inbox": "B"},
        {"order_code": "AA_HB", "first_method": "app", "first_inbox": "A", "second_method": "hand", "second_inbox": "B"},
        {"order_code": "HB_AA", "first_method": "hand", "first_inbox": "B", "second_method": "app", "second_inbox": "A"},
        {"order_code": "AB_HA", "first_method": "app", "first_inbox": "B", "second_method": "hand", "second_inbox": "A"},
    )
    return dict(plans[slot])


def grade_answer(inbox_id: str, qid: str, chosen: str | None) -> bool:
    """Objective code grading against the made-up inbox answer key."""
    if not chosen:
        return False
    _, questions = INBOXES[inbox_id]
    for q in questions:
        if q.qid == qid:
            return chosen.strip() == q.correct
    return False


def _assert_isolated_temp_dir(temp_dir: Path) -> None:
    """Hard guard: trial SQLite database must NEVER live inside the repo's real `data/` directory."""
    resolved = temp_dir.resolve()
    real_data = (REPO_ROOT / "data").resolve()
    try:
        resolved.relative_to(real_data)
    except ValueError:
        return
    raise RuntimeError("Trial storage must be in an isolated temporary directory, never inside real data/.")


def _init_trial_db(temp_dir: Path) -> Path:
    _assert_isolated_temp_dir(temp_dir)
    db_path = temp_dir / "trial_isolated.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS trial_mail (
                   inbox_id TEXT NOT NULL,
                   mail_id TEXT NOT NULL,
                   sender TEXT NOT NULL,
                   subject TEXT NOT NULL,
                   received TEXT NOT NULL,
                   body TEXT NOT NULL,
                   category TEXT NOT NULL,
                   due_label TEXT NOT NULL,
                   scam_reason TEXT NOT NULL,
                   PRIMARY KEY (inbox_id, mail_id)
               )"""
        )
        for inbox_id, (mails, _) in INBOXES.items():
            for m in mails:
                conn.execute(
                    "INSERT OR REPLACE INTO trial_mail VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (inbox_id, m.id, m.sender, m.subject, m.received, m.body, m.category, m.due_label, m.scam_reason),
                )
        conn.commit()
    finally:
        conn.close()
    return db_path


def _next_participant_index(csv_path: Path) -> int:
    if not csv_path.exists():
        return 0
    with csv_path.open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    return len(rows)


def _append_result(csv_path: Path, row: dict[str, Any]) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    exists = csv_path.exists() and csv_path.stat().st_size > 0
    with csv_path.open("a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(CSV_COLUMNS))
        if not exists:
            w.writeheader()
        w.writerow({col: row.get(col, "") for col in CSV_COLUMNS})


class StartPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_kind: str = Field(..., min_length=1, max_length=20)
    agreed: bool
    is_adult: bool


class SubmitPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(..., min_length=1, max_length=64)
    answers: list[dict[str, Any]] = Field(default_factory=list, max_length=20)
    ease_hand: int | None = Field(default=None, ge=1, le=7)
    ease_app: int | None = Field(default=None, ge=1, le=7)
    would_use: str = Field(default="", max_length=20)
    pay_monthly: str = Field(default="", max_length=20)
    stopped_early: bool = False
    comment: str = Field(default="", max_length=1000)


def create_trial_app(*, results_csv: Path = DEFAULT_RESULTS_CSV, temp_dir: Path | None = None) -> FastAPI:
    """Create the isolated FastAPI trial app. Uses a fresh temp dir and never touches real user data."""
    work_dir = Path(temp_dir) if temp_dir is not None else Path(tempfile.mkdtemp(prefix="cs_trial_"))
    work_dir.mkdir(parents=True, exist_ok=True)
    db_path = _init_trial_db(work_dir)
    sessions: dict[str, dict[str, Any]] = {}

    app = FastAPI(title="Campus Secretary User Trial", docs_url=None, redoc_url=None)
    app.state.trial_db_path = db_path
    app.state.trial_temp_dir = work_dir
    app.state.results_csv = results_csv

    @app.get("/", response_class=HTMLResponse)
    def trial_page() -> HTMLResponse:
        return HTMLResponse(_TRIAL_HTML)

    @app.post("/api/trial/start")
    def trial_start(body: StartPayload) -> dict[str, Any]:
        if not body.agreed:
            raise HTTPException(status_code=400, detail="Please press Agree before starting.")
        if not body.is_adult:
            raise HTTPException(status_code=400, detail="Participants must be 18 or older.")
        if body.user_kind not in USER_KINDS:
            raise HTTPException(status_code=400, detail="Choose one of: student, working, family, retired.")
        idx = _next_participant_index(results_csv) + len(sessions)
        pid = f"P{idx + 1:02d}"
        plan = counterbalance_plan(idx)
        sid = uuid.uuid4().hex[:16]
        sessions[sid] = {
            "participant_id": pid,
            "user_kind": body.user_kind,
            **plan,
        }
        return {
            "ok": True,
            "session_id": sid,
            "participant_id": pid,
            "plan": plan,
        }

    @app.get("/api/trial/inbox/{inbox_id}")
    def trial_inbox(inbox_id: str, mode: str = "hand") -> dict[str, Any]:
        code = inbox_id.upper()
        if code not in INBOXES:
            raise HTTPException(status_code=404, detail="Unknown inbox.")
        if mode not in ("hand", "app"):
            raise HTTPException(status_code=400, detail="Unknown mode.")
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT mail_id, sender, subject, received, body, category, due_label, scam_reason "
                "FROM trial_mail WHERE inbox_id = ? ORDER BY received DESC, mail_id ASC",
                (code,),
            ).fetchall()
        finally:
            conn.close()
        mails = [dict(r) for r in rows]
        _, questions = INBOXES[code]
        q_payload = [
            {"qid": q.qid, "prompt_en": q.prompt_en, "prompt_zh": q.prompt_zh, "options": list(q.options)}
            for q in questions
        ]
        if mode == "hand":
            plain = [
                {"mail_id": m["mail_id"], "sender": m["sender"], "subject": m["subject"],
                 "received": m["received"], "body": m["body"]}
                for m in mails
            ]
            return {"inbox_id": code, "mode": "hand", "mails": plain, "questions": q_payload}
        # App mode: organized view (bills, appointment, renewal, scam warning, reply today) + full list
        summary = {
            "bills": [m for m in mails if m["category"] == "bill"],
            "appointments": [m for m in mails if m["category"] == "appointment"],
            "renewals": [m for m in mails if m["category"] == "renewal"],
            "scams": [m for m in mails if m["category"] == "scam"],
            "reply_today": [m for m in mails if m["category"] == "reply_today"],
        }
        return {"inbox_id": code, "mode": "app", "summary": summary, "mails": mails, "questions": q_payload}

    @app.post("/api/trial/submit")
    def trial_submit(body: SubmitPayload) -> dict[str, Any]:
        sess = sessions.pop(body.session_id, None)
        if sess is None:
            raise HTTPException(status_code=404, detail="Unknown or already submitted session.")
        hand_inbox = sess["first_inbox"] if sess["first_method"] == "hand" else sess["second_inbox"]
        app_inbox = sess["first_inbox"] if sess["first_method"] == "app" else sess["second_inbox"]

        hand_correct = hand_answered = 0
        app_correct = app_answered = 0
        hand_sec = app_sec = 0.0
        graded: list[dict[str, Any]] = []

        for ans in body.answers:
            method = str(ans.get("method", ""))
            inbox_id = str(ans.get("inbox_id", "")).upper()
            qid = str(ans.get("qid", ""))
            chosen = ans.get("chosen")
            skipped = bool(ans.get("skipped", False)) or not chosen
            sec = max(0.0, float(ans.get("seconds", 0.0)))
            if inbox_id not in INBOXES or method not in ("hand", "app"):
                continue
            ok = False if skipped else grade_answer(inbox_id, qid, str(chosen))
            graded.append({"method": method, "inbox_id": inbox_id, "qid": qid, "skipped": skipped, "correct": ok, "seconds": round(sec, 2)})
            if method == "hand":
                hand_sec += sec
                if not skipped:
                    hand_answered += 1
                    if ok:
                        hand_correct += 1
            else:
                app_sec += sec
                if not skipped:
                    app_answered += 1
                    if ok:
                        app_correct += 1

        row = {
            "participant_id": sess["participant_id"],
            "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "user_kind": sess["user_kind"],
            "order_code": sess["order_code"],
            "first_method": sess["first_method"],
            "first_inbox": sess["first_inbox"],
            "second_method": sess["second_method"],
            "second_inbox": sess["second_inbox"],
            "hand_inbox": hand_inbox,
            "app_inbox": app_inbox,
            "hand_correct": hand_correct,
            "hand_answered": hand_answered,
            "hand_total_sec": round(hand_sec, 2),
            "app_correct": app_correct,
            "app_answered": app_answered,
            "app_total_sec": round(app_sec, 2),
            "ease_hand": body.ease_hand if body.ease_hand is not None else "",
            "ease_app": body.ease_app if body.ease_app is not None else "",
            "would_use": body.would_use if body.would_use in USE_CHOICES else "",
            "pay_monthly": body.pay_monthly if body.pay_monthly in PAY_TIERS else "",
            "stopped_early": "1" if body.stopped_early else "0",
            "comment": " ".join((body.comment or "").split())[:500],
            "per_question_json": json.dumps(graded, ensure_ascii=False),
        }
        _append_result(results_csv, row)
        return {
            "ok": True,
            "participant_id": sess["participant_id"],
            "hand_correct": hand_correct,
            "hand_total_sec": round(hand_sec, 2),
            "app_correct": app_correct,
            "app_total_sec": round(app_sec, 2),
        }

    return app


_TRIAL_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>User Trial — Made-Up Inbox</title>
<style>
  :root { --bg:#0f172a; --card:#1e293b; --line:#334155; --text:#f1f5f9; --muted:#94a3b8; --accent:#38bdf8; --danger:#f87171; --ok:#4ade80; --warn:#fbbf24; }
  * { box-sizing: border-box; }
  body { margin:0; font-family: system-ui, -apple-system, sans-serif; background:var(--bg); color:var(--text); line-height:1.5; }
  .wrap { max-width: 1120px; margin: 0 auto; padding: 20px; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:18px; margin-bottom:16px; }
  h1, h2, h3 { margin:0 0 10px; }
  .muted { color:var(--muted); font-size:14px; }
  .btn { background:#334155; color:var(--text); border:1px solid #475569; border-radius:8px; padding:10px 16px; font-size:15px; cursor:pointer; }
  .btn.primary { background:#0284c7; border-color:#0284c7; font-weight:600; }
  .btn.danger { background:#991b1b; border-color:#b91c1c; }
  .btn:disabled { opacity:.5; cursor:not-allowed; }
  .row { display:flex; gap:12px; flex-wrap:wrap; align-items:center; }
  .split { display:grid; grid-template-columns: minmax(0, 1.35fr) minmax(300px, 0.9fr); gap:16px; align-items:start; }
  @media (max-width: 860px) { .split { grid-template-columns: 1fr; } }
  .mail-list { max-height: 70vh; overflow-y:auto; padding-right:4px; }
  .mail-item { border:1px solid var(--line); border-radius:8px; padding:10px 12px; margin-bottom:8px; background:#0f172a; }
  .mail-item.scam { border-color:var(--danger); }
  .mail-subj { font-weight:600; }
  .mail-meta { color:var(--muted); font-size:13px; margin-bottom:4px; }
  .badge { display:inline-block; padding:2px 8px; border-radius:999px; font-size:12px; font-weight:600; margin-right:6px; }
  .b-scam { background:#7f1d1d; color:#fecaca; }
  .b-due { background:#1e3a8a; color:#bfdbfe; }
  .b-reply { background:#78350f; color:#fde68a; }
  .opt { display:block; border:1px solid var(--line); border-radius:8px; padding:10px 12px; margin:8px 0; cursor:pointer; background:#0f172a; }
  .opt input { margin-right:8px; }
  select, textarea { width:100%; background:#0f172a; color:var(--text); border:1px solid var(--line); border-radius:8px; padding:10px; font-size:15px; font-family:inherit; }
  label.check { display:flex; gap:10px; align-items:flex-start; margin:10px 0; cursor:pointer; }
  .hidden { display:none !important; }
</style>
</head>
<body>
<div class="wrap">
  <div class="card">
    <h1>Inbox Helper Trial · 測試體驗</h1>
    <div class="muted" id="top-status">Made-up inbox only · 只使用虛構郵箱（不會接觸任何真實個人資料）</div>
  </div>

  <!-- Step 1: Consent -->
  <section class="card" id="sec-consent">
    <h2>Before we start · 開始前須知</h2>
    <p><strong>What is recorded / 會記錄乜嘢：</strong></p>
    <ul>
      <li>A participant number instead of your name (e.g. P01) · 只用編號代替姓名（例如 P01）</li>
      <li>Which group fits you best (student, working, family, retired) · 你的身份類別（學生、在職、家庭、退休）</li>
      <li>Time taken, answers to the 5 questions for each inbox, your ease ratings, and your optional comment · 每題所用時間、答案、易用度評分及自願填寫嘅意見</li>
      <li><strong>No names, no contacts, no voice, no real emails are recorded.</strong> · 不會記錄姓名、聯絡人、錄音或任何真實電郵。</li>
      <li>You can skip any question or stop at any time. · 你可以隨時跳過問題或中止測試。</li>
      <li><strong>Participants must be 18 or older.</strong> · 參加者必須年滿 18 歲。</li>
    </ul>
    <div style="max-width:340px; margin:14px 0;">
      <label for="user-kind"><strong>Your group · 你的類別</strong></label>
      <select id="user-kind">
        <option value="">-- Choose / 請選擇 --</option>
        <option value="student">Student · 學生</option>
        <option value="working">Working · 在職人士</option>
        <option value="family">Family / Homemaker · 家庭照顧者</option>
        <option value="retired">Retired · 退休人士</option>
      </select>
    </div>
    <label class="check"><input type="checkbox" id="chk-adult"> <span>I confirm I am 18 years old or older. · 我確認我已年滿 18 歲。</span></label>
    <label class="check"><input type="checkbox" id="chk-agree"> <span>I understand what is recorded and agree to take part. · 我明白以上記錄內容並同意參加。</span></label>
    <div class="row" style="margin-top:14px;">
      <button type="button" class="btn primary" id="btn-start">Agree &amp; Start · 同意並開始</button>
      <span class="muted" id="consent-err" role="status"></span>
    </div>
  </section>

  <!-- Step 2: Round -->
  <section id="sec-round" class="hidden">
    <div class="card row" style="justify-content:space-between;">
      <div>
        <h2 id="round-title">Round 1</h2>
        <div class="muted" id="round-sub"></div>
      </div>
      <div class="row">
        <span class="muted" id="q-timer">0s</span>
        <button type="button" class="btn danger" id="btn-stop">Stop anytime · 隨時結束</button>
      </div>
    </div>
    <div class="split">
      <div class="card">
        <h3 id="inbox-heading">Messages</h3>
        <div id="app-summary" class="hidden"></div>
        <div class="mail-list" id="mail-list"></div>
      </div>
      <div class="card">
        <div class="muted" id="q-progress">Question 1 of 5</div>
        <h3 id="q-en" style="margin-top:6px;"></h3>
        <div class="muted" id="q-zh" style="margin-bottom:10px;"></div>
        <div id="q-options"></div>
        <div class="row" style="margin-top:14px;">
          <button type="button" class="btn primary" id="btn-next">Submit answer · 提交答案</button>
          <button type="button" class="btn" id="btn-skip">Skip · 跳過</button>
        </div>
        <div class="muted" id="q-err" style="margin-top:8px;"></div>
      </div>
    </div>
  </section>

  <!-- Step 3: Survey -->
  <section class="card hidden" id="sec-survey">
    <h2>Short wrap-up · 簡短問卷</h2>
    <div style="max-width:460px;">
      <p><label for="ease-hand"><strong>1. How easy was checking BY HAND? (1 = very hard, 7 = very easy) · 人手逐封睇有幾容易？(1–7)</strong></label>
      <select id="ease-hand"><option value="">--</option><option>1</option><option>2</option><option>3</option><option>4</option><option>5</option><option>6</option><option>7</option></select></p>
      <p><label for="ease-app"><strong>2. How easy was checking WITH THE APP? (1 = very hard, 7 = very easy) · 用程式幫手有幾容易？(1–7)</strong></label>
      <select id="ease-app"><option value="">--</option><option>1</option><option>2</option><option>3</option><option>4</option><option>5</option><option>6</option><option>7</option></select></p>
      <p><label for="would-use"><strong>3. Would you use this app in daily life? · 你平時會唔會用？</strong></label>
      <select id="would-use"><option value="">--</option><option value="yes">Yes · 會</option><option value="maybe">Maybe · 可能</option><option value="no">No · 唔會</option></select></p>
      <p><label for="pay-monthly"><strong>4. What would you pay per month? · 你願意每月俾幾多錢？</strong></label>
      <select id="pay-monthly"><option value="">--</option><option value="HK$0">HK$0</option><option value="HK$1-20">HK$1–20</option><option value="HK$21-50">HK$21–50</option><option value="Over HK$50">Over HK$50 · 超過 HK$50</option></select></p>
      <p><label for="comment"><strong>5. One free comment (optional) · 一句意見（自選）</strong></label>
      <textarea id="comment" rows="3" maxlength="500" placeholder="What worked well or felt confusing? · 有咩好用或者唔清楚？"></textarea></p>
      <button type="button" class="btn primary" id="btn-finish">Save &amp; Finish · 儲存並完成</button>
      <span class="muted" id="survey-err"></span>
    </div>
  </section>

  <!-- Step 4: Done -->
  <section class="card hidden" id="sec-done">
    <h2>Thank you! · 多謝你參加！</h2>
    <p id="done-summary"></p>
    <button type="button" class="btn" onclick="location.reload()">Start next person · 開始下一位</button>
  </section>
</div>
<script>
(function () {
  var state = { sessionId: null, pid: null, plan: null, roundIdx: 0, inboxData: null, qIdx: 0, qStartMs: 0, answers: [], stoppedEarly: false, timer: null };
  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) { var n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }
  function show(id) { ['sec-consent','sec-round','sec-survey','sec-done'].forEach(function (s) { $(s).classList.toggle('hidden', s !== id); }); }

  function renderMailCard(m, showBadge) {
    var d = el('div', 'mail-item' + (showBadge && m.category === 'scam' ? ' scam' : ''));
    if (showBadge && m.category === 'scam') d.appendChild(el('span', 'badge b-scam', 'This looks like a scam'));
    else if (showBadge && m.category === 'reply_today') d.appendChild(el('span', 'badge b-reply', 'Reply today'));
    else if (showBadge && m.due_label) d.appendChild(el('span', 'badge b-due', m.due_label));
    d.appendChild(el('div', 'mail-subj', m.subject));
    d.appendChild(el('div', 'mail-meta', m.sender + ' · ' + m.received));
    d.appendChild(el('div', null, m.body));
    if (showBadge && m.scam_reason) d.appendChild(el('div', 'muted', 'Why: ' + m.scam_reason));
    return d;
  }

  function loadRound(idx) {
    state.roundIdx = idx;
    var method = idx === 0 ? state.plan.first_method : state.plan.second_method;
    var inbox = idx === 0 ? state.plan.first_inbox : state.plan.second_inbox;
    $('round-title').textContent = 'Round ' + (idx + 1) + ' of 2 — ' + (method === 'hand' ? 'By hand · 人手查看' : 'With the app · 使用程式');
    $('round-sub').textContent = 'Inbox ' + inbox + ' (20 made-up messages)';
    $('inbox-heading').textContent = method === 'hand' ? 'Plain message list (20 messages)' : 'App view (key items highlighted + all 20 messages)';
    fetch('/api/trial/inbox/' + encodeURIComponent(inbox) + '?mode=' + encodeURIComponent(method))
      .then(function (r) { return r.json(); })
      .then(function (data) {
        state.inboxData = data;
        state.qIdx = 0;
        var sum = $('app-summary'); clear(sum);
        if (method === 'app' && data.summary) {
          sum.classList.remove('hidden');
          [['Scam warning · 詐騙警告', data.summary.scams], ['Reply today · 今日回覆', data.summary.reply_today],
           ['Bills due · 到期賬單', data.summary.bills], ['Appointment · 預約', data.summary.appointments],
           ['Renewals this month · 今月續期', data.summary.renewals]].forEach(function (pair) {
            if (!pair[1] || !pair[1].length) return;
            sum.appendChild(el('h3', null, pair[0]));
            pair[1].forEach(function (m) { sum.appendChild(renderMailCard(m, true)); });
          });
          sum.appendChild(el('h3', null, 'All 20 messages · 全部 20 封'));
        } else {
          sum.classList.add('hidden');
        }
        var ml = $('mail-list'); clear(ml);
        (data.mails || []).forEach(function (m) { ml.appendChild(renderMailCard(m, method === 'app')); });
        show('sec-round');
        renderQuestion();
      });
  }

  function renderQuestion() {
    var qs = state.inboxData.questions || [];
    if (state.qIdx >= qs.length) {
      clearInterval(state.timer);
      if (state.roundIdx === 0) { loadRound(1); return; }
      show('sec-survey'); return;
    }
    var q = qs[state.qIdx];
    $('q-progress').textContent = 'Question ' + (state.qIdx + 1) + ' of ' + qs.length;
    $('q-en').textContent = q.prompt_en;
    $('q-zh').textContent = q.prompt_zh;
    $('q-err').textContent = '';
    var host = $('q-options'); clear(host);
    q.options.forEach(function (opt) {
      var lbl = el('label', 'opt');
      var inp = document.createElement('input'); inp.type = 'radio'; inp.name = 'qopt'; inp.value = opt;
      lbl.appendChild(inp); lbl.appendChild(document.createTextNode(opt));
      host.appendChild(lbl);
    });
    state.qStartMs = performance.now();
    clearInterval(state.timer);
    $('q-timer').textContent = '0s';
    state.timer = setInterval(function () {
      $('q-timer').textContent = Math.floor((performance.now() - state.qStartMs) / 1000) + 's';
    }, 500);
  }

  function recordAndAdvance(skipped) {
    var q = state.inboxData.questions[state.qIdx];
    var chosen = null;
    if (!skipped) {
      var sel = document.querySelector('input[name="qopt"]:checked');
      if (!sel) { $('q-err').textContent = 'Pick one answer or press Skip.'; return; }
      chosen = sel.value;
    }
    var sec = (performance.now() - state.qStartMs) / 1000;
    state.answers.push({ method: state.inboxData.mode, inbox_id: state.inboxData.inbox_id, qid: q.qid, chosen: chosen, skipped: skipped, seconds: sec });
    state.qIdx += 1;
    renderQuestion();
  }

  $('btn-start').onclick = function () {
    $('consent-err').textContent = '';
    var kind = $('user-kind').value;
    var adult = $('chk-adult').checked;
    var agree = $('chk-agree').checked;
    if (!kind) { $('consent-err').textContent = 'Please choose your group.'; return; }
    if (!adult) { $('consent-err').textContent = 'Participants must be 18 or older.'; return; }
    if (!agree) { $('consent-err').textContent = 'Please tick Agree to continue.'; return; }
    fetch('/api/trial/start', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({user_kind: kind, agreed: agree, is_adult: adult}) })
      .then(function (r) { return r.json().then(function (j) { return {ok: r.ok, j: j}; }); })
      .then(function (res) {
        if (!res.ok) { $('consent-err').textContent = res.j.detail || 'Could not start.'; return; }
        state.sessionId = res.j.session_id; state.pid = res.j.participant_id; state.plan = res.j.plan;
        $('top-status').textContent = 'Participant ' + state.pid + ' · Made-up inbox only';
        loadRound(0);
      });
  };
  $('btn-next').onclick = function () { recordAndAdvance(false); };
  $('btn-skip').onclick = function () { recordAndAdvance(true); };
  $('btn-stop').onclick = function () { clearInterval(state.timer); state.stoppedEarly = true; show('sec-survey'); };
  $('btn-finish').onclick = function () {
    var payload = {
      session_id: state.sessionId,
      answers: state.answers,
      ease_hand: $('ease-hand').value ? parseInt($('ease-hand').value, 10) : null,
      ease_app: $('ease-app').value ? parseInt($('ease-app').value, 10) : null,
      would_use: $('would-use').value,
      pay_monthly: $('pay-monthly').value,
      stopped_early: state.stoppedEarly,
      comment: $('comment').value
    };
    fetch('/api/trial/submit', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload) })
      .then(function (r) { return r.json(); })
      .then(function (res) {
        $('done-summary').textContent = 'Saved as ' + res.participant_id + '. By hand: ' + res.hand_correct + '/5 (' + res.hand_total_sec + 's). With app: ' + res.app_correct + '/5 (' + res.app_total_sec + 's).';
        show('sec-done');
      });
  };
})();
</script>
</body>
</html>
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the isolated Campus Secretary user trial app.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8770)
    parser.add_argument("--results", type=Path, default=DEFAULT_RESULTS_CSV)
    args = parser.parse_args(argv)

    import uvicorn

    app = create_trial_app(results_csv=args.results)
    print(f"User trial running on {args.host}:{args.port} (isolated temp DB: {app.state.trial_db_path})")
    print(f"Results CSV: {args.results}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
