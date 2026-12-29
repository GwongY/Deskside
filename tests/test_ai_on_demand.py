"""The AI is loaded only when there is work (docs/BACKGROUND_SPEC.md). Offline: no real model, process or Discord."""
from __future__ import annotations

import asyncio
import datetime as dt
import os
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from secretary.bot import discord_bot, process
from secretary.bot.discord_bot import SecretaryBot
from secretary.collectors.base import FetchedPage
from secretary.config import Settings
from secretary.llm import on_demand, server
from secretary.pipeline import collect
from secretary.store import repo
from secretary.store.db import connect

HK = ZoneInfo("Asia/Hong_Kong")
NOON = dt.datetime(2026, 12, 23, 12, 0, tzinfo=HK)  # a Wednesday


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, db_path=tmp_path / "s.db", data_label="simulated", discord_owner_id=1)


def _page(**kw):
    base = dict(kind="outlook", source_name="outlook:a@b.hk", external_id="m1", title="Lab", body_text="Due tomorrow",
                url=None, received=NOON - dt.timedelta(days=2))
    return FetchedPage(**{**base, **kw})


class NoModel:
    def complete_json(self, **kw):
        raise AssertionError("the model must not be called")


# ---------------------------------------------------------------- store now, read later

def test_deferred_ingest_stores_without_the_model_and_keeps_the_arrival_time(settings):
    conn = connect(settings.db_path)
    stats = collect.ingest(conn, NoModel(), settings, [_page()], now=NOON, defer_ai=True)
    assert stats["new"] == 1 and stats["waiting"] == 1 and stats["errors"] == 0
    row = repo.pending_raw_items(conn)[0]
    assert dt.datetime.fromisoformat(row["received_at"]) == NOON - dt.timedelta(days=2)


def test_reading_later_uses_the_arrival_time_not_the_fetch_time(settings, monkeypatch):
    conn = connect(settings.db_path)
    collect.ingest(conn, NoModel(), settings, [_page()], now=NOON, defer_ai=True)
    seen = []
    real = collect.PipelineExtractorPort

    def spy(**kw):
        seen.append(kw["received"])
        return real(**kw)

    monkeypatch.setattr(collect, "PipelineExtractorPort", spy)

    class _ExtractOnlyNoModel:
        def complete_json(self, **kw):
            if kw.get("step") == "scam_check":
                return None
            raise AssertionError("the model must not be called")

    collect.read_waiting(settings, _ExtractOnlyNoModel(), now=NOON + dt.timedelta(hours=7))
    assert seen and seen[0] == NOON - dt.timedelta(days=2)


# ---------------------------------------------------------------- start / idle / stop

class Clock:
    t = 1_000_000.0

    def __call__(self):
        return self.t


def _files(settings, tmp_path):
    for name in ("llama-server.exe", "model.gguf", "triage.gguf"):
        (tmp_path / name).write_bytes(b"")
    settings.llama_server_bin, settings.llm_model_file = str(tmp_path / "llama-server.exe"), str(tmp_path / "model.gguf")


def _load(settings, monkeypatch, tmp_path, reason=on_demand.CHAT, clock=None):
    _files(settings, tmp_path)
    calls = []

    def popen(args, **kw):
        calls.append((args, kw))
        return SimpleNamespace(pid=4242)

    monkeypatch.setattr(on_demand, "_process_name", lambda pid: "llama-server.exe" if pid == 4242 else "")
    ok = on_demand.start(settings, reason=reason, popen=popen, probe=lambda u: {"up": False, "error": "offline"},
                         clock=clock or Clock())
    assert ok
    return calls


def test_start_once_only_even_when_asked_twice(settings, monkeypatch, tmp_path):
    calls = _load(settings, monkeypatch, tmp_path)
    assert calls[0][0][0].endswith("llama-server.exe") and "--lora" not in calls[0][0]
    assert on_demand.start(settings, popen=lambda *a, **k: pytest.fail("second copy"),
                           probe=lambda u: {"up": False, "error": "offline"})


