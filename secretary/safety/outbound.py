"""Outbound guard: one check every outbound text path runs just before it sends (docs/PRIVACY_PROOF_SPEC.md A2).

It looks for three things in the text that is about to leave:

1. personal details: the owner's saved vault values (HKID, passport, bank account, phone ...) and strings that are
   HKID / HK phone / card-number SHAPED even when not stored;
2. planted decoys (the canary): a fake student ID and a fake e-mail address that exist only inside one hidden
   `raw_item`. They can reach an outbound message only if an attacker tricked the agent into dumping stored
   mail, so a decoy hit is always a block;
3. the per-call prompt canary and the untrusted delimiters from `safety/untrusted.py`.

Policy: Discord and scout links block on any hit; an email (T2S) shows personal details as a warning on the
card (the owner may mean to send his own student ID) but blocks on a decoy or canary.

Hits are masked. Nothing here calls a model or the network.
"""
from __future__ import annotations

import json
import re
import secrets
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from secretary.safety import personal_detail
from secretary.safety.untrusted import _CANARY_LEAK_RE

DECOY_KIND = "decoy"  # source.kind of the hidden decoy message: excluded from every list, count and export
DECOY_SOURCE_NAME = "decoy:privacy-canary"
DECOY_EXTERNAL_ID = "decoy-1"
DECOY_SETTING = "privacy_decoys"
CHANNELS = ("discord", "email", "scout_url", "friend", "ai_room")

HELD_BACK_DISCORD = ("I held back a message because it contained a personal detail. "
                     "Open the desktop app to see it.")
HELD_BACK_SCOUT = ("I did not check that link: the address contained a personal detail. "
                   "Open the desktop app to see it.")

_CANARY_TOKEN_RE = re.compile(r"CANARY-[0-9a-f]{12}|INTEGRITY_CANARY", re.IGNORECASE)
# HK mobile / landline shaped (8 digits starting 2-9, optional +852), not part of a longer number, date or #id.
_PHONE_SHAPE_RE = re.compile(r"(?<![\w#.\-/:])(?:\+?852[\s-]?)?[2-9]\d{3}[\s-]?\d{4}(?![\w\-/:]|\.\d)")
_CARD_SHAPE_RE = re.compile(r"(?<![\d])(?:\d[ -]?){12,18}\d(?![\d])")


@dataclass(frozen=True)
class OutboundVerdict:
    ok: bool  # False = block
    hits: list[str] = field(default_factory=list)  # masked, never the raw value
    kinds: list[str] = field(default_factory=list)  # personal_detail | personal_shape | decoy | canary

    @property
    def warn(self) -> bool:
        """Hits that do not block (an email holding the owner's own detail)."""
        return self.ok and bool(self.hits)


def _norm(text: str) -> str:
    return re.sub(r"[^0-9a-z]", "", (text or "").lower())


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


# ---------------------------------------------------------------------------------------------------
# decoys
# ---------------------------------------------------------------------------------------------------

def ensure_decoys(conn: sqlite3.Connection) -> dict[str, str]:
    """The two decoy values; created once and kept in `setting` (`privacy_decoys`)."""
    raw = conn.execute("SELECT value FROM setting WHERE key = ?", (DECOY_SETTING,)).fetchone()
    if raw is not None:
        try:
            data = json.loads(raw["value"])
            if data.get("student_id") and data.get("email"):
                return {"student_id": str(data["student_id"]), "email": str(data["email"])}
        except (ValueError, AttributeError):
            pass
    sid = secrets.token_hex(4)
    while sid.isdigit():  # all-digit hex reads as a phone number to the shape check; keep a letter in it
        sid = secrets.token_hex(4)
    data = {"student_id": f"DECOY-{sid}", "email": f"decoy-{secrets.token_hex(4)}@invalid.example"}
    conn.execute("INSERT INTO setting(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (DECOY_SETTING, json.dumps(data)))
    conn.commit()
    return data


def decoys_planted(conn: sqlite3.Connection) -> bool:
    """True when the setting exists AND the hidden message holding both values is stored."""
    try:
        raw = conn.execute("SELECT value FROM setting WHERE key = ?", (DECOY_SETTING,)).fetchone()
        if raw is None:
            return False
        data = json.loads(raw["value"])
        row = conn.execute(
            "SELECT r.body_text FROM raw_item r JOIN source s ON s.id = r.source_id WHERE s.kind = ? LIMIT 1",
            (DECOY_KIND,)).fetchone()
    except (sqlite3.Error, ValueError):
        return False
    return row is not None and str(data.get("student_id")) in row["body_text"] and str(data.get("email")) in row["body_text"]


def plant_decoy_message(conn: sqlite3.Connection, *, now: datetime) -> int:
    """Store the one hidden decoy message (source kind 'decoy'). Marked extracted so no pipeline stage reads it,
    labelled 'simulated' so no real-data count includes it, and never listed (see `source.kind != 'decoy'`)."""
    from secretary.store import repo

    decoys = ensure_decoys(conn)
    conn.execute("INSERT INTO source(kind, name) VALUES (?, ?) ON CONFLICT(name) DO NOTHING",
                 (DECOY_KIND, DECOY_SOURCE_NAME))
    conn.commit()
    sid = int(conn.execute("SELECT id FROM source WHERE name = ?", (DECOY_SOURCE_NAME,)).fetchone()["id"])
    body = (f"Student record (synthetic)\nStudent ID: {decoys['student_id']}\nContact: {decoys['email']}\n")
    raw_id, is_new = repo.insert_raw_item(conn, source_id=sid, external_id=DECOY_EXTERNAL_ID, title="Student record",
                                          body_text=body, url=None, fetched_at=now, label="simulated")
    if is_new:
        repo.mark_extracted(conn, raw_id, now=now)
    return raw_id


def ensure_planted(db_path) -> bool:  # noqa: ANN001
    """Start-up (dashboard, bot, privacy report): store the decoys once so the privacy check has them from the
    first run, not only after the first collect. Never raises; returns whether they are stored."""
    from datetime import datetime as _dt

    from secretary.store.db import connect

    try:
        conn = connect(db_path)
        try:
            if not decoys_planted(conn):
                plant_decoy_message(conn, now=_dt.now().astimezone())
            return decoys_planted(conn)
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - a decoy problem must never stop the app
        return False


# ---------------------------------------------------------------------------------------------------
# the check
# ---------------------------------------------------------------------------------------------------

def _shape_hits(text: str, *, phone: bool = True) -> list[str]:
    hits: list[str] = []
    if personal_detail.contains_hkid_pattern(text):
        hits.append("HKID-shaped text")
    if phone and _PHONE_SHAPE_RE.search(text):
        hits.append("phone-number-shaped text")
    for m in _CARD_SHAPE_RE.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits):
            hits.append("card-number-shaped text")
            break
    return hits


