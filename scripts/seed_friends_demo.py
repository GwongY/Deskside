"""Seed two simulated friend databases: data/sim_ada.db and data/sim_ben.db.

Refuses real database paths (data/secretary.db, data/finance.db).
Saves distinct timetables with exactly TWO shared free gaps (09:00-21:00) over the next week:
  - 2026-12-26 14:00-16:00 HKT
  - 2026-12-28 15:00-17:00 HKT
Prints the two commands to start both dashboards on ports 8765/8766 (friend ports 8770/8771).
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from secretary.domain import ItemRow, Opportunity
from secretary.friends import store as fstore
from secretary.store import repo
from secretary.store.db import connect

HK = ZoneInfo("Asia/Hong_Kong")
ROOT = Path(__file__).resolve().parent.parent


def _refuse_real(path: Path) -> None:
    if path.name.lower() in ("secretary.db", "finance.db"):
        raise SystemExit(f"Refusing to touch real database: {path}")


def _make_ics(events: list[tuple[str, str, str, str]]) -> bytes:
    """Build a minimal valid UTC ICS from `(uid, start_utc, end_utc, summary)` tuples."""
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//CampusSecretary//Sim//EN"]
    for uid, s, e, summary in events:
        lines += [
            "BEGIN:VEVENT",
            f"UID:{uid}",
            f"DTSTART:{s}",
            f"DTEND:{e}",
            f"SUMMARY:{summary}",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


# HKT = UTC+8. Window: 2026-12-25..2026-12-31 (09:00-21:00 HKT = 01:00-13:00 UTC).
# Ada is free ONLY: 2026-12-26 14:00-16:00 (06:00-08:00Z), 2026-12-28 15:00-17:00 (07:00-09:00Z), 2026-12-29 10:00-12:00 (02:00-04:00Z)
# Ben is free ONLY: 2026-12-26 14:00-16:00 (06:00-08:00Z), 2026-12-28 15:00-17:00 (07:00-09:00Z), 2026-12-30 10:00-12:00 (02:00-04:00Z)
# -> Exactly TWO shared free gaps!
def _ada_events() -> list[tuple[str, str, str, str]]:
    ev = []
    for day in range(25, 32):
        d = f"202612{day:02d}"
        if day == 26:
            ev += [(f"a-{d}-1", f"{d}T010000Z", f"{d}T060000Z", "Ada AM"), (f"a-{d}-2", f"{d}T080000Z", f"{d}T130000Z", "Ada PM")]
        elif day == 28:
            ev += [(f"a-{d}-1", f"{d}T010000Z", f"{d}T070000Z", "Ada AM"), (f"a-{d}-2", f"{d}T090000Z", f"{d}T130000Z", "Ada PM")]
        elif day == 29:
            ev += [(f"a-{d}-1", f"{d}T010000Z", f"{d}T020000Z", "Ada Early"), (f"a-{d}-2", f"{d}T040000Z", f"{d}T130000Z", "Ada Rest")]
        else:
            ev.append((f"a-{d}-all", f"{d}T010000Z", f"{d}T130000Z", "Ada Busy"))
    return ev


def _ben_events() -> list[tuple[str, str, str, str]]:
    ev = []
    for day in range(25, 32):
        d = f"202612{day:02d}"
        if day == 26:
            ev += [(f"b-{d}-1", f"{d}T010000Z", f"{d}T060000Z", "Ben AM"), (f"b-{d}-2", f"{d}T080000Z", f"{d}T130000Z", "Ben PM")]
        elif day == 28:
            ev += [(f"b-{d}-1", f"{d}T010000Z", f"{d}T070000Z", "Ben AM"), (f"b-{d}-2", f"{d}T090000Z", f"{d}T130000Z", "Ben PM")]
        elif day == 30:
            ev += [(f"b-{d}-1", f"{d}T010000Z", f"{d}T020000Z", "Ben Early"), (f"b-{d}-2", f"{d}T040000Z", f"{d}T130000Z", "Ben Rest")]
        else:
            ev.append((f"b-{d}-all", f"{d}T010000Z", f"{d}T130000Z", "Ben Busy"))
    return ev


def seed_pair(ada_path: Path, ben_path: Path) -> None:
    _refuse_real(ada_path)
    _refuse_real(ben_path)
    now = datetime(2026, 12, 25, 12, 0, tzinfo=HK)

    ada_ev = _ada_events()
    conn_a = connect(ada_path)
    try:
        repo.save_timetable(conn_a, _make_ics(ada_ev), event_count=len(ada_ev), now=now)
        src = repo.upsert_source(conn_a, "outlook", "outlook:sim@example.com")
        r1, _ = repo.insert_raw_item(conn_a, source_id=src, external_id="ada-c1", title="Hackathon A",
                                     body_text="Simulated hackathon A", url=None, fetched_at=now, label="simulated")
        i1 = repo.insert_item(conn_a, r1, ItemRow(type="opportunity", title="Hackathon A", evidence_quote="Simulated hackathon A"), now=now)
        repo.insert_opportunity(conn_a, Opportunity(item_id=i1, name="HK Student Hackathon", organiser="Sim Org", status="interested"))
        r2, _ = repo.insert_raw_item(conn_a, source_id=src, external_id="ada-c2", title="AI Challenge",
                                     body_text="Simulated AI challenge", url=None, fetched_at=now, label="simulated")
        i2 = repo.insert_item(conn_a, r2, ItemRow(type="opportunity", title="AI Challenge", evidence_quote="Simulated AI challenge"), now=now)
        repo.insert_opportunity(conn_a, Opportunity(item_id=i2, name="AI Agents Challenge", organiser="Sim Org", status="registered"))
        fid = fstore.create_friend(conn_a, name="Ben", address="http://127.0.0.1:8771", now=now,
                                   status="active", local_confirmed=True, peer_confirmed=True)
        fstore.create_plan(conn_a, friend_id=fid, title="Project kickoff", when_at="2026-12-26 14:00",
                           notes="Simulated shared plan", now=now, local_confirmed=True, peer_confirmed=False)
    finally:
        conn_a.close()

    ben_ev = _ben_events()
    conn_b = connect(ben_path)
    try:
        repo.save_timetable(conn_b, _make_ics(ben_ev), event_count=len(ben_ev), now=now)
        fstore.create_friend(conn_b, name="Ada", address="http://127.0.0.1:8770", now=now,
                             status="active", local_confirmed=True, peer_confirmed=True)
    finally:
        conn_b.close()


def main() -> None:
    ada = ROOT / "data" / "sim_ada.db"
    ben = ROOT / "data" / "sim_ben.db"
    seed_pair(ada, ben)
    print(f"Seeded {ada} and {ben}.")
    print("Start Ada: $env:DB_PATH='data/sim_ada.db'; $env:FRIENDS_ENABLED='true'; $env:FRIENDS_PORT='8770'; .venv\\Scripts\\python -m secretary dashboard")
    print("Start Ben: $env:DB_PATH='data/sim_ben.db'; $env:FRIENDS_ENABLED='true'; $env:FRIENDS_PORT='8771'; .venv\\Scripts\\python -c \"from secretary.dashboard.app import serve_dashboard; from secretary.config import Settings; serve_dashboard('data/sim_ben.db', port=8766, settings=Settings())\"")


if __name__ == "__main__":
    main()
