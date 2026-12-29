"""OpenAI-compatible client for the local LLM (llama-server).

- One process-wide lock: only one large model fits on the GPU, so calls queue.
- private=True (the default) refuses any non-local base URL: mail and marks never leave this PC.
- Output is constrained with a JSON schema and validated with pydantic.
- Every call is reported to on_log (step, tokens, model, ms, error) for run_log.
"""
from __future__ import annotations

import json
import math
import re
import threading
import time
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any, Callable, Protocol, TypeVar, get_origin
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ValidationError

from secretary.domain import RunLogEntry
from secretary.llm.toolcall import FENCED_JSON, TOOL_CALL_XML, XML_ARGS, XML_NAME, parse_xml_func_call

T = TypeVar("T", bound=BaseModel)

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
_THINK_BLOCK = re.compile(r"^\s*<think>.*?</think>\s*", re.DOTALL)
_TEMPLATE_KWARGS_HINTS = ("chat_template_kwargs", "enable_thinking", "preserve_thinking", "unknown", "extra")
_GPU_LOCK = threading.Lock()


def parse_tool_call_text(content: str, schema: type[T]) -> T:
    """Parse a planner reply as strict JSON, fenced JSON in prose, or XML `<tool_call>...</tool_call>`.
    Never quotes private text in errors."""
    text = _THINK_BLOCK.sub("", content or "").strip()
    if not text:
        raise LLMOutputError("the reply was empty")
    cleaned = text
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else ""
        cleaned = cleaned.rsplit("```", 1)[0].strip()
    try:
        return schema.model_validate_json(cleaned)
    except ValidationError:
        pass
    for fm in FENCED_JSON.finditer(text):
        try:
            obj = json.loads(fm.group(1))
            if isinstance(obj, dict) and "name" in obj and "tool" not in obj:
                obj = {"tool": obj["name"], "args": obj.get("arguments") or obj.get("args") or {},
                       "reason": str(obj.get("reason") or "")}
            return schema.model_validate(obj)
        except (ValueError, ValidationError):
            continue
    xml_match = TOOL_CALL_XML.search(text)
    if xml_match:
        inner = xml_match.group(1).strip()
        try:
            obj = json.loads(inner)
            if isinstance(obj, dict) and "name" in obj and "tool" not in obj:
                obj = {"tool": obj["name"], "args": obj.get("arguments") or obj.get("args") or {},
                       "reason": str(obj.get("reason") or "")}
            return schema.model_validate(obj)
        except (ValueError, ValidationError):
            nm = XML_NAME.search(inner)
            am = XML_ARGS.search(inner)
            if nm:
                raw_args = am.group(1).strip() if am else "{}"
                try:
                    parsed_args = json.loads(raw_args) if raw_args else {}
                except ValueError:
                    raise LLMOutputError("planner XML tool_call arguments were not valid JSON") from None
                try:
                    return schema.model_validate({"tool": nm.group(1).strip(), "args": parsed_args})
                except ValidationError as exc:
                    raise LLMOutputError(
                        f"planner XML tool_call did not match {schema.__name__} ({exc.error_count()} errors)"
                    ) from None
            func_obj = parse_xml_func_call(inner)
            if func_obj is not None:
                try:
                    return schema.model_validate(func_obj)
                except ValidationError as exc:
                    raise LLMOutputError(
                        f"planner XML tool_call did not match {schema.__name__} ({exc.error_count()} errors)"
                    ) from None
    func_obj = parse_xml_func_call(text)
    if func_obj is not None:
        try:
            return schema.model_validate(func_obj)
        except ValidationError as exc:
            raise LLMOutputError(
                f"planner XML tool_call did not match {schema.__name__} ({exc.error_count()} errors)"
            ) from None
    start = cleaned.find("{")
    if start >= 0:
        try:
            obj, _ = json.JSONDecoder().raw_decode(cleaned[start:])
            if isinstance(obj, dict) and "name" in obj and "tool" not in obj:
                obj = {"tool": obj["name"], "args": obj.get("arguments") or obj.get("args") or {},
                       "reason": str(obj.get("reason") or "")}
            return schema.model_validate(obj)
        except ValidationError as exc:  # field names and rules only, never the reply's own text
            why = "; ".join(f"{'.'.join(str(p) for p in e['loc'])[:60] or 'reply'}: {e['type']}" for e in exc.errors()[:4])
            raise LLMOutputError(f"planner reply did not match {schema.__name__} ({why})") from None
        except ValueError:
            pass
    raise LLMOutputError(f"planner reply did not match {schema.__name__} (not a JSON object)")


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


