"""A stand-in planner that really solves a made-up task [Simulated].

It gets the task's plan by name ("press Venues", "type the course into Course code"), and finds each control in the newest look
the planner's own messages show, as the real model must. It never guesses: a control or a fact that no step shows ends the run
with a `problem`, and the caller drops that run. Used to make training examples and to prove that each held-out task can be solved.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

_ROW = re.compile(r"^\s*\[(\d+)\] \(([^)]*)\)\s*(.*)$", re.S)
_RESULT = re.compile(r"^(?:Step|Owner approved step) (\d+) (?:result )?\((\w+), (\w+)\):")
_AGAIN = re.compile(r"do the same step again|make the same call again only if", re.I)


@dataclass(frozen=True)
class Act:
    """One step of the plan. `kind` is a tool name; `label` is what the control is called on the page."""

    kind: str
    reason: str = ""
    label: str = ""
    text: str = ""
    option: str = ""
    url: str = ""
    app: str = ""


@dataclass(frozen=True)
class Need:
    """One thing the owner asked for, and the words that must stand in the step that proves it."""

    requirement: str
    facts: tuple[str, ...]


@dataclass
class Plan:
    acts: list[Act]
    answer: str = ""
    needs: list[Need] = field(default_factory=list)
    question: str = ""
    apps: tuple[str, ...] = ()
    lead_word: str = ""  # the last button of a guided task, which the small check on the page names
    missing: str = "nothing"


def rows_of(text: str) -> list[tuple[int, str, str]]:
    """(number, role, label) of every control in one look."""
    _, found, listed = text.rpartition("controls: ")
    if not found:
        return []
    out = []
    for part in listed.split("<<<END-UNTRUSTED")[0].split(" | "):
        m = _ROW.match(part)
        if m:
            label = re.sub(r"( @\d+,\d+| options=\[.*\]| \(at \".*\"\))+\s*$", "", m.group(3).strip(), flags=re.S)
            out.append((int(m.group(1)), m.group(2), label.strip()))
    return out


def newest_rows(messages: list[dict[str, Any]]) -> list[tuple[int, str, str]]:
    for m in reversed(messages):
        if m.get("role") == "user" and (rows := rows_of(str(m.get("content") or ""))):
            return rows
    return []


def find(rows: list[tuple[int, str, str]], label: str, *, box: bool = False) -> int | None:
    """The one control with this name; the first of two that lead to the same place. No match: None, never a guess."""
    want = label.casefold()
    fits = [r for r in rows if not box or re.search(r"box|input|edit|select", r[1])]
    for test in (lambda x: x == want, lambda x: x.startswith(want), lambda x: want in x):
        hit = [n for n, _role, name in fits if test(name.casefold())]
        if hit:
            return hit[0]
    return None


def step_showing(messages: list[dict[str, Any]], facts: tuple[str, ...]) -> int | None:
    """The newest step whose own result shows all these facts."""
    for m in reversed(messages):
        text = str(m.get("content") or "")
        got = _RESULT.match(text)
        if m.get("role") == "user" and got and got.group(3) == "ok" and all(f.casefold() in text.casefold() for f in facts):
            return int(got.group(1))
    return None


class Oracle:
    """Stands where the model stands and keeps every planner turn it answered."""

    def __init__(self, plan: Plan, *, use_picker: bool = False, use_filter: bool = False) -> None:
        self.plan, self.use_picker, self.use_filter = plan, use_picker, use_filter
        self.at = 0
        self.problem = ""
        self.turns: list[dict[str, Any]] = []
        self._emitted = -1
        self._finished = 0

    # ---- the planner's turn

    def complete_planner_turn(self, *, messages: list[dict[str, Any]], schema: Any, step: str, thinking: bool = False, **_kw: Any) -> Any:
        name = getattr(schema, "__name__", "")
        if name == "EvidenceVerdict":
            return schema.model_validate({"proved": True, "reason": "The step shows it."}), {}
        if name == "AnswerVerdict":
            return schema.model_validate({"supported": True, "reason": "The steps show it."}), {}
        if name == "FilterFillPlan":
            return schema.model_validate({"steps": self._filter_steps(str(messages[-1].get("content") or ""))}), {}
        reply = self._next(messages, finish_form=name == "FinishCall")
        self.turns.append({"step": step, "schema_name": name, "thinking": thinking, "messages": json.loads(json.dumps(messages)),
                           "reply": reply, "act": self._emitted})
        return schema.model_validate(reply), {"role": "assistant", "content": json.dumps(reply, ensure_ascii=False)}

    def _give_up(self, why: str) -> dict[str, Any]:
        self.problem = self.problem or why
        return {"tool": "ask_user", "args": {"question": f"PROBLEM: {why}"}, "reason": "stuck"}

    def _next(self, messages: list[dict[str, Any]], *, finish_form: bool) -> dict[str, Any]:
        last = str(messages[-1].get("content") or "")
        if self._emitted >= 0 and self._emitted == self.at - 1 and _AGAIN.search(last) and not _RESULT.match(last):
            self.at -= 1  # the step was held back once with a question; it is right, so it is said again
        while self.at < len(self.plan.acts) and self._done_already(self.plan.acts[self.at], messages):
            self.at += 1
        if self.at < len(self.plan.acts):
            act, rows = self.plan.acts[self.at], newest_rows(messages)
            self._emitted = self.at
            self.at += 1
            args: dict[str, Any] = {}
            if act.kind == "open":
                args = {"url": act.url}
            elif act.kind == "look":
                args = {"target": "desktop", "app": act.app}
            else:
                n = (find(rows, act.label, box=True) if act.kind in ("type", "choose") else None) or find(rows, act.label)
                if n is None:
                    return self._give_up(f"no control {act.label!r} in {[r[2][:30] for r in rows][:12]}")
                args = {"target": "desktop", "n": n} if self.plan.apps else {"n": n}
                if act.kind == "type":
                    args["text"] = act.text
                elif act.kind == "choose":
                    args["option"] = act.option
            return {"tool": act.kind, "args": args, "reason": act.reason}
        if self.plan.question:
            return {"tool": "ask_user", "args": {"question": self.plan.question}, "reason": "The owner must choose"}
        self._finished += 1
        if self._finished > 3:
            return self._give_up("the finish was sent back: " + last[:200])
        self._emitted = -1
        args = {"answer": self.plan.answer}
        evidence = []
        for need in self.plan.needs:
            shown = step_showing(messages, need.facts)
            if shown is None:
                return self._give_up(f"no step shows {need.facts}")
            evidence.append({"requirement": need.requirement, "step": shown})
        if evidence:
            args["evidence"] = evidence
        reply = {"tool": "finish", "args": args}
        return reply if finish_form else {**reply, "reason": "Everything asked for is done"}

    def _done_already(self, act: Act, messages: list[dict[str, Any]]) -> bool:
        """The app was opened by code, or the filter boxes were filled in one go."""
        if act.kind == "look":
            return any(f"app={act.app} " in str(m.get("content") or "") and "result (look, ok)" in str(m.get("content") or "")
                       for m in messages if m.get("role") == "user")
        return bool(self.use_filter and self._filled and act in self._filled)

    # ---- the small questions around the planner

    _filled: tuple[Act, ...] = ()

    def _filter_steps(self, shown: str) -> list[dict[str, Any]]:
        if not self.use_filter:
            return []
        steps, used = [], []
        for act in self.plan.acts[self.at:]:
            name = re.search(rf'name="({re.escape(act.label)}[^"]*)"', shown, re.I) if act.label else None
            if act.kind not in ("type", "choose", "click") or name is None:
                break
            steps.append({"tool": act.kind, "name": name.group(1), **({"text": act.text} if act.kind == "type" else {}),
                          **({"option": act.option} if act.kind == "choose" else {})})
            used.append(act)
        self._filled = tuple(used) if len(steps) >= 2 else ()
        return steps if len(steps) >= 2 else []

    def short_reply(self, *, messages: list[dict[str, Any]], step: str, begin: str = "", **_kw: Any) -> tuple[str, float]:
        last = str(messages[-1].get("content") or "")
        if step == "app_choice":
            return ", ".join(self.plan.apps) or "none", 0.99
        if step == "app_missing":
            return self.plan.missing, 0.99
        if step == "app_about":
            return "", 0.0
        if step == "agent_lead":
            word = self.plan.lead_word
            return (word, 0.99) if word and word.casefold() in last.casefold().split("buttons:")[-1] else ("OTHER", 0.99)
        if step.startswith("agent_pick"):
            return self._pick(messages, last, begin)
        return "", 0.0  # not sure: the planner decides

    def _pick(self, messages: list[dict[str, Any]], last: str, begin: str) -> tuple[str, float]:
        if begin.startswith("Reply"):
            page = last.split("Quick check.")[0].casefold()
            done = self.at >= len(self.plan.acts) and bool(self.plan.needs)
            shown = done and all(f.casefold() in page for need in self.plan.needs for f in need.facts)
            return ("yes" if shown and self.use_picker else "no"), 0.99
        if self.use_picker and self.at < len(self.plan.acts):
            act = self.plan.acts[self.at]
            if act.kind == "click" and re.search(rf"(?im)^\W*{re.escape(act.label)}\W*$", last):
                self.at += 1
                return act.label, 0.99
        return "OTHER", 0.99

    def complete_json(self, *, schema: Any, **_kw: Any) -> Any:
        return schema.model_validate({})
