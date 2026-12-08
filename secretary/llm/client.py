"""OpenAI-compatible client for the local LLM (Strata).

- One process-wide lock: only one large model fits on the GPU, so calls queue.
- private=True (the default) refuses any non-local base URL: mail and marks never leave this PC.
- Output is constrained with a JSON schema and validated with pydantic.
- Every call is reported to on_log (step, tokens, model, ms, error) for run_log.
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Protocol, TypeVar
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


class LLMOutputError(RuntimeError):
    """The model's reply did not match the requested schema."""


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


class LLMClient:
    def __init__(self, base_url: str, model: str, timeout_s: float = 300.0, *,
                 on_log: Callable[[RunLogEntry], None] | None = None,
                 transport: httpx.BaseTransport | None = None, retry_wait_s: float = 5.0,
                 reasoning_effort: str | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        # "none" turns off a reasoning model's hidden thinking, which otherwise eats the reply budget
        self.reasoning_effort = reasoning_effort or None
        self._http = httpx.Client(timeout=timeout_s, transport=transport)
        self._on_log = on_log
        self._retry_wait_s = retry_wait_s

    def complete_json(self, *, system: str, user: str, schema: type[T], step: str,
                      private: bool = True, max_tokens: int = 2000) -> T:
        """One retry for server-side or connection failures (e.g. local server unloading or
        reloading the model mid-request). Bad requests and bad output are not retried."""
        if private and not is_local(self.base_url):
            raise PrivacyError(f"refusing to send private data to non-local model at {self.base_url}")
        try:
            return self._attempt(system=system, user=user, schema=schema, step=step, max_tokens=max_tokens)
        except (httpx.TransportError, httpx.HTTPStatusError) as e:
            if isinstance(e, httpx.HTTPStatusError) and e.response.status_code < 500:
                raise
            time.sleep(self._retry_wait_s)
            return self._attempt(system=system, user=user, schema=schema, step=step, max_tokens=max_tokens)

    def _attempt(self, *, system: str, user: str, schema: type[T], step: str, max_tokens: int) -> T:
        body = {
            "model": self.model,
            "temperature": 0,
            "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": schema.__name__, "strict": True,
                                "schema": inline_refs(schema.model_json_schema())},
            },
        }
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        started = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        tokens_in = tokens_out = None
        error: str | None = None
        try:
            with _GPU_LOCK:
                resp = self._http.post(f"{self.base_url}/chat/completions", json=body)
            resp.raise_for_status()
            data = resp.json()
            usage = data.get("usage") or {}
            tokens_in, tokens_out = usage.get("prompt_tokens"), usage.get("completion_tokens")
            content = _THINK_BLOCK.sub("", data["choices"][0]["message"]["content"] or "")
            try:
                return schema.model_validate_json(content)
            except ValidationError as e:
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
