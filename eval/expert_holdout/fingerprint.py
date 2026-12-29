"""Prompt, schema, and tool-list fingerprints computed directly from live code.

Saved in held-out test manifests, training data manifests, and `training/snapshot.json`.
Every evaluation and data-generation script checks these fingerprints before running so
stale prompts, schemas, or tool lists are caught immediately (only `expert_compare.py
--final-check` may bypass with an explicit flag).
"""
from __future__ import annotations

import hashlib
import inspect
import json
from typing import Any, Iterable

from secretary.agent_loop import app_choice, lead_there, runner, schemas
from secretary.chat import ai_router
from secretary.pipeline import eligibility, extract, triage


class FingerprintMismatchError(RuntimeError):
    """Raised when saved prompt/schema/tool fingerprints differ from current code."""


def _sha256_json(payload: Any) -> str:
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _agent_fingerprint() -> str:
    payload = {
        "planner_system": runner.PLANNER_SYSTEM,
        "cu_planner_system": runner.COMPUTER_USE_PLANNER_SYSTEM,
        "tools_block_base": schemas.tools_prompt_block(computer_use=False),
        "tools_block_cu": schemas.tools_prompt_block(computer_use=True),
        "planner_call_schema": schemas.PlannerCall.model_json_schema(),
        "finish_call_schema": schemas.FinishCall.model_json_schema(),
        "filled_by_code": {k: sorted(v) for k, v in schemas.FILLED_BY_CODE.items()},
        "thinking_max_tokens": runner.THINKING_MAX_TOKENS,
        "lead_note": lead_there.NOTE,
        "lead_look_on": lead_there.LOOK_ON,
        "lead_not_in_words": lead_there.NOT_IN_WORDS,
        "lead_not_this": lead_there.NOT_THIS,
        "lead_kinds": sorted(lead_there.KINDS),
    }
    return _sha256_json(payload)


def _apps_fingerprint() -> str:
    payload = {
        "apps_needed_src": inspect.getsource(app_choice.apps_needed),
        "missing_part_src": inspect.getsource(app_choice.missing_part),
        "apps_needed_builder": (
            inspect.getsource(app_choice.build_apps_needed_messages)
            if hasattr(app_choice, "build_apps_needed_messages")
            else ""
        ),
        "missing_part_builder": (
            inspect.getsource(app_choice.build_missing_part_messages)
            if hasattr(app_choice, "build_missing_part_messages")
            else ""
        ),
    }
    return _sha256_json(payload)


def _mail_fingerprint() -> str:
    payload = {
        "extract_system": extract.SYSTEM_PROMPT,
        "extract_schema": extract.ExtractResult.model_json_schema(),
        "triage_student_system": triage.STUDENT_SYSTEM,
        "triage_system": triage.SYSTEM,
        "triage_schema": triage.TriageDecision.model_json_schema(),
        "eligibility_system": eligibility.SYSTEM,
        "eligibility_schema": eligibility.EligibilityResult.model_json_schema(),
    }
    return _sha256_json(payload)


def _chat_fingerprint() -> str:
    payload = {
        "step1_system": ai_router._STEP1_SYSTEM,
        "step2_system": ai_router._STEP2_SYSTEM,
        "groups": ai_router.GROUPS,
        "group_actions": ai_router.GROUP_ACTIONS,
        "pc_apps": ai_router.PC_APPS,
        "friends": ai_router.FRIENDS,
        "health": ai_router.HEALTH,
        "this_pc": ai_router.THIS_PC,
        "group_pick": ai_router.GroupPick.model_json_schema(),
        "not_health_pick": ai_router.NotHealthPick.model_json_schema(),
        "plain_group_pick": ai_router.PlainGroupPick.model_json_schema(),
        "action_pick": ai_router.ActionPick.model_json_schema(),
    }
    return _sha256_json(payload)


def compute_fingerprints() -> dict[str, str]:
    """Return deterministic SHA-256 fingerprints per expert step group from current code."""
    return {
        "agent": _agent_fingerprint(),
        "apps": _apps_fingerprint(),
        "mail": _mail_fingerprint(),
        "chat": _chat_fingerprint(),
    }


def verify_fingerprints(
    saved: dict[str, str],
    *,
    steps: Iterable[str] | None = None,
    context: str = "manifest",
) -> None:
    """Raise FingerprintMismatchError if any required step fingerprint differs from current code."""
    live = compute_fingerprints()
    keys = list(steps) if steps is not None else sorted(live.keys())
    mismatches: list[str] = []
    for k in keys:
        if k not in live:
            continue
        if saved.get(k) != live[k]:
            mismatches.append(f"{k}: saved={str(saved.get(k))[:12]} live={live[k][:12]}")
    if mismatches:
        raise FingerprintMismatchError(
            f"Prompt/schema/tool fingerprint mismatch in {context}: {', '.join(mismatches)}"
        )
