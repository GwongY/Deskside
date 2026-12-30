"""Hybrid local notes search: SQLite FTS5 + optional int8-quantized embeddings via RRF (U3).

Clean-room pattern inspired by Kestray (`docs/FIVE_REPO_UPGRADES_SPEC.md` §3 U3):
- Stage 1 (always on, zero extra RAM): existing `notes_cortex.search_passages` (FTS5 + 2-char CJK scan).
- Stage 2 (optional): int8-quantized embeddings stored in SQLite (`note_embedding`), merged with Stage 1
  via Reciprocal Rank Fusion (RRF).
- Strictly loopback-only (`127.0.0.1` / `localhost`) for any local embedding server (`llama-server`).
- Degrades silently to Stage 1 FTS5 when embeddings are disabled, unindexed, or the local server is offline.
"""
from __future__ import annotations

import json
import math
import sqlite3
import struct
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any

from secretary.collectors import notes_cortex
from secretary.collectors.notes_cortex import Passage, _passage, ensure_tables, search_terms

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

EMBEDDING_DDL = """
CREATE TABLE IF NOT EXISTS note_embedding (
  chunk_id INTEGER PRIMARY KEY,
  dim INTEGER NOT NULL,
  scale REAL NOT NULL,
  vec BLOB NOT NULL
);
"""


def ensure_embedding_table(conn: sqlite3.Connection) -> None:
    ensure_tables(conn)
    conn.executescript(EMBEDDING_DDL)


def is_loopback_embed_url(url: str) -> bool:
    raw = (url or "").strip()
    if not raw:
        return False
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        return False
    return (parsed.hostname or "").strip().lower() in _LOOPBACK_HOSTS


def quantize_int8(vec: Sequence[float]) -> tuple[bytes, float]:
    """Symmetric per-vector int8 quantization (`[-127, 127]`). Returns `(blob, scale)`."""
    if not vec:
        return b"", 0.0
    max_abs = max(abs(float(x)) for x in vec)
    if max_abs <= 1e-12:
        return bytes(len(vec)), 0.0
    scale = max_abs / 127.0
    q = [max(-127, min(127, int(round(float(x) / scale)))) for x in vec]
    return struct.pack(f"{len(q)}b", *q), scale


def dequantize_int8(blob: bytes, scale: float) -> list[float]:
    if not blob:
        return []
    vals = struct.unpack(f"{len(blob)}b", blob)
    return [v * scale for v in vals]


def cosine_similarity_int8(a_blob: bytes, a_scale: float, b_blob: bytes, b_scale: float) -> float:
    """Fast cosine similarity directly on int8-quantized blobs (scale cancels out in cosine)."""
    if not a_blob or len(a_blob) != len(b_blob) or a_scale <= 0.0 or b_scale <= 0.0:
        return 0.0
    av = struct.unpack(f"{len(a_blob)}b", a_blob)
    bv = struct.unpack(f"{len(b_blob)}b", b_blob)
    dot = 0
    na = 0
    nb = 0
    for x, y in zip(av, bv):
        dot += x * y
        na += x * x
        nb += y * y
    denom = math.sqrt(na) * math.sqrt(nb)
    return (dot / denom) if denom > 0.0 else 0.0


def upsert_chunk_embedding(conn: sqlite3.Connection, chunk_id: int, vec: Sequence[float]) -> None:
    ensure_embedding_table(conn)
    blob, scale = quantize_int8(vec)
    conn.execute(
        "INSERT OR REPLACE INTO note_embedding(chunk_id, dim, scale, vec) VALUES (?, ?, ?, ?)",
        (int(chunk_id), len(vec), float(scale), blob),
    )


