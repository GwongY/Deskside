"""OpenAI-compatible client for the local LLM (Strata).

- One process-wide lock: only one large model fits on the GPU, so calls queue.
- private=True (the default) refuses any non-local base URL: mail and marks never leave this PC.
- Output is constrained with a JSON schema and validated with pydantic.
- Every call is reported to on_log (step, tokens, model, ms, error) for run_log.
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Protocol, TypeVar, get_origin
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ValidationError

from secretary.domain import RunLogEntry

T = TypeVar("T", bound=BaseModel)

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
_THINK_BLOCK = re.compile(r"^\s*<think>.*?</think>\s*", re.DOTALL)
_GPU_LOCK = threading.Lock()


class PrivacyError(RuntimeError):
    """Private data was about to be sent to a non-local model."""


class ModelOfflineError(httpx.ConnectError):
    """The local model server is not running (nothing answers on its address). Raised at once, without the
    slow retry, and remembered for OFFLINE_TTL_S so the next request does not wait for it again."""


OFFLINE_TTL_S = 15.0
LOCAL_CONNECT_TIMEOUT_S = 1.5  # a model server on this PC accepts in milliseconds; Windows waits ~2 s per refusal


def model_unreachable(exc: BaseException) -> bool:
    """True when a model call failed because the server is gone or broken (no answer, or a 5xx after the retry),
    not because of a bad reply or a privacy refusal."""
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code >= 500
    return isinstance(exc, httpx.TransportError)


class LLMOutputError(RuntimeError):
    """The model's reply did not match the requested schema."""


def _wrap_bare_reply(schema: type[BaseModel], content: str) -> BaseModel | None:
    """Recover a reply that dropped the one-list-field wrapper, e.g. `{...item...}` for `{"items": [...]}`.

    The local model sometimes answers a single-entry result (typically "the whole mail is noise")
    with the bare entry instead of the wrapper object, even though the schema asks for the wrapper.
    The entry itself is still validated, so nothing unvalidated gets through.
    """
    fields = schema.model_fields
    if len(fields) != 1:
        return None
    name, info = next(iter(fields.items()))
    if get_origin(info.annotation) is not list:
        return None
    try:
        data = json.loads(content)
    except ValueError:
        return None
    if isinstance(data, list):
        wrapped: object = {name: data}
    elif isinstance(data, dict) and name not in data:
        wrapped = {name: [data]}
    else:
        return None
    try:
        return schema.model_validate(wrapped)
    except ValidationError:
        return None


class JsonLLM(Protocol):
    def complete_json(self, *, system: str, user: str, schema: type[T], step: str,
                      private: bool = True, max_tokens: int = 2000) -> T: ...


def is_local(base_url: str) -> bool:
    return (urlparse(base_url).hostname or "") in LOCAL_HOSTS


