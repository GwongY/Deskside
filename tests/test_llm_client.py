import json
import threading
import time

import httpx
import pytest
from pydantic import BaseModel

from secretary.llm.client import LLMClient, LLMOutputError, PrivacyError, inline_refs, is_local


class Echo(BaseModel):
    answer: str
    n: int | None


def chat_response(content: str, usage: dict | None = None) -> httpx.Response:
    return httpx.Response(200, json={
        "choices": [{"message": {"content": content}}],
        "usage": usage or {"prompt_tokens": 10, "completion_tokens": 5},
    })


def make_client(handler, base_url="http://127.0.0.1:1234/v1", logs=None) -> LLMClient:
    return LLMClient(base_url, "m", on_log=logs.append if logs is not None else None,
                     transport=httpx.MockTransport(handler))


def call(client: LLMClient, **kw):
    return client.complete_json(system="s", user="u", schema=Echo, step="t", **kw)


def test_reasoning_effort_is_sent_only_when_set():
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return chat_response('{"answer": "a", "n": null}')

    call(make_client(handler))
    call(LLMClient("http://127.0.0.1:1234/v1", "m", transport=httpx.MockTransport(handler),
                   reasoning_effort="none"))
    assert "reasoning_effort" not in bodies[0]
    assert bodies[1]["reasoning_effort"] == "none"


def test_returns_validated_model():
    assert call(make_client(lambda r: chat_response('{"answer": "hi", "n": 3}'))) == Echo(answer="hi", n=3)


def test_sends_json_schema_and_temperature_zero():
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return chat_response('{"answer": "a", "n": null}')

    call(make_client(handler))
    assert seen["model"] == "m" and seen["temperature"] == 0
    rf = seen["response_format"]
    assert rf["type"] == "json_schema"
    assert rf["json_schema"]["schema"]["required"] == ["answer", "n"]


def test_strips_think_block():
    out = call(make_client(lambda r: chat_response('<think>hmm</think>\n{"answer": "x", "n": 1}')))
    assert out.answer == "x"


def test_bad_output_raises_and_is_logged_without_content():
    logs = []
    with pytest.raises(LLMOutputError):
        call(make_client(lambda r: chat_response('{"answer": 5, "secret": "email body"}'), logs=logs))
    assert logs[0].step == "t"
    assert logs[0].error.startswith("LLMOutputError")
    assert "email body" not in logs[0].error


def test_private_data_never_leaves_this_pc():
    called = []

    def handler(request):
        called.append(1)
        return chat_response('{"answer": "a", "n": 1}')

    with pytest.raises(PrivacyError):
        call(make_client(handler, base_url="https://cloud.example.com/v1"))  # private=True by default
    assert called == []


def test_public_data_may_use_a_cloud_model():
    client = make_client(lambda r: chat_response('{"answer": "a", "n": 1}'), base_url="https://cloud.example.com/v1")
    assert call(client, private=False).answer == "a"


def test_logs_tokens_model_and_time():
    logs = []
    call(make_client(lambda r: chat_response('{"answer": "a", "n": 1}', {"prompt_tokens": 12, "completion_tokens": 7}), logs=logs))
    e = logs[0]
    assert (e.tokens_in, e.tokens_out, e.model, e.error) == (12, 7, "m", None)
    assert e.ms >= 0