class ReplyCutShort(Exception):
    """A reply was stopped while it was being written, because the caller already knew enough. `text` is what came."""

    def __init__(self, text: str) -> None:
        super().__init__("reply stopped early")
        self.text = text


class LLMOutputError(RuntimeError):
    """The model's reply did not match the requested schema."""


def server_failure(exc: BaseException) -> str | None:
    """A short reason when the running model server answered with an error or too slowly, else None.

    Never includes the response text. ModelOfflineError (nothing listening) is not one: callers handle it themselves.
    """
    if isinstance(exc, httpx.HTTPStatusError):
        return f"error {exc.response.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "no answer in time"
    return None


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


def every_field(schema: dict) -> None:
    """For `ConfigDict(json_schema_extra=every_field)`: the model must write every field, null included. A grammar
    lets it skip a field that has a default, and a small model then skips the title and the time it was asked for."""
    schema["required"] = list(schema.get("properties", {}))


_SCHEMA_UNSUPPORTED_HINTS = ("json_schema", "response_format", "grammar", "unsupported")


class LLMClient:
    def __init__(self, base_url: str, model: str, timeout_s: float = 300.0, *,
                 on_log: Callable[[RunLogEntry], None] | None = None,
                 transport: httpx.BaseTransport | None = None, retry_wait_s: float = 5.0,
                 reasoning_effort: str | None = None, lora_by_step: dict[str, int] | None = None,
                 probe_lora_adapters: bool | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        # "none" turns off a reasoning model's hidden thinking, which otherwise eats the reply budget
        self.reasoning_effort = reasoning_effort or None
        # Campus experts: step -> llama-server LoRA adapter id. Every request names every known adapter
        # (configured AND discovered on llama-server), the chosen one at scale 1 and the rest at 0, so an
        # expert loaded on the server never leaks into unrelated steps (llama-server b13435 applies loaded
        # LoRAs at full strength whenever "lora" is omitted).
        self.lora_by_step = dict(lora_by_step or {})
        self._probe_lora_adapters = (
            (transport is None and is_local(self.base_url))
            if probe_lora_adapters is None
            else bool(probe_lora_adapters)
        )
        self._discovered_lora_ids: list[int] | None = None
        self._lora_probe_lock = threading.Lock()
        connect_s = min(LOCAL_CONNECT_TIMEOUT_S if is_local(self.base_url) else 10.0, timeout_s)
        self._http = httpx.Client(timeout=httpx.Timeout(timeout_s, connect=connect_s), transport=transport)
        self._offline_until = 0.0
        self._on_log = on_log
        self._retry_wait_s = retry_wait_s

    def mark_online(self) -> None:
        self._offline_until = 0.0
        self._discovered_lora_ids = None

    def offline(self) -> bool:
        """True while a recent request found no model server on the address (cleared after OFFLINE_TTL_S)."""
        return time.monotonic() < self._offline_until

    def _ensure_lora_ids(self) -> list[int]:
        if not self._probe_lora_adapters:
            return []
        if self._discovered_lora_ids is not None:
            return self._discovered_lora_ids
        with self._lora_probe_lock:
            if self._discovered_lora_ids is not None:
                return self._discovered_lora_ids
            root = self.base_url[:-3] if self.base_url.endswith("/v1") else self.base_url
            ids: list[int] = []
            try:
                resp = self._http.get(f"{root}/lora-adapters", timeout=LOCAL_CONNECT_TIMEOUT_S)
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, list):
                        ids = sorted({
                            int(item["id"])
                            for item in data
                            if isinstance(item, dict) and isinstance(item.get("id"), int) and not isinstance(item.get("id"), bool)
                        })
            except (httpx.HTTPError, ValueError):
                ids = []
            self._discovered_lora_ids = ids
            return ids

    def _resolve_lora_id(self, step: str) -> int | None:
        if step in self.lora_by_step:
            return self.lora_by_step[step]
        best_prefix_len = -1
        best_id: int | None = None
        for pattern, adapter_id in self.lora_by_step.items():
            if pattern.endswith("*"):
                prefix = pattern[:-1]
                if step.startswith(prefix) and len(prefix) > best_prefix_len:
                    best_prefix_len = len(prefix)
                    best_id = adapter_id
        return best_id

    def lora_for_step(self, step: str, *, force_plain: bool = False) -> list[dict[str, float]]:
        """The per-request adapter list for `step` (zeroing any adapter not assigned to `step`).

        Exact step matches win over trailing-`*` prefix patterns (longest prefix wins). When
        `force_plain=True`, every known adapter receives scale 0.0. Always returns every known
        adapter id whenever any adapter is configured or loaded so llama-server never leaves
        a previous request's adapter active.
        """
        ids = sorted(set(self.lora_by_step.values()) | set(self._ensure_lora_ids()))
        if not ids:
            return []
        chosen = None if force_plain else self._resolve_lora_id(step)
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
        parsed, _ = self._complete_json_impl(
            system=system, user=user, schema=schema, step=step,
            private=private, max_tokens=max_tokens, top_logprobs=0,
        )
        return parsed

    def complete_json_with_logprobs(self, *, system: str, user: str, schema: type[T], step: str,
                                    private: bool = True, max_tokens: int = 2000,
                                    top_logprobs: int = 5) -> tuple[T, list[dict[str, Any]]]:
        """Like `complete_json`, also requesting token logprobs from the local server (empty list if omitted)."""
        return self._complete_json_impl(
            system=system, user=user, schema=schema, step=step,
            private=private, max_tokens=max_tokens, top_logprobs=max(1, top_logprobs),
        )

    def _complete_json_impl(self, *, system: str, user: str, schema: type[T], step: str,
                            private: bool, max_tokens: int, top_logprobs: int) -> tuple[T, list[dict[str, Any]]]:
        if private and not is_local(self.base_url):
            raise PrivacyError(f"refusing to send private data to non-local model at {self.base_url}")
        if self.offline():
            raise ModelOfflineError("the local model server is not running")
        try:
            return self._attempt(
                system=system, user=user, schema=schema, step=step,
                max_tokens=max_tokens, top_logprobs=top_logprobs,
            )
        except (httpx.ConnectError, httpx.ConnectTimeout):
            # Nothing answers: one quick second try (a server that is just reloading), then give up at once.
            time.sleep(min(self._retry_wait_s, 0.3))
            try:
                return self._attempt(
                    system=system, user=user, schema=schema, step=step,
                    max_tokens=max_tokens, top_logprobs=top_logprobs,
                )
            except (httpx.ConnectError, httpx.ConnectTimeout):
                self._offline_until = time.monotonic() + OFFLINE_TTL_S
                self._discovered_lora_ids = None
                raise ModelOfflineError("the local model server is not running") from None
        except (httpx.TransportError, httpx.HTTPStatusError) as e:
            if isinstance(e, httpx.HTTPStatusError):
                if self._is_schema_unsupported_error(e):
                    return self._attempt(
                        system=system, user=user, schema=schema, step=step,
                        max_tokens=max_tokens, use_json_schema=False, top_logprobs=top_logprobs,
                    )
                if e.response.status_code < 500:
                    raise
            time.sleep(self._retry_wait_s)
            return self._attempt(
                system=system, user=user, schema=schema, step=step,
                max_tokens=max_tokens, top_logprobs=top_logprobs,
            )

    def _attempt(self, *, system: str, user: str, schema: type[T], step: str, max_tokens: int,
                 use_json_schema: bool = True, top_logprobs: int = 0) -> tuple[T, list[dict[str, Any]]]:
        response_format: dict = (
            {
                "type": "json_schema",
                "json_schema": {"name": schema.__name__, "strict": True,
                                "schema": inline_refs(schema.model_json_schema())},
            }
            if use_json_schema
            else {"type": "json_object"}
        )
        body: dict[str, Any] = {
            "model": self.model,
            "temperature": 0,
            "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": response_format,
        }
        if top_logprobs > 0:
            body["logprobs"] = True
            body["top_logprobs"] = top_logprobs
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
            choice = data["choices"][0]
            content = _THINK_BLOCK.sub("", choice["message"]["content"] or "")
            token_logprobs = list((choice.get("logprobs") or {}).get("content") or []) if top_logprobs > 0 else []
            try:
                return schema.model_validate_json(content), token_logprobs
            except ValidationError as e:
                recovered = _wrap_bare_reply(schema, content)
                if recovered is not None:
                    return recovered, token_logprobs  # type: ignore[return-value]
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

    def complete_planner_turn(
        self,
        *,
        messages: list[dict[str, Any]],
        schema: type[T],
        step: str = "agent_plan",
        private: bool = True,
        max_tokens: int = 2000,
        temperature: float = 1.0,
        thinking: bool = True,
        preserve_thinking: bool = True,
        model_override: str | None = None,
        base_url_override: str | None = None,
        stop_when: Callable[[str], bool] | None = None,
        thinking_stop: int = 0,
        use_expert: bool = True,
    ) -> tuple[T, dict[str, Any]]:
        """One multi-turn planner call for the general agent loop.

        - Enforces loopback-only privacy guard when private=True.
        - Does NOT mutate self.reasoning_effort: thinking is enabled per call only, with
          `chat_template_kwargs={"enable_thinking": True, "preserve_thinking": ...}` when thinking=True.
        - Retries once without `chat_template_kwargs` if the server rejects unknown fields, and falls back
          from json_schema to json_object if the server rejects strict schema parameters.
        - Parses both strict JSON and Nanbeige XML `<tool_call>...</tool_call>`.
        - Returns `(validated_model, assistant_message_dict)` so `reasoning_content` is kept across turns.
        - `thinking_stop`: llama-server ends the thinking after this many tokens and the answer follows (0 = no such stop).
        - `stop_when(text so far)`: the reply is read as it is written, and raises `ReplyCutShort` the moment this is
          true, so that a reply that will not be used is not written to its end.
        """
        base_url = (base_url_override or "").strip().rstrip("/") or self.base_url
        if not is_local(base_url):  # a planner turn always carries the owner's request: loopback only
            raise PrivacyError(f"refusing to send private data to non-local model at {base_url}")
        if base_url == self.base_url and self.offline():
            raise ModelOfflineError("the local model server is not running")
        model = (model_override or self.model).strip() or self.model
        use_kwargs = True
        use_json_schema = True
        try:
            return self._planner_attempt(
                messages=messages, schema=schema, step=step, max_tokens=max_tokens,
                temperature=temperature, thinking=thinking, preserve_thinking=preserve_thinking,
                model=model, use_template_kwargs=use_kwargs, use_json_schema=use_json_schema, base_url=base_url,
                stop_when=stop_when, thinking_stop=thinking_stop, use_expert=use_expert,
            )
        except (httpx.ConnectError, httpx.ConnectTimeout):
            time.sleep(min(self._retry_wait_s, 0.3))
            try:
                return self._planner_attempt(
                    messages=messages, schema=schema, step=step, max_tokens=max_tokens,
                    temperature=temperature, thinking=thinking, preserve_thinking=preserve_thinking,
                    model=model, use_template_kwargs=use_kwargs, use_json_schema=use_json_schema, base_url=base_url,
                    stop_when=stop_when, thinking_stop=thinking_stop, use_expert=use_expert,
                )
            except (httpx.ConnectError, httpx.ConnectTimeout):
                self._offline_until = time.monotonic() + OFFLINE_TTL_S
                self._discovered_lora_ids = None
                raise ModelOfflineError("the local model server is not running") from None
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (400, 422):
                body_low = (e.response.text or "").lower()
                if use_kwargs and any(h in body_low for h in _TEMPLATE_KWARGS_HINTS):
                    use_kwargs = False
                    return self._planner_attempt(
                        messages=messages, schema=schema, step=step, max_tokens=max_tokens,
                        temperature=temperature, thinking=thinking, preserve_thinking=preserve_thinking,
                        model=model, use_template_kwargs=False, use_json_schema=use_json_schema, base_url=base_url,
                        stop_when=stop_when, thinking_stop=thinking_stop, use_expert=use_expert,
                    )
                if self._is_schema_unsupported_error(e):
                    return self._planner_attempt(
                        messages=messages, schema=schema, step=step, max_tokens=max_tokens,
                        temperature=temperature, thinking=thinking, preserve_thinking=preserve_thinking,
                        model=model, use_template_kwargs=use_kwargs, use_json_schema=False, base_url=base_url,
                        stop_when=stop_when, thinking_stop=thinking_stop, use_expert=use_expert,
                    )
            if e.response.status_code >= 500 and "structured_output_failed" in (e.response.text or "").lower():
                try:
                    return self._planner_attempt(
                        messages=messages, schema=schema, step=step, max_tokens=max_tokens,
                        temperature=temperature, thinking=thinking, preserve_thinking=preserve_thinking,
                        model=model, use_template_kwargs=use_kwargs, use_json_schema=False,
                        base_url=base_url, omit_response_format=True, stop_when=stop_when,
                        thinking_stop=thinking_stop, use_expert=use_expert,
                    )
                except httpx.HTTPStatusError as retry_exc:
                    if retry_exc.response.status_code >= 500 and "structured_output_failed" in (retry_exc.response.text or "").lower():
                        raise LLMOutputError(f"{step}: local server reported structured_output_failed") from None
                    raise
            if e.response.status_code >= 500:
                last_exc: httpx.HTTPStatusError = e
                for wait_s in (min(self._retry_wait_s, 1.5), min(self._retry_wait_s * 2, 3.0)):
                    time.sleep(wait_s)
                    try:
                        return self._planner_attempt(
                            messages=messages, schema=schema, step=step, max_tokens=max_tokens,
                            temperature=temperature, thinking=thinking, preserve_thinking=preserve_thinking,
                            model=model, use_template_kwargs=use_kwargs, use_json_schema=use_json_schema,
                            base_url=base_url, stop_when=stop_when, thinking_stop=thinking_stop,
                            use_expert=use_expert,
                        )
                    except httpx.HTTPStatusError as retry_exc:
                        if retry_exc.response.status_code < 500:
                            raise
                        last_exc = retry_exc
                raise last_exc
            raise

    def short_reply(self, *, messages: list[dict[str, Any]], step: str, max_tokens: int = 24, begin: str = "Choice: **",
                    model_override: str | None = None, base_url_override: str | None = None) -> tuple[str, float]:
        """A few words without thinking, and how likely the model found them (all tokens together, 0 to 1). It costs
        little more than reading what is new in `messages`. The reply is begun for it (`begin`) and ends at the next
        "**": small models otherwise start explaining. 0.0 when the server reports no probabilities or the reply
        did not end. The messages carry the owner's request: loopback only."""
        base_url = (base_url_override or "").strip().rstrip("/") or self.base_url
        if not is_local(base_url):
            raise PrivacyError(f"refusing to send private data to non-local model at {base_url}")
        if base_url == self.base_url and self.offline():
            raise ModelOfflineError("the local model server is not running")
        model = (model_override or self.model).strip() or self.model
        body: dict[str, Any] = {"model": model, "temperature": 0.0, "max_tokens": max_tokens,
                                "messages": [*messages, {"role": "assistant", "content": begin}],
                                "stop": ["**", "\n"], "logprobs": True, "top_logprobs": 1,
                                "chat_template_kwargs": {"enable_thinking": False, "preserve_thinking": True}}
        if lora := self.lora_for_step(step):
            body["lora"] = lora
        started = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        usage: dict[str, Any] = {}
        error: str | None = None
        try:
            with _GPU_LOCK:
                resp = self._http.post(f"{base_url}/chat/completions", json=body)
            resp.raise_for_status()
            data = resp.json()
            usage = data.get("usage") or {}
            choice = data["choices"][0]
            tokens = (choice.get("logprobs") or {}).get("content") or []
            sure = math.exp(sum(float(t["logprob"]) for t in tokens)) if tokens else 0.0
            text = _THINK_BLOCK.sub("", choice["message"].get("content") or "").strip()
            text = text.removeprefix(begin).strip()  # some servers send the beginning back
            return text, sure if choice.get("finish_reason") != "length" else 0.0
        except Exception as e:
            error = f"{type(e).__name__}: {e}"[:300]
            raise
        finally:
            if self._on_log:
                self._on_log(RunLogEntry(
                    started=started, finished=datetime.now(timezone.utc), step=step, model=model,
                    ms=int((time.perf_counter() - t0) * 1000), tokens_in=usage.get("prompt_tokens"),
                    tokens_out=usage.get("completion_tokens"), error=error,
                ))

    def _planner_attempt(
        self,
        *,
        messages: list[dict[str, Any]],
        schema: type[T],
        step: str,
        max_tokens: int,
        temperature: float,
        thinking: bool,
        preserve_thinking: bool,
        model: str,
        use_template_kwargs: bool,
        use_json_schema: bool,
        base_url: str = "",
        omit_response_format: bool = False,
        stop_when: Callable[[str], bool] | None = None,
        thinking_stop: int = 0,
        use_expert: bool = True,
    ) -> tuple[T, dict[str, Any]]:
        response_format: dict[str, Any] = (
            {
                "type": "json_schema",
                "json_schema": {"name": schema.__name__, "strict": True,
                                "schema": inline_refs(schema.model_json_schema())},
            }
            if use_json_schema
            else {"type": "json_object"}
        )
        body: dict[str, Any] = {
            "model": model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "messages": messages,
        }
        if not omit_response_format:
            body["response_format"] = response_format
        if thinking:
            if use_template_kwargs:
                body["chat_template_kwargs"] = {
                    "enable_thinking": True,
                    "preserve_thinking": bool(preserve_thinking),
                }
            if thinking_stop > 0:
                body["reasoning_budget_tokens"] = int(thinking_stop)
        else:
            if use_template_kwargs:
                body["chat_template_kwargs"] = {"enable_thinking": False}
            if self.reasoning_effort:
                body["reasoning_effort"] = self.reasoning_effort
        if lora := self.lora_for_step(step, force_plain=not use_expert):
            body["lora"] = lora
        started = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        tokens_in = tokens_out = None
        error: str | None = None
        try:
            url = f"{base_url or self.base_url}/chat/completions"
            if stop_when is not None:
                data = self._read_as_written(url, body, stop_when, step)
            else:
                with _GPU_LOCK:
                    resp = self._http.post(url, json=body)
                resp.raise_for_status()
                try:
                    data = resp.json()
                except ValueError:
                    raise LLMOutputError(f"{step}: malformed JSON response from local server") from None
            usage = data.get("usage") or {}
            tokens_in, tokens_out = usage.get("prompt_tokens"), usage.get("completion_tokens")
            msg = data["choices"][0]["message"]
            raw_content = msg.get("content") or ""
            assistant_msg: dict[str, Any] = {"role": "assistant", "content": raw_content}
            if msg.get("reasoning_content"):
                assistant_msg["reasoning_content"] = msg["reasoning_content"]
            parsed = parse_tool_call_text(raw_content, schema)
            return parsed, assistant_msg
        except ReplyCutShort:
            raise
        except Exception as e:
            error = f"{type(e).__name__}: {e}"[:300]
            raise
        finally:
            if self._on_log:
                self._on_log(RunLogEntry(
                    started=started, finished=datetime.now(timezone.utc), step=step, model=model,
                    ms=int((time.perf_counter() - t0) * 1000), tokens_in=tokens_in,
                    tokens_out=tokens_out, error=error,
                ))

    def _read_as_written(self, url: str, body: dict[str, Any], stop_when: Callable[[str], bool], step: str) -> dict[str, Any]:
        """The reply as one ordinary answer body, read piece by piece. Raises ReplyCutShort when `stop_when` says so:
        closing the connection makes llama-server stop writing."""
        text: list[str] = []
        thoughts: list[str] = []
        usage: dict[str, Any] = {}
        body = {**body, "stream": True, "stream_options": {"include_usage": True}}
        with _GPU_LOCK, self._http.stream("POST", url, json=body) as resp:
            if resp.status_code >= 400:
                resp.read()  # the caller looks at the error text
            resp.raise_for_status()
            if "event-stream" not in resp.headers.get("content-type", ""):  # a server that does not stream
                resp.read()
                try:
                    return resp.json()
                except ValueError:
                    raise LLMOutputError(f"{step}: malformed JSON response from local server") from None
            for line in _lines(resp):
                part = line.removeprefix("data:").strip()
                if not line.startswith("data:") or part == "[DONE]":
                    continue
                try:
                    piece = json.loads(part)
                except ValueError:
                    raise LLMOutputError(f"{step}: malformed JSON response from local server") from None
                if piece.get("error"):
                    raise LLMOutputError(f"{step}: the local server stopped with an error")
                usage = piece.get("usage") or usage
                delta = ((piece.get("choices") or [{}])[0]).get("delta") or {}
                thoughts.append(delta.get("reasoning_content") or "")
                if delta.get("content"):
                    text.append(delta["content"])
                    if stop_when("".join(text)):
                        raise ReplyCutShort("".join(text))
        return {"usage": usage, "choices": [{"message": {"content": "".join(text), "reasoning_content": "".join(thoughts)}}]}


