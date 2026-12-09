"""Defensive, READ-ONLY adapter between the dashboard and the Finance Vault (written separately).

The dashboard never imports the finance modules at module load time and never fails if they are
missing: it returns a clearly-labelled "not configured" panel instead.

TODO(wire-up) - expected contract (names are what this adapter looks for; adjust here only):

    secretary.pipeline.finance.dashboard_summary(settings, conn=None) -> dict
        Aggregate-only, JSON-safe summary, e.g.
        {"accounts": [{"label": "SIM BANK ****1234", "txn_count": 12}],
         "txn_count": 36, "month_totals": {"2026-11": {"in": 1.0, "out": 2.0}},
         "categories": {"food": 120.5}, "anomalies": 1, "last_ingest": "2026-12-01T09:00:00+08:00"}
    secretary.store.finance_db.vault_status(settings) -> dict   (optional)
        e.g. {"drop_dir": "data/sim_vault_drop", "files_seen": 3, "db_exists": true}

Only `dashboard_summary` is required for a populated panel; `vault_status` is merged in if present.
No raw transaction rows, merchants or free text are shown: the adapter drops any key that looks like
one (see `_FORBIDDEN_KEYS`) and truncates long strings.
"""
from __future__ import annotations

import importlib
from typing import Any

LABEL = "FINANCE VAULT (READ-ONLY)"
_FORBIDDEN_KEYS = frozenset({
    "transactions", "rows", "merchant", "merchants", "payee", "description", "memo", "raw", "text",
    "body", "account_number", "iban", "card_number",
})
_MAX_DEPTH = 4
_MAX_STR = 120
_MAX_LIST = 50


def _clean(value: Any, depth: int = 0) -> Any:
    if depth > _MAX_DEPTH:
        return None
    if isinstance(value, dict):
        return {str(k): _clean(v, depth + 1) for k, v in value.items() if str(k).lower() not in _FORBIDDEN_KEYS}
    if isinstance(value, (list, tuple)):
        return [_clean(v, depth + 1) for v in list(value)[:_MAX_LIST]]
    if isinstance(value, str):
        return value[:_MAX_STR]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:_MAX_STR]


def not_configured(reason: str) -> dict[str, Any]:
    return {"configured": False, "label": LABEL, "read_only": True, "reason": reason, "data_source": "none"}


def get_finance_panel(settings: Any, conn: Any = None) -> dict[str, Any]:
    """`conn`, if given, must be a FINANCE VAULT connection (finance_db.connect), never the campus DB."""
    try:
        pipeline = importlib.import_module("secretary.pipeline.finance")
    except Exception as exc:  # ImportError, or a half-written module raising anything at import
        return not_configured(f"finance module unavailable ({type(exc).__name__})")
    summary_fn = getattr(pipeline, "dashboard_summary", None)
    if not callable(summary_fn):
        return not_configured("finance.dashboard_summary() not provided yet")
    try:
        summary = summary_fn(settings, conn)
    except TypeError:
        try:
            summary = summary_fn(settings)
        except Exception as exc:
            return not_configured(f"finance summary failed ({type(exc).__name__})")
    except Exception as exc:
        return not_configured(f"finance summary failed ({type(exc).__name__})")
    if not isinstance(summary, dict):
        return not_configured("finance summary has unexpected shape")
    panel: dict[str, Any] = {"configured": True, "label": LABEL, "read_only": True, "summary": _clean(summary)}
    try:
        fdb = importlib.import_module("secretary.store.finance_db")
        status_fn = getattr(fdb, "vault_status", None)
        if callable(status_fn):
            panel["vault"] = _clean(status_fn(settings))
    except Exception:
        panel["vault"] = None
    return panel
