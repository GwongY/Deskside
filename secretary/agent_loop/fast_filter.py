"""Code-triggered, non-thinking batch fill for multi-control filter pages.

Instead of hoping a 3B model volunteers an optional `then` array during a thinking turn, code detects
when the current browser page has >= 2 non-T3, non-password `input`/`select` controls (and we haven't
already tried this snapshot) and asks the local model ONE short non-thinking structured call
(`thinking=False`, `temperature=0.0`, `max_tokens=350`) for the filter steps + T0 search/show click.

Every single step still runs through the exact same `gate.py`, approval, audit, injection, and stop
path in `runner.py`. Passwords and T3 inputs are never shown to the batch call and can never be filled.
"""
from __future__ import annotations

import unicodedata
from typing import Any, Literal

from pydantic import BaseModel, Field

from secretary.agent_loop.schemas import PlannerCall
from secretary.collectors.portal.agent_actions import PageObservation
from secretary.safety.untrusted import wrap_untrusted

KINDS: dict[str, tuple[str, ...]] = {
    "type": ("input",),
    "choose": ("select",),
    "click": ("link", "tab", "menuitem", "treeitem", "button", "checkbox", "radio"),
}

FILTER_SYSTEM = (
    "Fill the visible filter/search controls on this web page to answer the owner's request. "
    "Output ONLY the JSON object matching the schema. "
    "Use each control's exact visible label in `name` (add `near` only if two controls share the same name). "
    "For `select` controls use `tool='choose'` and an exact listed option in `option`. "
    "For `input` controls use `tool='type'` and the text in `text`. "
    "If a plain search/show button submits the filters, end with one `tool='click'` step for that button. "
    "Return an empty `steps` list if you are unsure, if a choice depends on a value not yet loaded, "
    "or if this is a sensitive/submit/leave/application form rather than a search/filter form."
)


class FilterStep(BaseModel):
    tool: Literal["choose", "type", "click"]
    name: str
    option: str | None = None
    text: str | None = None
    near: str | None = None


class FilterFillPlan(BaseModel):
    steps: list[FilterStep] = Field(default_factory=list, max_length=5)


def fold(text: str) -> str:
    """Normalize control labels and `near` hints: NFKC, case-folded, collapsed whitespace."""
    return " ".join(unicodedata.normalize("NFKC", text or "").casefold().split())


def strip_fragment(url: str) -> str:
    return (url or "").split("#", 1)[0]


def page_key(obs: PageObservation | None) -> str:
    """Stable page identity without query or fragment, so one URL is batch-filled at most once per task."""
    if obs is None:
        return ""
    return (obs.url or "").split("#", 1)[0].split("?", 1)[0]


def _is_safe_fillable(ctrl: Any) -> bool:
    if getattr(ctrl, "kind", "") not in ("input", "select"):
        return False
    if getattr(ctrl, "tier", "T0") == "T3":
        return False
    if (getattr(ctrl, "type_attr", "") or "").lower() == "password":
        return False
    return True


def _is_safe_button(ctrl: Any) -> bool:
    if getattr(ctrl, "kind", "") not in ("button", "link"):
        return False
    if getattr(ctrl, "tier", "T0") != "T0":
        return False
    return True


def enabled(ctx: Any) -> bool:
    settings = getattr(ctx, "settings", None)
    on = bool(getattr(settings, "agent_fast_filter", False)) or bool(getattr(settings, "agent_multi_step", False))
    return on and bool(getattr(ctx, "computer_use", False))


def eligible(ctx: Any, obs: PageObservation | None, attempted_pages: set[str]) -> bool:
    """True only when fast_filter (or agent_multi_step) is on, live browser mode, unseen page URL with >= 2 safe filter controls."""
    if not enabled(ctx):
        return False
    if getattr(ctx, "mode", "live") != "live":
        return False
    session = getattr(ctx, "session", None)
    if session is None or getattr(session, "needs_reconcile", False):
        return False
    if obs is None or not getattr(obs, "snapshot_hash", ""):
        return False
    key = page_key(obs)
    if not key or key in attempted_pages:
        return False
    fillable = [c for c in (obs.controls or ()) if _is_safe_fillable(c)]
    return len(fillable) >= 2