def _lines(resp: httpx.Response) -> Iterator[str]:
    """Lines ended by a newline only: `iter_lines` also splits at rarer characters that may be inside a reply."""
    rest = b""
    for chunk in resp.iter_bytes():
        *whole, rest = (rest + chunk).split(b"\n")
        yield from (x.decode("utf-8", "replace") for x in whole)
    if rest:
        yield rest.decode("utf-8", "replace")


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


def complete_image_ocr(base_url: str, image_b64: str, mime: str, question: str, *, timeout_s: float = 45.0) -> str:
    """Send a local image to an optional loopback-only OCR model server (never leaves this PC)."""
    base = (base_url or "").strip().rstrip("/")
    if not is_local(base):
        raise PrivacyError("refusing non-local OCR server URL")
    payload = {
        "model": "ocr",
        "temperature": 0.0,
        "max_tokens": 800,
        "messages": [
            {"role": "system", "content": "Transcribe and answer the question about the image text concisely."},
            {"role": "user", "content": [
                {"type": "text", "text": question[:300]},
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image_b64}"}},
            ]},
        ],
    }
    with _GPU_LOCK, httpx.Client(timeout=httpx.Timeout(timeout_s, connect=LOCAL_CONNECT_TIMEOUT_S)) as h:
        resp = h.post(f"{base}/chat/completions", json=payload)
        resp.raise_for_status()
        return str(resp.json()["choices"][0]["message"].get("content") or "")