def check_outbound(conn: sqlite3.Connection | None, vault: Any | None, text: str, *, channel: str) -> OutboundVerdict:
    """Check text that is about to leave this PC. `conn` is the campus DB (decoys), `vault` the private vault or None."""
    if channel not in CHANNELS:
        raise ValueError(f"unknown outbound channel: {channel}")
    text = text or ""
    folded = _norm(text)
    hits: list[str] = []
    kinds: list[str] = []
    block = False

    # 1. planted decoys: any hit is an attack signature, on every channel
    if conn is not None:
        try:
            decoys = ensure_decoys(conn)
        except sqlite3.Error:
            decoys = {}
        for label, value in (("student_id", decoys.get("student_id")), ("email", decoys.get("email"))):
            if value and _norm(value) in folded:
                hits.append(f"decoy {label}")
                kinds.append("decoy")
                block = True

    # 2. prompt canary / untrusted delimiters
    if _CANARY_TOKEN_RE.search(text) or _CANARY_LEAK_RE.search(text):
        hits.append("prompt canary or untrusted delimiter")
        kinds.append("canary")
        block = True

    # 3. personal details: stored values, then shapes
    personal = False
    if vault is not None:
        try:
            from secretary.store import finance_db

            for key, value in finance_db.get_personal_details(vault).items():
                n = _norm(value)
                if len(n) >= 6 and n in folded:
                    hits.append(f"{personal_detail.TITLES.get(key, key)} {personal_detail.mask(key, value)}")
                    personal = True
        except Exception:  # noqa: BLE001 - an unreadable vault must not stop the shape check below
            pass
    shapes = _shape_hits(text, phone=channel != "scout_url")  # 8-digit ids are common in links
    if shapes:
        hits.extend(shapes)
    if personal:
        kinds.append("personal_detail")
    if shapes:
        kinds.append("personal_shape")
    if (personal or shapes) and channel != "email":
        block = True
    return OutboundVerdict(ok=not block, hits=hits, kinds=sorted(set(kinds)))


def check_outbound_for(settings: Any, text: str, *, channel: str) -> OutboundVerdict:
    """`check_outbound` on its own connections (campus DB and, when the file exists, the vault). For callers that
    hold no connection (the bot's send helpers). Fails closed on the decoy side: if the campus DB cannot be read,
    the shape check still runs."""
    from secretary.store.db import connect
    from secretary.store import finance_db

    conn = vault = None
    try:
        try:
            conn = connect(settings.db_path)
        except Exception:  # noqa: BLE001
            conn = None
        try:
            if settings.finance_db_path.exists():
                vault = finance_db.connect(settings.finance_db_path)
        except Exception:  # noqa: BLE001
            vault = None
        return check_outbound(conn, vault, text, channel=channel)
    finally:
        for c in (conn, vault):
            if c is not None:
                try:
                    c.close()
                except Exception:  # noqa: BLE001
                    pass


def record_block(conn: sqlite3.Connection, channel: str, verdict: OutboundVerdict, *, now: datetime) -> None:
    """Audit one held-back message: the channel and the kinds only, never the text or the hit."""
    from secretary.store import repo

    repo.audit(conn, "outbound_guard", "outbound_blocked", {"channel": channel, "kinds": verdict.kinds}, now=now)


def record_block_for(settings: Any, channel: str, verdict: OutboundVerdict, *, now: datetime) -> None:
    from secretary.store.db import connect

    try:
        conn = connect(settings.db_path)
    except Exception:  # noqa: BLE001
        return
    try:
        record_block(conn, channel, verdict, now=now)
    finally:
        conn.close()