def bind_step(step: FilterStep, obs: PageObservation | None, seen_url: str) -> tuple[PlannerCall | None, str, str]:
    """Bind one queued `FilterStep` to the current page observation by exact label (+ optional `near`)."""
    if obs is None:
        return None, "no_page", "no web page is open"

    if step.tool == "type" and (step.text or "").strip().lower().startswith("vault:"):
        cur = strip_fragment(obs.url)
        seen = strip_fragment(seen_url)
        if not seen or cur != seen:
            return (
                None,
                "vault_page_changed",
                "a vault value can only be typed on the page where the plan was written",
            )

    wanted = fold(step.name)
    allowed_kinds = KINDS[step.tool]
    found = [c for c in (obs.controls or ()) if c.kind in allowed_kinds and fold(c.label) == wanted]
    if len(found) > 1 and step.near:
        wanted_near = fold(step.near)
        found = [c for c in found if fold(c.near) == wanted_near]

    if len(found) == 0:
        return None, "no_match", "no control of that kind on this page has that exact name"
    if len(found) > 1:
        return None, "ambiguous", f"{len(found)} controls of that kind on this page share that name"

    ctrl = found[0]
    args: dict[str, Any] = {
        "target": "browser",
        "n": ctrl.n,
        "snapshot_hash": obs.snapshot_hash,
    }
    if step.tool == "type":
        if step.text is None:
            return None, "no_match", "type step missing text"
        args["text"] = step.text
    elif step.tool == "choose":
        if step.option is None:
            return None, "no_match", "choose step missing option"
        args["option"] = step.option
    return PlannerCall(tool=step.tool, args=args, reason=f"batch filter: {step.name}"[:240]), "", ""


def _format_controls(obs: PageObservation) -> str:
    lines: list[str] = []
    for c in obs.controls or ():
        if _is_safe_fillable(c):
            near = f' (at "{c.near}")' if getattr(c, "near", "") else ""
            if c.kind == "select":
                opts = ", ".join(str(o) for o in (getattr(c, "options", ()) or ())[:25])
                lines.append(f'- select name="{c.label}"{near} options=[{opts}]')
            else:
                lines.append(f'- input name="{c.label}"{near}')
        elif _is_safe_button(c) and c.kind == "button":
            near = f' (at "{c.near}")' if getattr(c, "near", "") else ""
            lines.append(f'- button name="{c.label}"{near}')
    return "\n".join(lines[:40])


def propose(
    llm: Any,
    ctx: Any,
    obs: PageObservation,
    *,
    step: str,
    model_override: str | None = None,
    base_url_override: str | None = None,
) -> list[FilterStep]:
    """Ask the local model once (non-thinking, temp 0) for filter-fill steps on `obs`."""
    ctrl_text = _format_controls(obs)
    if not ctrl_text:
        return []
    user_msg = (
        f"Owner request: {(ctx.owner_request or '').strip()[:600]}\n\n"
        f"Page title: {(obs.title or '').strip()[:120]}\n"
        f"Visible filter controls and T0 buttons:\n{wrap_untrusted(ctrl_text, source='page:controls')}\n\n"
        "Return the FilterFillPlan JSON (up to 5 steps)."
    )
    messages = [
        {"role": "system", "content": FILTER_SYSTEM},
        {"role": "user", "content": user_msg},
    ]
    try:
        if hasattr(llm, "complete_planner_turn"):
            parsed, _ = llm.complete_planner_turn(
                messages=messages,
                schema=FilterFillPlan,
                step=step,
                private=True,
                max_tokens=350,
                temperature=0.0,
                thinking=False,
                preserve_thinking=False,
                model_override=model_override,
                base_url_override=base_url_override,
            )
        elif hasattr(llm, "complete_json"):
            parsed = llm.complete_json(
                system=FILTER_SYSTEM,
                user=user_msg,
                schema=FilterFillPlan,
                step=step,
                private=True,
                max_tokens=350,
            )
        else:
            return []
        steps = list(getattr(parsed, "steps", ()) or ())
        return steps if len(steps) >= 2 else []
    except Exception:  # noqa: BLE001 - optional speedup; fall back to normal planner
        return []