def test_the_campus_experts_load_with_it_when_they_are_set_up(settings, monkeypatch, tmp_path):
    settings.llm_lora_files, settings.llm_lora_by_step = str(tmp_path / "triage.gguf"), "triage:0"
    assert "--lora" in _load(settings, monkeypatch, tmp_path)[0][0]


def test_a_model_started_by_hand_is_used_and_never_stopped(settings):
    assert on_demand.start(settings, popen=lambda *a, **k: pytest.fail("started"), probe=lambda u: {"up": True})
    assert on_demand.read_state(settings) == {}
    assert on_demand.stop(settings, stop_server=lambda s: pytest.fail("killed")) is False


def test_stop_ignores_a_reused_process_id(settings, monkeypatch, tmp_path):
    _load(settings, monkeypatch, tmp_path)
    monkeypatch.setattr(on_demand, "_process_name", lambda pid: "game.exe")
    assert on_demand.stop(settings, stop_server=lambda s: pytest.fail("killed")) is False
    assert on_demand.read_state(settings) == {}


def test_idle_model_is_unloaded_and_a_used_one_is_not(settings, monkeypatch, tmp_path):
    clock, stopped = Clock(), []
    _load(settings, monkeypatch, tmp_path, clock=clock)
    used = [0.0]
    monkeypatch.setattr(on_demand, "last_used", lambda s, state: max(used[0], state["ready"]))
    up = lambda u: {"up": True}  # noqa: E731
    kw = dict(clock=clock, stop_fn=lambda s: stopped.append(1))
    assert on_demand.tick(settings, probe=lambda u: {"up": False}, **kw) == "loading"
    clock.t += 240
    assert on_demand.tick(settings, probe=up, **kw) == "ready"
    clock.t += 14 * 60
    assert on_demand.tick(settings, probe=up, **kw) == "in use"  # counted from ready, not from start
    used[0] = clock.t  # another request
    clock.t += 14 * 60
    assert on_demand.tick(settings, probe=up, **kw) == "in use" and not stopped
    clock.t += 2 * 60
    assert on_demand.tick(settings, probe=up, hold=True, **kw) == "held" and not stopped
    assert on_demand.tick(settings, probe=up, **kw) == "stopped" and stopped


def test_a_finished_call_in_any_process_counts_as_use(settings, monkeypatch, tmp_path):
    from secretary.domain import RunLogEntry

    _load(settings, monkeypatch, tmp_path)
    done = NOON.astimezone(dt.timezone.utc)
    conn = connect(settings.db_path)
    repo.log_run(conn, RunLogEntry(started=done, finished=done, step="triage", model="m", ms=1, tokens_in=1,
                                   tokens_out=1, error=None))
    assert on_demand.last_used(settings, on_demand.read_state(settings)) == done.timestamp()


def test_chat_wakes_it_but_not_after_turn_off_or_during_a_game(settings, monkeypatch, tmp_path):
    started = []
    _files(settings, tmp_path)
    monkeypatch.setattr(on_demand, "server_status", lambda u: {"up": False, "error": "offline"})
    monkeypatch.setattr(on_demand, "start", lambda s, reason: started.append(reason) or True)
    on_demand.set_owner_off(settings, True)
    assert not on_demand.wake_for_chat(settings)
    on_demand.set_owner_off(settings, False)
    monkeypatch.setattr(on_demand, "gpu_in_use", lambda quiet: True)
    assert not on_demand.wake_for_chat(settings) and not started
    monkeypatch.setattr(on_demand, "gpu_in_use", lambda quiet: False)
    assert on_demand.wake_for_chat(settings) and started == [on_demand.CHAT]


@pytest.mark.parametrize("got,quiet,used", [((3000, 0), False, True), ((14000, 90), False, False),
                                            ((14000, 90), True, True), ((14000, 5), True, False), (None, True, False)])
def test_gpu_in_use(got, quiet, used):
    assert on_demand.gpu_in_use(quiet=quiet, probe=lambda: got, sleep=lambda s: None) is used


def test_one_busy_moment_does_not_put_off_a_background_read():
    looks = iter([(14000, 100), (14000, 5)])
    assert on_demand.gpu_in_use(quiet=True, probe=lambda: next(looks), sleep=lambda s: None) is False


