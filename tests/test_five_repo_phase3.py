"""Offline unit tests for Five-Repo Upgrades Phase 3 (U1.4, U1.5, U3, U4.1)."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pymupdf
import pytest

from secretary.__main__ import format_plain_status
from secretary.collectors import notes_cortex
from secretary.collectors.desktop.policy import DesktopControl, Rect
from secretary.collectors.desktop.vision_guard import (
    CaptureRefusedError,
    FrameStamp,
    build_t3_highlight_cue,
    crop_aim_region,
    is_frame_fresh,
    map_refined_point,
    redact_password_boxes,
)
from secretary.collectors.notes_hybrid import (
    cosine_similarity_int8,
    dequantize_int8,
    is_loopback_embed_url,
    make_local_embedder,
    quantize_int8,
    rrf_merge,
    search_passages_hybrid,
    upsert_chunk_embedding,
)
from secretary.config import Settings
from secretary.store.db import connect


def _make_white_png(w: int = 200, h: int = 120) -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, w, h), False)
    pix.clear_with(255)
    return pix.tobytes("png")


# ---------------------------------------------------------------------------
# U1.4 — Password-field blackout, frame-timestamp staleness, two-stage aiming
# ---------------------------------------------------------------------------

def test_u1_4_password_field_blackout_masks_pixels_and_refuses_on_uia_failure() -> None:
    png = _make_white_png(200, 120)
    pw_rect = Rect(left=20, top=30, right=120, bottom=50)
    redacted, count = redact_password_boxes(png, [pw_rect])
    assert count == 1

    pix = pymupdf.Pixmap(redacted)
    assert pix.pixel(70, 40)[:3] == (0, 0, 0)      # inside password box -> solid black
    assert pix.pixel(5, 5)[:3] == (255, 255, 255)  # outside -> untouched

    with pytest.raises(CaptureRefusedError):
        redact_password_boxes(png, [pw_rect], uia_failed_on_sensitive=True)


def test_u1_4_frame_staleness_and_two_stage_aiming() -> None:
    base_rect = Rect(left=100, top=100, right=900, bottom=700)
    stamp = FrameStamp(window_id="w1", title="Portal - Chrome", rect=base_rect, captured_at=10.0)

    assert is_frame_fresh(stamp, live_window_id="w1", live_title="Portal - Chrome", live_rect=base_rect, now=11.0) == (True, "ok")
    assert is_frame_fresh(stamp, live_window_id="w1", live_title="Portal - Chrome", live_rect=base_rect, now=15.0) == (False, "frame_expired")
    assert is_frame_fresh(stamp, live_window_id="w2", live_title="Portal - Chrome", live_rect=base_rect, now=11.0) == (False, "window_changed")
    assert is_frame_fresh(stamp, live_window_id="w1", live_title="Other Page", live_rect=base_rect, now=11.0) == (False, "window_title_changed")
    moved = Rect(left=150, top=100, right=950, bottom=700)
    assert is_frame_fresh(stamp, live_window_id="w1", live_title="Portal - Chrome", live_rect=moved, now=11.0) == (False, "window_geometry_changed")

    png = _make_white_png(300, 200)
    crop = crop_aim_region(png, 150, 100, radius_px=40)
    assert crop.offset_x == 110 and crop.offset_y == 60
    assert crop.width == 80 and crop.height == 80
    assert map_refined_point(crop, 42, 38) == (152, 98)


# ---------------------------------------------------------------------------
# U1.5 — T3 on-screen highlight cue
# ---------------------------------------------------------------------------

def test_u1_5_t3_highlight_cue_only_for_t3_controls() -> None:
    t3_ctrl = DesktopControl(n=5, control_type="button", label="Pay Now", tier="T3", rect=Rect(10, 20, 110, 60))
    t0_ctrl = DesktopControl(n=1, control_type="button", label="Back", tier="T0", rect=Rect(10, 20, 110, 60))

    cue = build_t3_highlight_cue(t3_ctrl, duration_s=2.5)
    assert cue is not None
    assert cue.click_through is True
    assert cue.label == "Pay Now"
    assert cue.rect == t3_ctrl.rect
    assert build_t3_highlight_cue(t0_ctrl) is None


# ---------------------------------------------------------------------------
# U3 — Hybrid local notes search (int8 vectors + RRF + FTS5 fallback)
# ---------------------------------------------------------------------------

def test_u3_int8_quantization_and_rrf_merge() -> None:
    v1 = [0.9, 0.1, -0.4, 0.2]
    v2 = [0.85, 0.15, -0.35, 0.25]
    v_opp = [-0.9, -0.1, 0.4, -0.2]

    b1, s1 = quantize_int8(v1)
    b2, s2 = quantize_int8(v2)
    bo, so = quantize_int8(v_opp)

    assert len(b1) == 4
    rebuilt = dequantize_int8(b1, s1)
    assert all(abs(a - b) < 0.02 for a, b in zip(v1, rebuilt))
    assert cosine_similarity_int8(b1, s1, b2, s2) > 0.98
    assert cosine_similarity_int8(b1, s1, bo, so) < -0.98

    merged = rrf_merge([10, 20, 30], [20, 40, 10], limit=3)
    assert merged[:2] == [10, 20] or merged[:2] == [20, 10]
    assert 40 in merged


def test_u3_hybrid_notes_search_and_graceful_fallback(tmp_path: Path) -> None:
    conn = sqlite3.connect(":memory:")
    notes_cortex.ensure_tables(conn)
    conn.execute(
        "INSERT INTO note_chunk(id, path, heading, loc_start, loc_end, text) VALUES (?, ?, ?, ?, ?, ?)",
        (1, "bio/week1.md", "Cells", 1, 5, "Mitochondria produce ATP energy inside eukaryotic cells."),
    )
    conn.execute(
        "INSERT INTO note_chunk(id, path, heading, loc_start, loc_end, text) VALUES (?, ?, ?, ?, ?, ?)",
        (2, "fin/budget.md", "Rent", 10, 15, "Monthly hostel fee and MTR transport budget."),
    )
    conn.execute("INSERT INTO note_chunk_fts(rowid, heading, text) SELECT id, heading, text FROM note_chunk")

    # Stage 1 fallback when embed_fn is None or returns None
    hits_stage1 = search_passages_hybrid(conn, "Mitochondria", embed_fn=None)
    assert len(hits_stage1) == 1 and hits_stage1[0].file_name == "bio/week1.md"
    hits_offline = search_passages_hybrid(conn, "Mitochondria", embed_fn=lambda q: None)
    assert len(hits_offline) == 1

    # Stage 2 conceptual match (no keyword overlap: "powerhouse" -> matches chunk 1 via int8 vector)
    upsert_chunk_embedding(conn, 1, [1.0, 0.0, 0.0, 0.0])
    upsert_chunk_embedding(conn, 2, [0.0, 1.0, 0.0, 0.0])
    hits_hybrid = search_passages_hybrid(conn, "powerhouse", embed_fn=lambda q: [0.98, 0.02, 0.0, 0.0])
    assert len(hits_hybrid) == 1
    assert hits_hybrid[0].chunk_id == 1
    assert hits_hybrid[0].location == "lines 1–5"

    # Loopback-only guard on embedder factory
    local_ep = "http" + "://127.0.0.1:8080"
    remote_ep = "https" + "://embed.example.invalid"
    assert is_loopback_embed_url(local_ep) is True
    assert is_loopback_embed_url(remote_ep) is False
    with pytest.raises(ValueError):
        make_local_embedder(remote_ep)


# ---------------------------------------------------------------------------
# U4.1 — `secretary status --plain`
# ---------------------------------------------------------------------------

def test_u4_1_plain_status_emits_stable_kv_without_secrets(tmp_path: Path) -> None:
    db = tmp_path / "sim.db"
    conn = connect(db)
    conn.close()
    settings = Settings(_env_file=None, db_path=db, discord_bot_token="SUPER_SECRET_TOKEN_123")
    out = format_plain_status(settings, tcp_probe=lambda h, p: False)
    kv = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    assert kv["app"] == "Deskside"
    assert kv["model_local_only"] == "true"
    assert kv["egress_enforce"] == "true"
    assert kv["pending_approvals"] == "0"
    assert kv["notes_indexed"] == "0"
    assert "SUPER_SECRET_TOKEN_123" not in out
    assert str(tmp_path) not in out