def rrf_merge(
    fts_ids: Sequence[int],
    vec_ids: Sequence[int],
    *,
    k: int = 60,
    limit: int = 6,
) -> list[int]:
    """Reciprocal Rank Fusion merging Stage 1 FTS5 IDs and Stage 2 semantic IDs."""
    scores: dict[int, float] = {}
    for rank, cid in enumerate(fts_ids, start=1):
        scores[int(cid)] = scores.get(int(cid), 0.0) + 1.0 / (k + rank)
    for rank, cid in enumerate(vec_ids, start=1):
        scores[int(cid)] = scores.get(int(cid), 0.0) + 1.0 / (k + rank)
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    return [cid for cid, _ in ranked[: max(1, int(limit))]]


def make_local_embedder(
    base_url: str,
    *,
    model: str = "embeddinggemma",
    timeout_s: float = 5.0,
) -> Callable[[str], list[float] | None]:
    """Build a loopback-only embedding callable targeting local `llama-server` `/v1/embeddings`."""
    if not is_loopback_embed_url(base_url):
        raise ValueError(f"Embedding URL must be loopback (127.0.0.1/localhost), got: {base_url!r}")
    trimmed = base_url.strip().rstrip("/")
    endpoint = trimmed if trimmed.endswith("/embeddings") else f"{trimmed}/v1/embeddings"

    def _embed(text: str) -> list[float] | None:
        cleaned = " ".join((text or "").split())[:2000]
        if not cleaned:
            return None
        payload = json.dumps({"model": model, "input": cleaned}).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:  # noqa: S310 - loopback validated
                data: dict[str, Any] = json.loads(resp.read().decode("utf-8"))
            items = data.get("data") or []
            if items and isinstance(items[0], dict) and isinstance(items[0].get("embedding"), list):
                return [float(x) for x in items[0]["embedding"]]
        except (urllib.error.URLError, OSError, ValueError, TypeError):
            return None
        return None

    return _embed


def search_passages_hybrid(
    conn: sqlite3.Connection,
    query: str,
    *,
    limit: int = 6,
    embed_fn: Callable[[str], Sequence[float] | None] | None = None,
    min_similarity: float = 0.2,
    max_vec_scan: int = 5000,
) -> list[Passage]:
    """Hybrid local notes retrieval: FTS5 + optional int8 cosine similarity merged via RRF.

    When `embed_fn` is None, returns None/empty, or `note_embedding` has no rows, falls back cleanly
    to Stage 1 `notes_cortex.search_passages` with zero errors.
    """
    cap = max(1, min(int(limit), 20))
    stage1 = notes_cortex.search_passages(conn, query, limit=cap)
    if embed_fn is None:
        return stage1

    try:
        ensure_embedding_table(conn)
        q_vec = embed_fn(query)
    except Exception:  # noqa: BLE001 - degrade silently to Stage 1 FTS5
        return stage1

    if not q_vec:
        return stage1

    q_blob, q_scale = quantize_int8(q_vec)
    q_dim = len(q_vec)
    rows = conn.execute(
        "SELECT chunk_id, scale, vec FROM note_embedding WHERE dim = ? LIMIT ?",
        (q_dim, int(max_vec_scan)),
    ).fetchall()
    if not rows:
        return stage1

    scored: list[tuple[float, int]] = []
    for cid, scale, blob in rows:
        sim = cosine_similarity_int8(q_blob, q_scale, bytes(blob), float(scale))
        if sim >= min_similarity:
            scored.append((sim, int(cid)))
    if not scored:
        return stage1

    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    vec_ids = [cid for _, cid in scored[: cap * 2]]
    fts_ids = [p.chunk_id for p in stage1]
    merged_ids = rrf_merge(fts_ids, vec_ids, limit=cap)

    by_id = {p.chunk_id: p for p in stage1}
    missing = [cid for cid in merged_ids if cid not in by_id]
    if missing:
        terms = search_terms(query)
        placeholders = ",".join("?" for _ in missing)
        chunk_rows = conn.execute(
            f"SELECT id, path, heading, loc_start, loc_end, text FROM note_chunk WHERE id IN ({placeholders})",
            missing,
        ).fetchall()
        for r in chunk_rows:
            p = _passage(r, terms)
            by_id[p.chunk_id] = p

    return [by_id[cid] for cid in merged_ids if cid in by_id]
