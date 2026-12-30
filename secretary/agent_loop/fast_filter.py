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

DESKTOP_KINDS: dict[str, tuple[str, ...]] = {
    "type": ("edit", "box"),
    "choose": ("combobox",),
    "click": ("button", "hyperlink", "tabitem", "listitem", "menuitem", "checkbox", "radiobutton"),
}

FILTER_SYSTEM = (
    "Fill the visible filter/search controls on this web page to answer the owner's request. "
    "Output ONLY the JSON object matching the schema. "
    "Use each control's exact visible label in `name` (add `near` only if two controls share the same name). "
    "For `select` controls use `tool='choose'` and an exact listed option in `option`. "
    "For `input` controls use `tool='type'` and the text in `text`. "
    "When an input's placeholder or label shows a plain number (e.g. '20'), enter digits only (e.g. '50', not '50+'). "
    "If a plain search/show button submits the filters, end with one `tool='click'` step for that button. "
    "Return an empty `steps` list if you are unsure, if a choice depends on a value not yet loaded, "
    "or if this is a sensitive/submit/leave/application form rather than a search/filter form."
)

DESKTOP_FORM_SYSTEM = (
    "Fill the visible input/select controls in this Windows app to fulfill the owner's request. "
    "Output ONLY the JSON object matching the schema. "
    "Use each control's exact visible label in `name`. "
    "For `combobox` controls use `tool='choose'` and an exact listed option in `option`. "
    "For `edit`/`box` controls use `tool='type'` and the text in `text` (only text the owner asked for; never invent details). "
    "If a listed `- button name=...` applies or saves the form without sending/deleting/paying, you may end with one `tool='click'` step for that exact button (never the window title or an unlisted control). "
    "Return an empty `steps` list if you are unsure, if a detail is missing, or if only one control needs input."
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


def is_desktop_obs(obs: Any) -> bool:
    return obs is not None and hasattr(obs, "window_id") and hasattr(obs, "app_id")


def seen_key(obs: Any) -> str:
    """Stable surface identity for vault-binding across steps of one batch plan."""
    if obs is None:
        return ""
    if is_desktop_obs(obs):
        return f"desktop:{obs.window_id}:{obs.title or obs.app_id}"
    return str(getattr(obs, "url", "") or "")


def page_key(obs: Any) -> str:
    """Stable page or desktop-form identity so one screen is batch-filled at most once per task."""
    if obs is None:
        return ""
    if is_desktop_obs(obs):
        labels = ",".join(sorted(fold(c.label) for c in (obs.controls or ()) if _is_safe_fillable(c)))
        return f"desktop:{obs.window_id}:{obs.title or obs.app_id}:{labels}"
    return (obs.url or "").split("#", 1)[0].split("?", 1)[0]


def _is_safe_fillable(ctrl: Any) -> bool:
    if hasattr(ctrl, "control_type"):
        if getattr(ctrl, "control_type", "") not in ("edit", "box", "combobox"):
            return False
        if not getattr(ctrl, "is_enabled", True):
            return False
        if getattr(ctrl, "tier", "T0") == "T3":
            return False
        if getattr(ctrl, "is_password", False):
            return False
        return bool((getattr(ctrl, "label", "") or "").strip())
    if getattr(ctrl, "kind", "") not in ("input", "select"):
        return False
    if getattr(ctrl, "tier", "T0") == "T3":
        return False
    if (getattr(ctrl, "type_attr", "") or "").lower() == "password":
        return False
    return True


def _is_safe_button(ctrl: Any) -> bool:
    if hasattr(ctrl, "control_type"):
        if getattr(ctrl, "control_type", "") not in ("button", "hyperlink"):
            return False
        if not getattr(ctrl, "is_enabled", True) or getattr(ctrl, "is_password", False):
            return False
        return getattr(ctrl, "tier", "T0") == "T0" and bool((getattr(ctrl, "label", "") or "").strip())
    if getattr(ctrl, "kind", "") not in ("button", "link"):
        return False
    if getattr(ctrl, "tier", "T0") != "T0":
        return False
    return True


def enabled(ctx: Any) -> bool:
    settings = getattr(ctx, "settings", None)
    on = bool(getattr(settings, "agent_fast_filter", False)) or bool(getattr(settings, "agent_multi_step", False))
    return on and bool(getattr(ctx, "computer_use", False))


def eligible(ctx: Any, obs: Any, attempted_pages: set[str]) -> bool:
    """True when fast_filter (or agent_multi_step) is on, live mode, unseen page/desktop form with >= 2 safe controls."""
    if not enabled(ctx):
        return False
    if getattr(ctx, "mode", "live") != "live":
        return False
    session = getattr(ctx, "session", None)
    if session is None or getattr(session, "needs_reconcile", False):
        return False
    if obs is None or not getattr(obs, "snapshot_hash", ""):
        return False
    if is_desktop_obs(obs):
        if (getattr(obs, "has_password", False) or getattr(session, "unread", False)
                or getattr(obs, "source_backend", "uia") == "picture"):
            return False
    key = page_key(obs)
    if not key or key in attempted_pages:
        return False
    fillable = [c for c in (obs.controls or ()) if _is_safe_fillable(c)]
    return len(fillable) >= 2


def bind_step(step: FilterStep, obs: Any, seen_url: str) -> tuple[PlannerCall | None, str, str]:
    """Bind one queued `FilterStep` to the current browser or desktop observation by exact label (+ optional `near`)."""
    if obs is None:
        return None, "no_page", "no web page or window is open"

    desktop = is_desktop_obs(obs)
    if step.tool == "type" and (step.text or "").strip().lower().startswith("vault:"):
        cur = seen_key(obs) if desktop else strip_fragment(obs.url)
        seen = seen_url if desktop else strip_fragment(seen_url)
        if not seen or cur != seen:
            return (
                None,
                "vault_page_changed",
                "a vault value can only be typed on the page or window where the plan was written",
            )

    wanted = fold(step.name)
    if desktop:
        allowed_types = DESKTOP_KINDS[step.tool]
        found = [
            c for c in (obs.controls or ())
            if getattr(c, "control_type", "") in allowed_types
            and getattr(c, "is_enabled", True)
            and not getattr(c, "is_password", False)
            and fold(c.label) == wanted
        ]
    else:
        allowed_kinds = KINDS[step.tool]
        found = [c for c in (obs.controls or ()) if c.kind in allowed_kinds and fold(c.label) == wanted]
        if not found:
            found = [
                c for c in (obs.controls or ())
                if c.kind in allowed_kinds
                and c.kind in ("input", "select", "checkbox", "radio")
                and c.near
                and fold(c.near) == wanted
            ]
        if len(found) > 1 and step.near:
            wanted_near = fold(step.near)
            found = [c for c in found if fold(c.near) == wanted_near]

    if len(found) == 0:
        return None, "no_match", "no control of that kind on this screen has that exact name"
    if len(found) > 1:
        return None, "ambiguous", f"{len(found)} controls of that kind on this screen share that name"

    ctrl = found[0]
    args: dict[str, Any] = {
        "target": "desktop" if desktop else "browser",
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


def _format_controls(obs: Any) -> str:
    lines: list[str] = []
    desktop = is_desktop_obs(obs)
    for c in obs.controls or ():
        if _is_safe_fillable(c):
            near = f' (at "{c.near}")' if (not desktop and getattr(c, "near", "")) else ""
            is_select = (c.control_type == "combobox") if desktop else (c.kind == "select")
            if is_select:
                opts = ", ".join(str(o) for o in (getattr(c, "options", ()) or ())[:25])
                kind_lbl = "combobox" if desktop else "select"
                lines.append(f'- {kind_lbl} name="{c.label}"{near} options=[{opts}]')
            else:
                kind_lbl = getattr(c, "control_type", "input") if desktop else "input"
                val = f' value="{str(c.value)[:60]}"' if (desktop and getattr(c, "value", "")) else ""
                lines.append(f'- {kind_lbl} name="{c.label}"{near}{val}')
        elif _is_safe_button(c) and (c.control_type == "button" if desktop else c.kind == "button"):
            near = f' (at "{c.near}")' if (not desktop and getattr(c, "near", "")) else ""
            lines.append(f'- button name="{c.label}"{near}')
    return "\n".join(lines[:40])


def propose(
    llm: Any,
    ctx: Any,
    obs: Any,
    *,
    step: str,
    model_override: str | None = None,
    base_url_override: str | None = None,
) -> list[FilterStep]:
    """Ask the local model once (non-thinking, temp 0) for filter/form-fill steps on `obs`."""
    ctrl_text = _format_controls(obs)
    if not ctrl_text:
        return []
    desktop = is_desktop_obs(obs)
    system_prompt = DESKTOP_FORM_SYSTEM if desktop else FILTER_SYSTEM
    source = "app:controls" if desktop else "page:controls"
    header = f"App window: {(obs.title or obs.app_id or '').strip()[:120]}" if desktop else f"Page title: {(obs.title or '').strip()[:120]}"
    user_msg = (
        f"Owner request: {(ctx.owner_request or '').strip()[:600]}\n\n"
        f"{header}\n"
        f"Visible fillable controls and T0 buttons:\n{wrap_untrusted(ctrl_text, source=source)}\n\n"
        "Return the FilterFillPlan JSON (up to 5 steps)."
    )
    messages = [
        {"role": "system", "content": system_prompt},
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
                system=system_prompt,
                user=user_msg,
                schema=FilterFillPlan,
                step=step,
                private=True,
                max_tokens=350,
            )
        else:
            return []
        steps = list(getattr(parsed, "steps", ()) or ())
        if desktop:
            safe_buttons = {
                fold(c.label)
                for c in (obs.controls or ())
                if _is_safe_button(c) and getattr(c, "control_type", "") == "button"
            }
            steps = [s for s in steps if s.tool != "click" or fold(s.name) in safe_buttons]
        return steps if len(steps) >= 2 else []
    except Exception:  # noqa: BLE001 - optional speedup; fall back to normal planner
        return []
