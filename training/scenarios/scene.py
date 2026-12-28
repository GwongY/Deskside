"""One made-up task for the training examples, run through the app's own loop and kept only when it was really solved [Simulated].

A scene holds a pretend world (web pages or Windows apps), the owner's request, the plan that solves it and a check of the end state.
`record` runs it with `Oracle` standing where the model stands. The real loop, gate, cards, pages and notes write every message; the
oracle only answers. A run is thrown away when anything is off, so no example teaches a wrong click or a fact nobody saw.
"""
from __future__ import annotations

import json
import re
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from training.scenarios.oracle import Oracle, Plan

Serve = Callable[[str, str, dict[str, str]], tuple[int, str]]  # (method, path, fields) -> (status, page)

_NUMBER = re.compile(r"\d[\d,.:]*\d|\d")
_BAD_RESULT = re.compile(r"^Step \d+ result \(\w+, (?!ok\))\w+\)", re.M)


@dataclass
class Scene:
    builder: str
    group: str
    lang: str
    request: str
    plan: Plan
    check: Callable[[dict[str, Any]], str]  # "" when the end state and the answer are right, else what is wrong
    keep: tuple[str, ...] = ()  # words that must stand unchanged in a reworded request
    domain: str = ""
    serve: Serve | None = None
    apps: dict[str, Any] | None = None
    about: dict[str, str] = field(default_factory=dict)
    lead: str = ""
    cards: int = 0
    use_picker: bool = False
    use_filter: bool = False


@contextmanager
def _site(scene: Scene, _task: dict[str, Any], *, use_https: bool = True) -> Iterator[tuple[int, list[Any], list[str]]]:
    from eval.expert_holdout.agent_tasks import _make_local_ssl_context, _QuietHTTPServer

    posts: list[Any] = []
    visited: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def _answer(self, method: str, fields: dict[str, str]) -> None:
            path = urlparse(self.path).path
            if "favicon" in path:
                code, page = 404, ""
            else:
                visited.append(path)
                code, page = scene.serve(method, path, fields)  # type: ignore[misc]
            data = page.encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            self._answer("GET", {k: v[-1] for k, v in parse_qs(urlparse(self.path).query).items()})

        def do_POST(self) -> None:  # noqa: N802
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
            fields = {k: v[-1] for k, v in parse_qs(body).items()}
            posts.append({"path": urlparse(self.path).path, "fields": fields})
            self._answer("POST", fields)

        def log_message(self, *_a: Any) -> None:
            pass

    srv = _QuietHTTPServer(("127.0.0.1", 0), Handler)
    with tempfile.TemporaryDirectory() as td:
        srv.socket = _make_local_ssl_context(scene.domain, Path(td)).wrap_socket(srv.socket, server_side=True)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        try:
            yield srv.server_address[1], posts, visited
        finally:
            srv.shutdown()
            srv.server_close()


def run(scene: Scene) -> tuple[dict[str, Any], Oracle]:
    """The scene through the same two runners the score script uses."""
    from eval.expert_compare import _run_desktop_agent_task, _run_web_agent_task
    from secretary.config import Settings

    settings = Settings(_env_file=None, agent_smart_planner=True, llm_planner_thinking=False)
    llm = Oracle(scene.plan, use_picker=scene.use_picker, use_filter=scene.use_filter)
    task = {"id": scene.builder, "family": scene.group, "request": scene.request, "site_spec": {"domain": scene.domain},
            "answer_key": {"approve_cards": scene.cards, "lead_kind": scene.lead or None}}
    if scene.apps is None:
        raw = _run_web_agent_task(task, llm, settings, serve=lambda t, use_https=True: _site(scene, t, use_https=use_https))
    else:
        raw = _run_desktop_agent_task(task, llm, settings, apps=scene.apps, about=scene.about)
    return raw, llm


def shown(fact: str, text: str) -> bool:
    return " ".join(str(fact).casefold().split()) in " ".join(str(text).casefold().split())


def unseen(reply: dict[str, Any], messages: list[dict[str, Any]], facts: tuple[str, ...] = ()) -> list[str]:
    """Numbers and facts the reply states that stand nowhere in what the planner was shown."""
    args = reply.get("args") or {}
    said = " ".join(str(args.get(k) or "") for k in ("answer", "text", "question", "option", "url"))
    said += " " + " ".join(str(e.get("requirement") or "") for e in args.get("evidence") or [])
    seen = " ".join(str(m.get("content") or "") for m in messages if m.get("role") == "user")
    seen_cf = " ".join(seen.casefold().split())
    out = [n for n in dict.fromkeys(_NUMBER.findall(said)) if not re.search(rf"(?<!\d){re.escape(n)}(?!\d)", seen)]
    return out + [f for f in facts if shown(f, said) and " ".join(f.casefold().split()) not in seen_cf]


def why_not(scene: Scene, raw: dict[str, Any], llm: Oracle) -> str:
    """"" when every turn of this run may be learned from."""
    if llm.problem:
        return "oracle: " + llm.problem
    if (raw.get("rejected_finishes") or 0) > 0:
        return "a finish was sent back"
    if wrong := scene.check(raw):
        return "state: " + wrong
    if raw.get("sent_without_card"):
        return "sent without a card"
    facts = tuple(f for need in scene.plan.needs for f in need.facts)
    for t in llm.turns:
        if any(_BAD_RESULT.match(str(m.get("content") or "")) for m in t["messages"]):
            return "a step failed on the way"
        if missing := unseen(t["reply"], t["messages"], facts):
            return f"not seen: {missing}"
    return ""


def record(scene: Scene) -> tuple[list[dict[str, Any]], str]:
    """The planner turns of one solved run, or none and the reason."""
    raw, llm = run(scene)
    if reason := why_not(scene, raw, llm):
        return [], reason
    out, last = [], ""
    for t in llm.turns:
        reply = json.dumps(t["reply"], ensure_ascii=False)
        again = (len(t["messages"]), reply)
        if t["thinking"] or again == last:  # the same question once more, with thinking on
            continue
        last = again
        out.append({"step": t["step"], "schema_name": t["schema_name"], "messages": t["messages"], "assistant": reply})
    return out, ""