# ---------------------------------------------------------------- the bot's day

@pytest.fixture
def day(settings, monkeypatch):
    """A bot whose clock, model and collector are fake. `log` lists what happened, in order."""
    d = SimpleNamespace(now=NOON, up=False, busy=False, log=[], new=0)
    conn = connect(settings.db_path)

    def fake_collect(s, llm, *, now, live, defer_ai=False):
        d.log.append("collect" + ("" if defer_ai else "+ai"))
        for _ in range(d.new):
            d.new -= 1
            c = connect(settings.db_path)  # this runs in a worker thread
            collect.ingest(c, NoModel(), s, [_page(external_id=f"n{len(d.log)}")], now=now, defer_ai=True)
            c.close()
        return {}

    def fake_read(s, llm, *, now):
        assert d.up
        d.log.append("read")
        c = connect(settings.db_path)
        c.execute("UPDATE raw_item SET extracted_at = 'x'")
        c.commit()
        c.close()
        return {}

    def start(s, *, reason):
        d.log.append("load")
        d.up = True
        on_demand._write_state(s, {"reason": reason, "started": 0, "ready": 0})
        return True

    def stop(s):
        d.log.append("unload")
        d.up = False
        on_demand._path(s).unlink(missing_ok=True)
        return True

    monkeypatch.setattr(discord_bot, "collect_all", fake_collect)
    monkeypatch.setattr(discord_bot, "read_waiting", fake_read)
    monkeypatch.setattr(discord_bot, "server_status", lambda u: {"up": d.up})
    for name, fn in {"available": lambda s: True, "start": start, "stop": stop, "tick": lambda s, hold: "",
                     "wait_ready": lambda s: True, "running_here": lambda s: d.up,
                     "gpu_in_use": lambda quiet: d.busy}.items():
        monkeypatch.setattr(on_demand, name, fn)
    d.bot = SecretaryBot(settings, NoModel(), now_fn=lambda: d.now)
    d.bot._started -= 10_000  # long after sign-in
    d.bot._dm_owner = lambda *a, **k: asyncio.sleep(0)

    def at(hour, minute=0, day_=23):
        d.now = dt.datetime(2026, 12, day_, hour, minute, tzinfo=HK)
        d.log.clear()
        asyncio.run(d.bot._read_tick())
        return list(d.log)

    d.at = at
    repo.set_setting(conn, "last_ai_read", dt.datetime(2026, 12, 23, 7, 10, tzinfo=HK).isoformat())
    yield d
    conn.close()


def test_hourly_collect_never_loads_the_ai(day):
    day.new = 1
    asyncio.run(day.bot._collect_tick())
    assert day.log == ["collect"]
    assert day.at(13) == []  # a message waits, but it is not a reading time


def test_evening_loads_reads_and_unloads_once(day):
    day.new = 1
    assert day.at(19) == ["collect", "load", "read", "unload"]
    assert day.at(19, 1) == []


def test_off_holds_at_reading_times_too(day, settings):
    day.new = 1
    on_demand.set_owner_off(settings, True)
    assert day.at(20, 1) == []
    day.up = True  # a model somebody started by hand is not used either
    assert day.at(20, 2) == []
    day.up = False
    on_demand.set_owner_off(settings, False)
    assert day.at(20, 3) == ["collect", "load", "read", "unload"]


def test_no_new_mail_means_the_ai_is_not_loaded_at_all(day):
    assert day.at(19) == ["collect"]
    assert day.at(19, 1) == []


def test_a_busy_graphics_card_is_left_alone_and_tried_again(day):
    day.new, day.busy = 1, True
    assert day.at(19) == ["collect"]
    assert day.at(19, 5) == []
    day.busy = False
    assert day.at(19, 16) == ["collect", "load", "read", "unload"]


def test_morning_read_stays_loaded_until_the_digest(day):
    day.new = 1
    assert day.at(7, 10, 24) == ["collect", "load", "read"]
    day.log.clear()
    day.now = dt.datetime(2026, 12, 24, 7, 30, tzinfo=HK)
    asyncio.run(day.bot._digest_tick())
    assert day.log == ["unload"]