def inline_refs(schema: dict) -> dict:
    """Replace $ref pointers with their $defs so grammar-based decoders get a flat schema."""
    defs = schema.get("$defs", {})

    def resolve(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return resolve(defs[node["$ref"].split("/")[-1]])
            return {k: resolve(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [resolve(v) for v in node]
        return node

    return resolve(schema)


_SCHEMA_UNSUPPORTED_HINTS = ("json_schema", "response_format", "grammar", "unsupported")


class LLMClient:
    def __init__(self, base_url: str, model: str, timeout_s: float = 300.0, *,
                 on_log: Callable[[RunLogEntry], None] | None = None,
                 transport: httpx.BaseTransport | None = None, retry_wait_s: float = 5.0,
                 reasoning_effort: str | None = None, lora_by_step: dict[str, int] | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        # "none" turns off a reasoning model's hidden thinking, which otherwise eats the reply budget
        self.reasoning_effort = reasoning_effort or None
        # Campus experts: step -> llama-server LoRA adapter id. Every request then names every known adapter,
        # the chosen one at scale 1 and the rest at 0, so an expert never leaks into another step.
        self.lora_by_step = dict(lora_by_step or {})
        connect_s = min(LOCAL_CONNECT_TIMEOUT_S if is_local(self.base_url) else 10.0, timeout_s)
        self._http = httpx.Client(timeout=httpx.Timeout(timeout_s, connect=connect_s), transport=transport)
        self._offline_until = 0.0
        self._on_log = on_log
        self._retry_wait_s = retry_wait_s

    def mark_online(self) -> None:
        self._offline_until = 0.0

    def offline(self) -> bool:
        """True while a recent request found no model server on the address (cleared after OFFLINE_TTL_S)."""
        return time.monotonic() < self._offline_until

    def lora_for_step(self, step: str) -> list[dict[str, float]]:
        """The per-request adapter list for `step` (empty when no experts are configured)."""
        if not self.lora_by_step:
            return []
        chosen = self.lora_by_step.get(step)
        ids = sorted(set(self.lora_by_step.values()))
        return [{"id": i, "scale": 1.0 if i == chosen else 0.0} for i in ids]

    @staticmethod
    def _is_schema_unsupported_error(exc: httpx.HTTPStatusError) -> bool:
        if exc.response.status_code not in (400, 422):
            return False
        body = (exc.response.text or "").lower()
        return any(hint in body for hint in _SCHEMA_UNSUPPORTED_HINTS)

    def complete_json(self, *, system: str, user: str, schema: type[T], step: str,
                      private: bool = True, max_tokens: int = 2000) -> T:
        """One retry for server-side or connection failures (e.g. local server unloading or
        reloading the model mid-request). Falls back once from json_schema to json_object only
        if the server explicitly rejects strict json_schema/grammar parameters."""
        if private and not is_local(self.base_url):
            raise PrivacyError(f"refusing to send private data to non-local model at {self.base_url}")
        if self.offline():
            raise ModelOfflineError("the local model server is not running")
        try:
            return self._attempt(system=system, user=user, schema=schema, step=step, max_tokens=max_tokens)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            # Nothing answers: one quick second try (a server that is just reloading), then give up at once.
            time.sleep(min(self._retry_wait_s, 0.3))
            try:
                return self._attempt(system=system, user=user, schema=schema, step=step, max_tokens=max_tokens)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                self._offline_until = time.monotonic() + OFFLINE_TTL_S
                raise ModelOfflineError("the local model server is not running") from None
        except (httpx.TransportError, httpx.HTTPStatusError) as e:
            if isinstance(e, httpx.HTTPStatusError):
                if self._is_schema_unsupported_error(e):
                    return self._attempt(
                        system=system, user=user, schema=schema, step=step,
                        max_tokens=max_tokens, use_json_schema=False,
                    )
                if e.response.status_code < 500:
                    raise
            time.sleep(self._retry_wait_s)
            return self._attempt(system=system, user=user, schema=schema, step=step, max_tokens=max_tokens)

    def _attempt(self, *, system: str, user: str, schema: type[T], step: str, max_tokens: int,
                 use_json_schema: bool = True) -> T:
        response_format: dict = (
            {
                "type": "json_schema",
                "json_schema": {"name": schema.__name__, "strict": True,
                                "schema": inline_refs(schema.model_json_schema())},
            }
            if use_json_schema
            else {"type": "json_object"}
        )
        body = {
            "model": self.model,
            "temperature": 0,
            "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": response_format,
        }
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        if lora := self.lora_for_step(step):
            body["lora"] = lora
        started = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        tokens_in = tokens_out = None
        error: str | None = None
        try:
            with _GPU_LOCK:
                resp = self._http.post(f"{self.base_url}/chat/completions", json=body)
            resp.raise_for_status()
            try:
                data = resp.json()
            except ValueError:
                raise LLMOutputError(f"{step}: malformed JSON response from local server") from None
            usage = data.get("usage") or {}
            tokens_in, tokens_out = usage.get("prompt_tokens"), usage.get("completion_tokens")
            content = _THINK_BLOCK.sub("", data["choices"][0]["message"]["content"] or "")
            try:
                return schema.model_validate_json(content)
            except ValidationError as e:
                recovered = _wrap_bare_reply(schema, content)
                if recovered is not None:
                    return recovered  # type: ignore[return-value]
                # error_count only: pydantic messages quote the input, which may be private text
                raise LLMOutputError(f"{step}: reply did not match {schema.__name__} ({e.error_count()} errors)") from None
        except Exception as e:
            error = f"{type(e).__name__}: {e}"[:300]
            raise
        finally:
            if self._on_log:
                self._on_log(RunLogEntry(
                    started=started, finished=datetime.now(timezone.utc), step=step, model=self.model,
                    ms=int((time.perf_counter() - t0) * 1000), tokens_in=tokens_in,
                    tokens_out=tokens_out, error=error,
                ))


def server_status(base_url: str, *, timeout_s: float = 1.5,
                  transport: httpx.BaseTransport | None = None) -> dict[str, object]:
    """Is a model server answering on this PC's address? Reads its model list and loaded expert adapters.
    Sends nothing private (two GETs to the local server only)."""
    base = base_url.rstrip("/")
    if not is_local(base):
        return {"up": False, "models": [], "adapters": [], "error": "not_local"}
    out: dict[str, object] = {"up": False, "models": [], "adapters": [], "error": None}
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout_s, connect=timeout_s), transport=transport) as h:
            r = h.get(f"{base}/models")
            if r.status_code == 503:  # llama-server answers 503 while the model is still loading
                out["error"] = "loading"
                return out
            r.raise_for_status()
            data = r.json()
            out["up"] = True
            out["models"] = [str(m.get("id")) for m in (data.get("data") or []) if isinstance(m, dict)][:8]
            root = base[:-3] if base.endswith("/v1") else base
            try:
                a = h.get(f"{root}/lora-adapters")
                if a.status_code == 200 and isinstance(a.json(), list):
                    out["adapters"] = [{"id": x.get("id"), "file": str(x.get("path") or "").replace("\\", "/")
                                        .rsplit("/", 1)[-1]} for x in a.json() if isinstance(x, dict)][:8]
            except (httpx.HTTPError, ValueError):
                pass
    except (httpx.HTTPError, ValueError) as exc:
        out["error"] = "offline" if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)) else type(exc).__name__
    return out
