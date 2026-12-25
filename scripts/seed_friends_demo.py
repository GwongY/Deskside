"""Seed two simulated friend databases: data/sim_ada.db and data/sim_ben.db.

Refuses real database paths (data/secretary.db, data/finance.db).
Prints the two commands to start both dashboards on ports 8765/8766 (friend ports 8770/8771).
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from secretary.domain import ItemRow
from secretary.friends import store as fstore
from secretary.store import repo
from secretary.store.db import connect

HK = ZoneInfo("Asia/Hong_Kong")
ROOT = Path(__file__).resolve().parent.parent


def _refuse_real(path: Path) -> None:
    name = path.name.lower()
    if name in ("secretary.db", "finance.db"):
        raise SystemExit(f"Refusing to touch real database: {path}")


def seed_pair(ada_path: Path, ben_path: Path) -> None:
    _refuse_real(ada_path)
    _refuse_real(ben_path)
    now = datetime(2026, 12, 25, 12, 0, tzinfo=HK)

    # Ada: simulated label, two competitions, busy mornings so two afternoon gaps overlap with Ben
    conn_a = connect(ada_path)
    try:
        src = repo.upsert_source(conn_a, "outlook", "outlook:sim@example.com")
        r1, _ = repo.insert_raw_item(conn_a, source_id=src, external_id="ada-c1", title="Hackathon A",
                                     body_text="Simulated hackathon A", url=None, fetched_at=now, label="simulated")
        i1 = repo.insert_item(conn_a, r1, ItemRow(type="opportunity", title="Hackathon A", evidence_quote="Simulated hackathon A"), now=now)
        repo.insert_opportunity(conn_a, item_id=i1, name="HK Student Hackathon", organiser="Sim Org", status="interested")
        r2, _ = repo.insert_raw_item(conn_a, source_id=src, external_id="ada-c2", title="AI Challenge",
                                     body_text="Simulated AI challenge", url=None, fetched_at=now, label="simulated")
        i2 = repo.insert_item(conn_a, r2, ItemRow(type="opportunity", title="AI Challenge", evidence_quote="Simulated AI challenge"), now=now)
        repo.insert_opportunity(conn_a, item_id=i2, name="AI Agents Challenge", organiser="Sim Org", status="registered")
        fid = fstore.create_friend(conn_a, name="Ben", address="http://127.0.0.1:8771", now=now,
                                   status="active", local_confirmed=True, peer_confirmed=True)
        fstore.create_plan(conn_a, friend_id=fid, title="Project kickoff", when_at="2026-12-29 15:00",
                           notes="Simulated shared plan", now=now, local_confirmed=True, peer_confirmed=False)
    finally:
        conn_a.close()

    conn_b = connect(ben_path)
    try:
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