def test_calls_run_one_at_a_time():
    active, peak, lock = 0, 0, threading.Lock()

    def handler(request):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return chat_response('{"answer": "a", "n": 1}')

    client = make_client(handler)
    threads = [threading.Thread(target=call, args=(client,)) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert peak == 1


def test_is_local():
    assert is_local("http://127.0.0.1:1234/v1")
    assert is_local("http://localhost:1234/v1")
    assert not is_local("https://api.example.com/v1")


def test_inline_refs_removes_defs():
    class Inner(BaseModel):
        x: int

    class Outer(BaseModel):
        items: list[Inner]

    s = inline_refs(Outer.model_json_schema())
    assert "$defs" not in s and "$ref" not in json.dumps(s)
    assert s["properties"]["items"]["items"]["properties"]["x"]["type"] == "integer"


def _flaky(failures: list):
    """Handler that fails with each queued response/exception first, then succeeds."""
    def handler(request):
        if failures:
            f = failures.pop(0)
            if isinstance(f, Exception):
                raise f
            return httpx.Response(f)
        return chat_response('{"answer": "ok", "n": null}')
    return handler


def _client(handler, logs=None) -> LLMClient:
    return LLMClient("http://127.0.0.1:1234/v1", "m", retry_wait_s=0,
                     on_log=logs.append if logs is not None else None,
                     transport=httpx.MockTransport(handler))


def test_retries_once_when_lm_studio_errors_mid_request():
    # e.g. the model is unloaded or reloaded while a request is running
    assert call(_client(_flaky([500]))).answer == "ok"
    assert call(_client(_flaky([httpx.ConnectError("refused")]))).answer == "ok"


def test_gives_up_after_the_retry_and_logs_both_attempts():
    logs = []
    with pytest.raises(httpx.HTTPStatusError):
        call(_client(_flaky([500, 503]), logs))
    assert len(logs) == 2 and all(e.error for e in logs)


def test_does_not_retry_a_bad_request():
    failures = [400]
    with pytest.raises(httpx.HTTPStatusError):
        call(_client(_flaky(failures)))
    assert failures == []  # only one attempt was made


def test_falls_back_to_json_object_when_schema_grammar_is_unsupported():
    seen_formats = []

    def handler(request):
        body = json.loads(request.content)
        seen_formats.append(body["response_format"]["type"])
        if len(seen_formats) == 1:
            return httpx.Response(400, text="unsupported response_format json_schema feature")
        return chat_response('{"answer": "fallback", "n": 2}')

    res = call(_client(handler))
    assert res == Echo(answer="fallback", n=2)
    assert seen_formats == ["json_schema", "json_object"]


def test_model_server_off_fails_fast_and_is_remembered():
    """Bosco's PC: with nothing on 127.0.0.1:8080 a chat took ~9 s (two slow refusals and a 5 s wait)."""
    import time as _time

    from secretary.llm.client import ModelOfflineError

    calls = []

    def handler(request):
        calls.append(1)
        raise httpx.ConnectError("refused")

    c = LLMClient("http://127.0.0.1:1234/v1", "m", retry_wait_s=5, transport=httpx.MockTransport(handler))
    t0 = _time.perf_counter()
    with pytest.raises(ModelOfflineError):
        call(c)
    assert _time.perf_counter() - t0 < 1.5 and len(calls) == 2  # one quick second try, no 5 s wait
    assert c.offline()
    t0 = _time.perf_counter()
    with pytest.raises(httpx.ConnectError):  # still a ConnectError for callers that catch the network kind
        call(c)
    assert _time.perf_counter() - t0 < 0.05 and len(calls) == 2  # remembered: no new connection attempt


def test_local_connect_timeout_is_short():
    c = LLMClient("http://127.0.0.1:1234/v1", "m", timeout_s=300)
    assert c._http.timeout.connect <= 2 and c._http.timeout.read == 300


def test_discovered_lora_adapters_are_zeroed_even_when_lora_by_step_is_empty():
    """llama-server b13435 applies loaded LoRAs at 1.0 whenever 'lora' is omitted."""
    seen_bodies = []

    def handler(request):
        if request.method == "GET" and request.url.path == "/lora-adapters":
            return httpx.Response(200, json=[{"id": 0, "path": "models/triage-lora.gguf"}])
        seen_bodies.append(json.loads(request.content))
        return chat_response('{"answer": "ok", "n": 1}')

    c = LLMClient("http://127.0.0.1:8080/v1", "m", transport=httpx.MockTransport(handler),
                  probe_lora_adapters=True)
    call(c)
    assert seen_bodies[0]["lora"] == [{"id": 0, "scale": 0.0}]


def test_discovered_lora_adapters_merge_with_configured_mapping():
    seen = []

    def handler(request):
        if request.method == "GET" and request.url.path == "/lora-adapters":
            return httpx.Response(200, json=[{"id": 0, "path": "triage.gguf"}, {"id": 1, "path": "extract.gguf"}])
        seen.append(json.loads(request.content))
        return chat_response('{"answer": "ok", "n": 1}')

    c = LLMClient("http://127.0.0.1:8080/v1", "m", transport=httpx.MockTransport(handler),
                  lora_by_step={"triage": 0}, probe_lora_adapters=True)
    c.complete_json(system="s", user="u", schema=Echo, step="triage")
    c.complete_json(system="s", user="u", schema=Echo, step="chat_intent_route")
    assert seen[0]["lora"] == [{"id": 0, "scale": 1.0}, {"id": 1, "scale": 0.0}]
    assert seen[1]["lora"] == [{"id": 0, "scale": 0.0}, {"id": 1, "scale": 0.0}]


def test_missing_lora_adapters_endpoint_omits_lora_field():
    seen = []

    def handler(request):
        if request.method == "GET" and request.url.path == "/lora-adapters":
            return httpx.Response(404)
        seen.append(json.loads(request.content))
        return chat_response('{"answer": "ok", "n": 1}')

    c = LLMClient("http://127.0.0.1:8080/v1", "m", transport=httpx.MockTransport(handler),
                  probe_lora_adapters=True)
    call(c)
    assert "lora" not in seen[0]
