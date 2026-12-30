"""Vision-fallback hardening (U1.4) and T3 on-screen highlight cue (U1.5) for desktop computer use.

Clean-room implementation of `docs/FIVE_REPO_UPGRADES_SPEC.md` §3 U1.4 & U1.5:
- Password-field blackout: paints password/secure field bounding boxes solid black in memory before a
  screenshot can reach a local vision model (Fara 1.5 4B). Refuses capture if UIA fails on a sensitive window.
- Frame-timestamp & window-geometry staleness check: rejects click coordinates if the window moved,
  resized, changed title, or the frame expired.
- Two-stage aiming: crops a small region around the initial predicted point and maps refined coordinates back.
- T3 highlight cue: non-interactive, click-through highlight box geometry for T3 blocked controls (Pay,
  Transfer, Submit, Sign in) so the owner sees where to click themselves.
"""
from __future__ import annotations

import time
from collections.abc import Iterable
from dataclasses import dataclass

from secretary.collectors.desktop.policy import DesktopControl, Rect


class CaptureRefusedError(RuntimeError):
    """Raised when screenshot capture is refused to prevent leaking credentials."""


@dataclass(frozen=True)
class FrameStamp:
    window_id: str
    title: str
    rect: Rect
    captured_at: float


@dataclass(frozen=True)
class AimCrop:
    png_bytes: bytes
    offset_x: int
    offset_y: int
    width: int
    height: int


@dataclass(frozen=True)
class HighlightCue:
    rect: Rect
    label: str
    duration_s: float = 2.5
    click_through: bool = True
    tier: str = "T3"


def redact_password_boxes(
    png_bytes: bytes,
    password_rects: Iterable[Rect],
    *,
    window_rect: Rect | None = None,
    uia_failed_on_sensitive: bool = False,
    pad_px: int = 2,
) -> tuple[bytes, int]:
    """Paint all password/secure field bounding boxes solid black in memory.

    Returns `(redacted_png_bytes, masked_count)`.
    Raises `CaptureRefusedError` if `uia_failed_on_sensitive` is True so credentials can never leak.
    """
    if uia_failed_on_sensitive:
        raise CaptureRefusedError("UIA failed on a sensitive window; refusing screenshot capture.")
    rects = list(password_rects)
    if not rects:
        return png_bytes, 0

    import pymupdf  # noqa: PLC0415

    pix = pymupdf.Pixmap(png_bytes)
    if pix.n not in (3, 4) or pix.colorspace is None or pix.colorspace.n != 3:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    w, h = pix.width, pix.height
    ox = window_rect.left if window_rect is not None else 0
    oy = window_rect.top if window_rect is not None else 0
    black = (0, 0, 0, 255) if pix.alpha else (0, 0, 0)

    masked = 0
    for r in rects:
        x0 = max(0, min(w, int(r.left - ox - pad_px)))
        y0 = max(0, min(h, int(r.top - oy - pad_px)))
        x1 = max(0, min(w, int(r.right - ox + pad_px)))
        y1 = max(0, min(h, int(r.bottom - oy + pad_px)))
        if x1 > x0 and y1 > y0:
            pix.set_rect(pymupdf.IRect(x0, y0, x1, y1), black)
            masked += 1

    return pix.tobytes("png"), masked


def is_frame_fresh(
    captured: FrameStamp,
    *,
    live_window_id: str,
    live_title: str,
    live_rect: Rect,
    now: float | None = None,
    max_age_s: float = 3.0,
    max_shift_px: int = 4,
) -> tuple[bool, str]:
    """Verify a captured frame is still valid before clicking predicted vision coordinates."""
    cur_t = time.monotonic() if now is None else float(now)
    if (cur_t - captured.captured_at) > max_age_s:
        return False, "frame_expired"
    if str(live_window_id) != str(captured.window_id):
        return False, "window_changed"
    if " ".join((live_title or "").split()) != " ".join((captured.title or "").split()):
        return False, "window_title_changed"
    if (
        abs(live_rect.left - captured.rect.left) > max_shift_px
        or abs(live_rect.top - captured.rect.top) > max_shift_px
        or abs(live_rect.right - captured.rect.right) > max_shift_px
        or abs(live_rect.bottom - captured.rect.bottom) > max_shift_px
    ):
        return False, "window_geometry_changed"
    return True, "ok"


def crop_aim_region(png_bytes: bytes, x: int, y: int, *, radius_px: int = 96) -> AimCrop:
    """Crop an in-memory PNG around a first-stage predicted `(x, y)` point for two-stage aiming."""
    import pymupdf  # noqa: PLC0415

    src = pymupdf.Pixmap(png_bytes)
    w, h = src.width, src.height
    rad = max(16, int(radius_px))
    x0 = max(0, min(w - 1, int(x) - rad))
    y0 = max(0, min(h - 1, int(y) - rad))
    x1 = max(x0 + 1, min(w, int(x) + rad))
    y1 = max(y0 + 1, min(h, int(y) + rad))
    clip = pymupdf.IRect(x0, y0, x1, y1)
    cropped = pymupdf.Pixmap(src.colorspace, clip, src.alpha)
    cropped.copy(src, clip)
    return AimCrop(
        png_bytes=cropped.tobytes("png"),
        offset_x=x0,
        offset_y=y0,
        width=x1 - x0,
        height=y1 - y0,
    )


def map_refined_point(crop: AimCrop, local_x: int, local_y: int) -> tuple[int, int]:
    """Map a second-stage predicted point inside `crop` back to full-frame coordinates."""
    clamped_x = max(0, min(crop.width - 1, int(local_x)))
    clamped_y = max(0, min(crop.height - 1, int(local_y)))
    return crop.offset_x + clamped_x, crop.offset_y + clamped_y


def build_t3_highlight_cue(control: DesktopControl, *, duration_s: float = 2.5) -> HighlightCue | None:
    """Build a non-interactive highlight cue for a T3 blocked control (Pay, Transfer, Submit, Sign in)."""
    if control.tier != "T3" or control.rect is None:
        return None
    dur = max(1.0, min(5.0, float(duration_s)))
    return HighlightCue(
        rect=control.rect,
        label=(control.label or "Action")[:80],
        duration_s=dur,
        click_through=True,
        tier="T3",
    )