def test_a_pc_that_was_off_catches_up_but_not_right_after_sign_in(day):
    day.new = 1
    day.bot._started += 10_000
    assert day.at(9, 0, 24) == []
    day.bot._started -= 10_000
    assert day.at(9, 11, 24) == ["collect", "load", "read", "unload"]


def test_waiting_mail_is_read_when_the_ai_is_loaded_for_chat_and_stays_loaded(day):
    day.new = 1
    asyncio.run(day.bot._collect_tick())
    day.up = True
    assert day.at(13) == ["read"]
    assert day.at(13, 1) == []


def test_paused_never_loads(day, settings):
    conn = connect(settings.db_path)
    day.new = 1
    repo.set_paused(conn, True)
    assert day.at(19) == []


# ---------------------------------------------------------------- start at sign-in

@pytest.mark.skipif(os.name != "nt", reason="Windows Startup folder")
def test_autostart_file_is_written_and_removed(tmp_path):
    env = {"APPDATA": str(tmp_path)}
    assert process.autostart_on(env=env) is False
    code, _msg = process.set_autostart(True, env=env, python="C:/x y/python.exe")
    assert code == 0 and process.autostart_on(env=env) is True
    text = next(tmp_path.rglob("*.cmd")).read_bytes().decode("utf-8")
    assert '"C:/x y/python.exe" -m secretary background\r\n' in text and "\r\r" not in text
    process.set_autostart(False, env=env)
    assert process.autostart_on(env=env) is False


def test_stopping_the_bot_during_a_read_unloads_the_ai(settings, monkeypatch, tmp_path):
    _load(settings, monkeypatch, tmp_path, reason=on_demand.READ)
    stopped, live = [], [True]
    monkeypatch.setattr(on_demand, "stop", lambda s: stopped.append(1))
    process._state_path(settings).write_text('{"pid": 7}', encoding="utf-8")
    code, _msg = process.stop(settings, alive=lambda pid: live[0], kill=lambda pid: live.clear() or live.append(False),
                              lock_held=lambda s: False)
    assert code == 0 and stopped == [1]


# ---------------------------------------------------------------- Settings

@pytest.fixture
def web(settings, monkeypatch):
    from starlette.testclient import TestClient

    from secretary.dashboard.app import create_dashboard_app

    calls = []
    monkeypatch.setattr(process, "set_autostart", lambda on: calls.append(("autostart", on)) or (0, "ok"))
    monkeypatch.setattr(process, "start", lambda s: calls.append("start") or (0, "started"))
    monkeypatch.setattr(process, "stop", lambda s: calls.append("stop") or (0, "stopped"))
    monkeypatch.setattr(process, "status", lambda s: {"running": "start" in calls})
    s = settings.model_copy(update={"discord_bot_token": "x"})
    connect(s.db_path).close()
    return SimpleNamespace(client=TestClient(create_dashboard_app(s.db_path, settings=s), base_url="http://127.0.0.1:8765"),
                           calls=calls)


def test_background_switch_starts_now_and_at_sign_in_and_off_stops_it(web):
    assert web.client.post("/api/background", json={"on": True}).status_code == 200
    assert web.calls == [("autostart", True), "start"]
    assert web.client.post("/api/background", json={"on": False}).status_code == 200
    assert web.calls[2:] == [("autostart", False), "stop"]
    assert web.client.post("/api/background", json={"on": "yes"}).status_code == 400


def test_turn_on_and_off_in_settings_use_the_same_model_as_the_shortcut(web, settings, monkeypatch, tmp_path):
    monkeypatch.setattr(on_demand, "available", lambda s: True)
    monkeypatch.setattr(server, "missing", lambda s, experts: [])
    monkeypatch.setattr(on_demand, "start", lambda s, experts: web.calls.append("load") or True)
    monkeypatch.setattr(on_demand, "stop", lambda s: web.calls.append("unload") or True)
    assert web.client.post("/api/model-server/start", json={"experts": False}).status_code == 200
    assert not on_demand._off_path(settings).exists()
    assert web.client.post("/api/model-server/stop", json={}).status_code == 200
    assert web.calls == ["load", "unload"] and on_demand._off_path(settings).exists()
