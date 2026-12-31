"""Export machine-readable Deskside workflow configs, schemas, and simulated compliance check.

Generates (from the live Python codebase, zero hand-typed schemas):
  - docs/submission/exports/agent_workflow.yaml
  - docs/submission/exports/agent_schemas.json
  - docs/submission/exports/compliance_selfcheck_simulated.json
and mirrors the same three files into site/exports/ for the GitHub Pages interactive demo.

Usage:
  .venv/bin/python scripts/export_submission_configs.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from secretary.agent_loop.schemas import (  # noqa: E402
    BASE_TOOL_SCHEMAS,
    COMPUTER_USE_TOOL_SCHEMAS,
    MAX_OBSERVATION_CHARS,
    SHOWN_OBSERVATION_CHARS,
    TOOL_DESCRIPTIONS,
    TOOL_SCHEMAS,
    PlannerCall,
)
from secretary.agents.nodes import AgentDependencies, build_campus_agent_graph  # noqa: E402
from secretary.agents.state import (  # noqa: E402
    TERMINAL_STAGES,
    ActionTier,
    AgentStage,
    AgentState,
    ExtractedCandidate,
    ProposedAction,
    RawDocument,
    TransitionRecord,
    TriageResult,
    VerifiedItem,
)
from secretary.chat.intents import _INTENT_TIERS  # noqa: E402
from secretary.compliance import (  # noqa: E402
    KNOWN_T2_ACTION_KINDS,
    KNOWN_T2S_ACTION_KINDS,
    REFERENCES,
    build_compliance_report,
)
from secretary.config import Settings  # noqa: E402
from secretary.llm import setup_ai  # noqa: E402
from secretary.pipeline import finance  # noqa: E402
from secretary.safety import tiers  # noqa: E402
from secretary.store import db as store_db  # noqa: E402
from secretary.store import finance_db  # noqa: E402

DOCS_EXPORTS = REPO_ROOT / "docs" / "submission" / "exports"
SITE_EXPORTS = REPO_ROOT / "site" / "exports"


class _StubDep:
    """Minimal inert placeholder used solely to construct NodeSpec metadata."""


def _project_version() -> str:
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return str(data["project"]["version"])


def _git_short_commit() -> str:
    try:
        return subprocess.run(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _tool_summary(tool_map: dict[str, type[Any]]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for name, cls in tool_map.items():
        schema = cls.model_json_schema()
        props = list((schema.get("properties") or {}).keys())
        required = list(schema.get("required") or [])
        optional = [p for p in props if p not in required]
        items.append({
            "name": name,
            "description": TOOL_DESCRIPTIONS.get(name, ""),
            "required_fields": required,
            "optional_fields": optional,
        })
    return items


def _part_entry(part: setup_ai.Part, *, role: str, license_id: str, optional: bool = False) -> dict[str, Any]:
    return {
        "role": role,
        "filename": part.name,
        "title": part.title,
        "url": part.url,
        "size_bytes": part.size,
        "unpacked_estimate_bytes": part.unpacked or None,
        "sha256": part.sha256,
        "license": license_id,
        "optional": optional,
    }


def _build_workflow_yaml(version: str, commit: str, generated_at: str) -> dict[str, Any]:
    stub = _StubDep()
    deps = AgentDependencies(
        personalization=stub,  # type: ignore[arg-type]
        extractor=stub,  # type: ignore[arg-type]
        lms_lookup=stub,  # type: ignore[arg-type]
        allowlist=stub,  # type: ignore[arg-type]
        commit_port=stub,  # type: ignore[arg-type]
    )
    graph = build_campus_agent_graph(deps)
    ordered_stages = [
        AgentStage.INGEST,
        AgentStage.TRIAGE,
        AgentStage.EXTRACT,
        AgentStage.VERIFY,
        AgentStage.SCOUT_PROPOSE,
        AgentStage.COMMIT,
    ]
    nodes: list[dict[str, Any]] = []
    for stage in ordered_stages:
        spec = graph._nodes[stage]  # noqa: SLF001 - read-only introspection of registered NodeSpecs
        nodes.append({
            "stage": spec.stage.value,
            "name": spec.name,
            "max_tier": spec.max_tier.value,
            "allowed_next": sorted(s.value for s in spec.allowed_next),
            "retry": {
                "max_attempts": spec.retry.max_attempts,
                "base_delay_s": spec.retry.base_delay_s,
                "backoff_factor": spec.retry.backoff_factor,
                "retryable_exceptions": [exc.__name__ for exc in spec.retry.retryable_exceptions],
            },
        })

    tier_counts = Counter(t.value for t in _INTENT_TIERS.values())
    intent_groups: dict[str, list[str]] = {}
    for intent_name, tier in sorted(_INTENT_TIERS.items()):
        intent_groups.setdefault(tier.value, []).append(intent_name)

    return {
        "metadata": {
            "project": "Deskside",
            "former_name": "Campus Secretary",
            "entry_id": "OC-SS-1022",
            "competition": "Hong Kong AI Agents Challenge 2026/27 (Student Stream, Solo)",
            "version": version,
            "repository": "https://github.com/GwongY/Deskside",
            "commit": commit,
            "generated_at_utc": generated_at,
            "source_script": "scripts/export_submission_configs.py",
        },
        "agent_graph": {
            "architecture": "Deterministic 6-node finite state machine (Pydantic v2 extra='forbid')",
            "nodes": nodes,
            "terminal_stages": sorted(s.value for s in TERMINAL_STAGES),
            "action_tiers_enum": [t.value for t in ActionTier],
            "security_invariants": [
                "NodeSpec rejects ActionTier.T3_FORBIDDEN at construction time (SecurityInvariantError).",
                "ProposedAction schema restricts kind to Literal['scout_url', 'export_ics', 'create_draft'] and tier to T2.",
                "ProposedAction payload validator rejects keys containing password, mfa, cookie, token, secret, or body_text.",
                "Postcondition check prevents T0 nodes from mutating committed state or proposing T2 actions.",
                "Postcondition check prevents T1 nodes from proposing external T2 actions.",
                "Owner /pause kill-switch halts execution before the next node transition (GraphPausedError).",
                "Max-step guard and unregistered-stage guard fail safely to dead_letter without retrying.",
            ],
        },
        "agent_loop": {
            "base_tools_count": len(BASE_TOOL_SCHEMAS),
            "computer_use_tools_count": len(COMPUTER_USE_TOOL_SCHEMAS),
            "max_observation_chars": MAX_OBSERVATION_CHARS,
            "shown_observation_chars": SHOWN_OBSERVATION_CHARS,
            "base_tools": _tool_summary(BASE_TOOL_SCHEMAS),
            "computer_use_tools": _tool_summary(COMPUTER_USE_TOOL_SCHEMAS),
            "control_invariants": [
                "NOCA separation of authority: model proposes, deterministic gate approves/refuses before execution.",
                "snapshot_hash binds click/type/choose/press_key calls to the latest observed control list.",
                "Evidence-gated finish: claims must reference ok ledger steps.",
                "box_check read-back verifies typed text in desktop apps and web pages without overwriting pre-existing owner text.",
                "Background-first Windows UIA/MSAA input; physical mouse/keyboard abort via Esc x 2 or UserInput releases modifier keys.",
                "Password fields are blacked out in memory before optional local vision fallback (Fara 1.5 4B).",
                "T3 requests trigger lead_there: opens target page, performs T0 steps, stops before the final irreversible button with click-through highlight.",
                "AI chat apps (default: gemini, muse): exact owner-typed words only may auto-send; model-drafted text, files, other apps, and unattended runs require T2 approval.",
            ],
        },
        "permission_tiers": {
            "ladder": {
                "T0": {
                    "label": "Read & Parse",
                    "execution": "automatic",
                    "example": tiers.can_execute_tier("T0")[1],
                },
                "T1": {
                    "label": "Local SQLite Write & Owner Notification",
                    "execution": "automatic",
                    "example": tiers.can_execute_tier("T1")[1],
                },
                "T2": {
                    "label": "Staged Action / One Exact Website Step / Share Approval",
                    "execution": "signed_single_use_owner_approval",
                    "unapproved_gate": tiers.can_execute_tier("T2", approved=False)[1],
                    "known_action_kinds": sorted(KNOWN_T2_ACTION_KINDS),
                },
                "T2S": {
                    "label": "One Owner-Approved Email via Classic Outlook COM",
                    "execution": "signed_exact_message_owner_recipients_daily_cap",
                    "unapproved_gate": tiers.can_execute_tier("T2S", approved=False)[1],
                    "known_action_kinds": sorted(KNOWN_T2S_ACTION_KINDS),
                    "rules": [
                        "Off unless EMAIL_SEND_MODE=drafts|send.",
                        "Recipients come only from the owner's raw message or saved contacts table.",
                        "Body uses fixed template + owner's own words; quotes no text from stored mail.",
                        "Blocked for suspicious source items; enforces EMAIL_SEND_MAX_PER_DAY and 3s/30s re-confirm.",
                    ],
                },
                "T3": {
                    "label": "Irreversible External Action (Pay, Submit, Login, Delete, Transfer)",
                    "execution": "forbidden_even_if_approved",
                    "approved_gate": tiers.can_execute_tier("T3", approved=True)[1],
                },
            },
            "chat_intent_tier_counts": dict(sorted(tier_counts.items())),
            "chat_intents_by_tier": intent_groups,
        },
        "models_and_runtime": {
            "inference_engine": f"llama.cpp {setup_ai.BUILD} (MIT, loopback-only 127.0.0.1:8080)",
            "allowed_download_hosts": list(setup_ai.ALLOWED_HOSTS),
            "cloud_llm_apis_used": [],
            "pinned_artifacts": [
                _part_entry(setup_ai.MODEL, role="Primary local LLM (extraction, triage, chat, planning)", license_id="Apache-2.0"),
                _part_entry(setup_ai.DRAFT, role="Speculative decoding draft model (Dflash2)", license_id="Apache-2.0", optional=True),
                *[_part_entry(p, role="Local CPU Cantonese/English ASR (hold-to-talk)", license_id="Apache-2.0", optional=True) for p in setup_ai.VOICE],
                *[_part_entry(p, role="Optional local vision pointing fallback", license_id="MIT", optional=True) for p in setup_ai.VISION],
            ],
            "note": "All weights are unmodified open-weight releases downloaded only after the owner clicks setup, with SHA-256 verification.",
        },
        "network_and_ports": {
            "local_only_ports": [
                {"service": "Dashboard & Unified Chat API", "bind": "127.0.0.1:8765", "note": "LoopbackGuard refuses non-loopback bind"},
                {"service": "Local Model Server (llama-server)", "bind": "127.0.0.1:8080", "note": "Client rejects non-local LLM_BASE_URL"},
                {"service": "Agent Chrome CDP Control", "bind": "127.0.0.1:9333", "note": "Dedicated local Chrome profile"},
                {"service": "Optional AI Group Chat MCP Server", "bind": "127.0.0.1:8771", "note": "Off by default (AI_ROOM_ENABLED=false); incoming /mcp only"},
            ],
            "egress_enforcement": "Python socket audit hook (secretary/safety/egress.py) logs counts/hosts and blocks unexpected destinations when EGRESS_ENFORCE=true.",
            "outbound_guard": "Scans Discord, approved email, friend A2A, AI room MCP, and scout URLs for saved personal details, ID/card shapes, decoys, and canaries.",
            "deployment_modes": [
                {"mode": "desktop_tauri_v2", "platform": "Windows & macOS", "data": "Real or simulated (local PC only)"},
                {"mode": "local_dashboard", "command": "python -m secretary dashboard", "data": "Real or simulated (127.0.0.1:8765)"},
                {"mode": "github_pages_demo", "url": "https://gwongy.github.io/Deskside/", "data": "Simulated zero-PII static client demo (site/)"},
                {"mode": "docker_render_sandbox", "command": "uvicorn sandbox.hosted:app --port 8000", "data": "Simulated zero-PII backend sandbox (DATA_LABEL=simulated)"},
            ],
        },
        "compliance_references": REFERENCES,
    }


def _build_schemas_json(version: str, commit: str, generated_at: str) -> dict[str, Any]:
    return {
        "metadata": {
            "project": "Deskside",
            "entry_id": "OC-SS-1022",
            "version": version,
            "commit": commit,
            "generated_at_utc": generated_at,
            "source_script": "scripts/export_submission_configs.py",
        },
        "agent_loop": {
            "planner_call": PlannerCall.model_json_schema(),
            "tools": {name: cls.model_json_schema() for name, cls in TOOL_SCHEMAS.items()},
        },
        "agent_graph": {
            "models": {
                "RawDocument": RawDocument.model_json_schema(),
                "TriageResult": TriageResult.model_json_schema(),
                "ExtractedCandidate": ExtractedCandidate.model_json_schema(),
                "VerifiedItem": VerifiedItem.model_json_schema(),
                "ProposedAction": ProposedAction.model_json_schema(),
                "TransitionRecord": TransitionRecord.model_json_schema(),
                "AgentState": AgentState.model_json_schema(),
            },
        },
    }


def _scrub_paths(obj: Any, replacements: dict[str, str]) -> Any:
    if isinstance(obj, str):
        out = obj
        for raw, label in replacements.items():
            out = out.replace(raw, label)
        return out
    if isinstance(obj, list):
        return [_scrub_paths(x, replacements) for x in obj]
    if isinstance(obj, dict):
        return {k: _scrub_paths(v, replacements) for k, v in obj.items()}
    return obj


def _load_seeder():
    path = REPO_ROOT / "scripts" / "seed_sim_workstation.py"
    spec = importlib.util.spec_from_file_location("seed_sim_workstation", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load seeder at {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _build_compliance_json() -> dict[str, Any]:
    prev_key = os.environ.get("FINANCE_DB_KEY")
    os.environ["FINANCE_DB_KEY"] = secrets.token_hex(32)
    try:
        with tempfile.TemporaryDirectory(prefix="deskside_export_") as tmp:
            tmp_dir = Path(tmp)
            live_db = tmp_dir / "sim_workstation.db"
            fin_db = tmp_dir / "sim_finance.db"
            drop_dir = tmp_dir / "sim_vault_drop"
            _load_seeder().seed(live_db, drop_dir)
            fconn = finance_db.connect(fin_db)
            try:
                finance.scan_vault(fconn, drop_dir=drop_dir, today=datetime.now(timezone.utc).date())
            finally:
                fconn.close()
            settings = Settings(
                _env_file=None,
                llm_base_url="http://127.0.0.1:8080/v1",
                db_path=live_db,
                finance_db_path=fin_db,
                vault_drop_dir=drop_dir,
                data_label="simulated",
                dev_repo_path=None,
                notes_dir=None,
                gmail_address="",
                gmail_app_password="",
                discord_bot_token="",
                discord_owner_id=0,
            )
            conn = store_db.connect(live_db)
            try:
                report = build_compliance_report(conn, settings)
            finally:
                conn.close()
            replacements = {
                str(live_db): "<temp_simulated>/sim_workstation.db",
                str(fin_db): "<temp_simulated>/sim_finance.db",
                str(drop_dir): "<temp_simulated>/sim_vault_drop",
                str(tmp_dir): "<temp_simulated>",
            }
            return _scrub_paths(report, replacements)
    finally:
        if prev_key is None:
            os.environ.pop("FINANCE_DB_KEY", None)
        else:
            os.environ["FINANCE_DB_KEY"] = prev_key


def main() -> int:
    version = _project_version()
    commit = _git_short_commit()
    generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    DOCS_EXPORTS.mkdir(parents=True, exist_ok=True)
    SITE_EXPORTS.mkdir(parents=True, exist_ok=True)

    workflow = _build_workflow_yaml(version, commit, generated_at)
    schemas = _build_schemas_json(version, commit, generated_at)
    compliance = _build_compliance_json()

    wf_path = DOCS_EXPORTS / "agent_workflow.yaml"
    sc_path = DOCS_EXPORTS / "agent_schemas.json"
    cp_path = DOCS_EXPORTS / "compliance_selfcheck_simulated.json"

    wf_path.write_text(yaml.safe_dump(workflow, sort_keys=False, allow_unicode=True), encoding="utf-8")
    sc_path.write_text(json.dumps(schemas, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    cp_path.write_text(json.dumps(compliance, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    for src in (wf_path, sc_path, cp_path):
        shutil.copy2(src, SITE_EXPORTS / src.name)

    print(f"[export_submission_configs] Wrote 3 files to {DOCS_EXPORTS} and mirrored to {SITE_EXPORTS}")
    print(f"  - {wf_path.name}: {wf_path.stat().st_size:,} bytes")
    print(f"  - {sc_path.name}: {sc_path.stat().st_size:,} bytes")
    print(f"  - {cp_path.name}: {cp_path.stat().st_size:,} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
