"""Offline tests for one-click Friends & AI Groups enable toggles."""
from __future__ import annotations

from pathlib import Path

from starlette.testclient import TestClient

from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.store.db import connect

MUT_HEADERS = {
    "Origin": "http://127.0.0.1:8765",
    "X-Secretary-Request": "1",
    "Content-Type": "application/json",
}


def test_friends_and_ai_groups_toggle_routes(tmp_path: Path) -> None:
    db_path = tmp_path / "toggle.db"
    settings = Settings(
        db_path=db_path,
        llm_base_url="http://127.0.0.1:1/v1",
        friends_enabled=False,
        ai_room_enabled=False,
        offline_mode=True,  # keeps listener ports closed during offline test
        _env_file=None,
    )
    app = create_dashboard_app(db_path, settings=settings)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        # Initially off
        assert client.get("/api/friends").json()["enabled"] is False
        assert client.get("/api/ai-groups").json()["enabled"] is False

        # Toggle Friends ON & OFF
        r1 = client.post("/api/friends/toggle", headers=MUT_HEADERS, json={"enabled": True})
        assert r1.status_code == 200
        assert r1.json()["enabled"] is True
        assert client.get("/api/friends").json()["enabled"] is True

        r2 = client.post("/api/friends/toggle", headers=MUT_HEADERS, json={"enabled": False})
        assert r2.status_code == 200
        assert r2.json()["enabled"] is False

        # Toggle AI Groups ON & OFF
        r3 = client.post("/api/ai-groups/toggle", headers=MUT_HEADERS, json={"enabled": True})
        assert r3.status_code == 200
        assert r3.json()["enabled"] is True
        assert client.get("/api/ai-groups").json()["enabled"] is True

        # Persisted as override.* in setting table
        conn = connect(db_path)
        try:
            rows = dict(
                conn.execute(
                    "SELECT key, value FROM setting WHERE key IN ('override.friends_enabled', 'override.ai_room_enabled')"
                ).fetchall()
            )
            assert rows["override.friends_enabled"] == "false"
            assert rows["override.ai_room_enabled"] == "true"
        finally:
            conn.close()


def test_toggle_blocked_without_mutation_header(tmp_path: Path) -> None:
    db_path = tmp_path / "toggle_guard.db"
    settings = Settings(db_path=db_path, llm_base_url="http://127.0.0.1:1/v1", _env_file=None)
    app = create_dashboard_app(db_path, settings=settings)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        bad = {"Origin": "https://evil.example"}
        assert client.post("/api/friends/toggle", headers=bad, json={"enabled": True}).status_code == 403
        assert client.post("/api/ai-groups/toggle", headers=bad, json={"enabled": True}).status_code == 403
