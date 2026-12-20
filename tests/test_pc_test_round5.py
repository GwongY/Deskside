"""Bosco's fifth PC test (Dec 21, after PR #22): a site typed without https:// fell back to general help, the model
server crashed with a CUDA error and nothing said so, and the export tests ran out of memory while the app, Agent
Chrome and the bot were running."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from secretary.config import Settings
from secretary.store.db import connect

HDR = {"X-Secretary-Request": "1"}


# ---------------------------------------------------------------- 1. a site typed without https://

@pytest.mark.parametrize("text,url", [
    ("open learn.polyu.edu.hk and list my courses", "https://learn.polyu.edu.hk"),
    ("go to canvas.polyu.edu.hk and show my courses", "https://canvas.polyu.edu.hk"),
    ("go to www.polyu.edu.hk/en and find the calendar", "https://www.polyu.edu.hk/en"),
    ("我想開 learn.polyu.edu.hk 睇我啲科", "https://learn.polyu.edu.hk"),
])
def test_a_site_without_https_is_a_browse(text, url):
    from secretary.chat.intents import detect_portal_goal

    assert detect_portal_goal(text).url == url


@pytest.mark.parametrize("text", ["is example.com safe?", "email me at bob@polyu.edu.hk and check",
                                  "read notes.md and summarise", "version 2.0 is out, check it",
                                  "open my email from john.doe and check it"])
def test_not_every_dotted_word_is_a_site(text):
    from secretary.chat.intents import detect_portal_goal

    assert detect_portal_goal(text) is None


def test_bare_site_works_with_the_model_down(tmp_path):
    from secretary.chat.intents import RunPortalGoalIntent
    from secretary.chat.service import UnifiedChatService

    db = tmp_path / "s.db"
    connect(db).close()
    svc = UnifiedChatService(db, Settings(_env_file=None, db_path=str(db)), llm=None, allow_network=False)
    parsed = asyncio.run(svc.parse_intent("open learn.polyu.edu.hk and list my courses")).parsed
    assert isinstance(parsed, RunPortalGoalIntent) and parsed.url == "https://learn.polyu.edu.hk"


# ---------------------------------------------------------------- 2. a crashed model server

def _settings(tmp_path, **kw):
    exe = tmp_path / "llama-server"
    exe.write_text("")
    model = tmp_path / "m.gguf"
    model.write_text("")
    return Settings(_env_file=None, db_path=str(tmp_path / "s.db"), llama_server_bin=str(exe),
                    llm_model_file=str(model), **kw)


def _started(tmp_path, s, log_text, *, pid=4242, offset=0):
    from secretary.llm import server

    (tmp_path / server.LOG_NAME).write_bytes(log_text.encode("utf-8"))  # bytes: the same length on Windows
    (tmp_path / server.STATE_NAME).write_text(json.dumps({"pid": pid, "experts": False, "log_offset": offset}))


def test_cuda_crash_shows_stopped_with_the_reason(tmp_path):
    from secretary.llm import server

    s = _settings(tmp_path)
    _started(tmp_path, s, "loading model\nCUDA error: shared object initialization failed\n")
    st = server.status(s, probe=lambda url: {"up": False}, alive=lambda p: False)
    assert st["crashed"] and "graphics card" in st["crash_reason"] and "shared object" in st["crash_reason"]
    assert st["message"].startswith("The model stopped") and "Press Restart" in st["message"]


def test_old_crash_lines_before_this_start_are_ignored(tmp_path):
    from secretary.llm import server

    s = _settings(tmp_path)
    old = "CUDA error: out of memory\n"
    _started(tmp_path, s, old + "server is listening\n", offset=len(old))
    st = server.status(s, probe=lambda url: {"up": True, "models": ["m"]}, alive=lambda p: True)
    assert not st["crashed"] and st["up"]


def test_a_stopped_server_is_offline_not_crashed(tmp_path):
    from secretary.llm import server

    s = _settings(tmp_path)
    st = server.status(s, probe=lambda url: {"up": False}, alive=lambda p: False)
    assert not st["crashed"] and "offline" in st["message"]


def test_restart_starts_it_again_the_same_way(tmp_path):
    from secretary.llm import server

    s = _settings(tmp_path)
    _started(tmp_path, s, "CUDA error: x\n")
    started = []
    code, msg = server.restart(s, alive=lambda p: False, probe=lambda url: {"up": False},
                               popen=lambda a, **k: started.append(a) or SimpleNamespace(pid=99))
    assert code == 0 and started
    state = json.loads((tmp_path / server.STATE_NAME).read_text())
    assert state["pid"] == 99 and state["log_offset"] == len(b"CUDA error: x\n")  # the old crash no longer counts
    assert server.crash_reason(s) is None


def test_chat_says_the_model_stopped_instead_of_general_help(tmp_path):
    import httpx

    from secretary.chat.intents import GeneralHelpIntent
    from secretary.chat.service import UnifiedChatService
    from secretary.llm.client import ModelOfflineError
    from secretary.llm import server

    s = _settings(tmp_path)
    connect(s.db_path).close()
    _started(tmp_path, s, "CUDA error: shared object initialization failed\n")

    class DownLLM:
        def complete_json(self, **kw):
            raise ModelOfflineError("the local model server is not running")

    svc = UnifiedChatService(s.db_path, s, llm=DownLLM(), allow_network=False)
    p = asyncio.run(svc.parse_intent("hmm what about the thing")).parsed
    assert isinstance(p, GeneralHelpIntent) and p.clarification_prompt.startswith("The local model stopped")
    assert "Settings → Model" in p.clarification_prompt and len(p.clarification_prompt) <= 280

    class BadReply:
        def complete_json(self, **kw):
            raise ValueError("bad JSON")  # a bad reply is not a crash: the usual help text stays

    svc = UnifiedChatService(s.db_path, s, llm=BadReply(), allow_network=False)
    assert "stopped" not in asyncio.run(svc.parse_intent("hmm what about the thing")).parsed.clarification_prompt
    assert httpx  # the 5xx path is covered by model_unreachable below


def test_model_unreachable_only_for_a_gone_or_broken_server():
    import httpx

    from secretary.llm.client import model_unreachable

    req = httpx.Request("POST", "http://127.0.0.1:8080/v1/chat/completions")
    assert model_unreachable(httpx.ConnectError("no", request=req))
    assert model_unreachable(httpx.HTTPStatusError("x", request=req, response=httpx.Response(500, request=req)))
    assert not model_unreachable(httpx.HTTPStatusError("x", request=req, response=httpx.Response(400, request=req)))
    assert not model_unreachable(ValueError("bad JSON"))


@pytest.mark.raw_client
def test_restart_endpoint_and_buttons(tmp_path, monkeypatch):
    from pathlib import Path

    from fastapi.testclient import TestClient

    from secretary.dashboard.app import create_dashboard_app
    from secretary.llm import server

    s = _settings(tmp_path, finance_db_path=tmp_path / "f.db", data_label="simulated")
    connect(s.db_path).close()
    monkeypatch.setattr(server, "restart", lambda settings: (0, "Starting the model server with the base model only."))
    client = TestClient(create_dashboard_app(s.db_path, settings=s, llm=SimpleNamespace()))
    assert client.post("/api/model-server/restart", json={}).status_code == 403
    r = client.post("/api/model-server/restart", json={}, headers=HDR)
    assert r.json().get("ok") is True, r.text
    html = (Path(__file__).resolve().parent.parent / "secretary/dashboard/static/index.html").read_text(encoding="utf-8")
    assert "btn('Restart', 'primary')" in html and "btn('Restart the model', 'primary')" in html


# ---------------------------------------------------------------- 3. tests light on memory; plain low-memory line

def test_tests_use_a_light_kdf_but_the_app_keeps_its_cost():
    from secretary import mydata

    assert mydata.SCRYPT_N == 2 ** 10  # this test run (conftest)
    src = (__import__("pathlib").Path(mydata.__file__)).read_text(encoding="utf-8")
    assert "SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 15, 8, 1" in src


@pytest.mark.real_kdf
def test_real_cost_round_trip():
    from datetime import datetime, timezone

    from secretary import mydata

    assert mydata.SCRYPT_N == 2 ** 15
    blob = mydata.encrypt_export(b"{}", "correct horse", categories=["profile"], now=datetime.now(timezone.utc))
    assert mydata.decrypt_export(blob, "correct horse") == b"{}"


def test_low_memory_gives_a_plain_sentence(monkeypatch):
    from datetime import datetime, timezone

    from secretary import mydata

    blob = mydata.encrypt_export(b"{}", "correct horse", categories=["profile"], now=datetime.now(timezone.utc))

    def no_memory(*a, **k):
        raise ValueError("[digital envelope routines] malloc failure")

    monkeypatch.setattr(mydata.hashlib, "scrypt", no_memory)
    with pytest.raises(mydata.ExportError, match="enough free memory"):
        mydata.encrypt_export(b"{}", "correct horse", categories=["profile"], now=datetime.now(timezone.utc))
    with pytest.raises(mydata.RestoreError, match="enough free memory"):
        mydata.decrypt_export(blob, "correct horse")
