"""Hold-to-talk (secretary/voice/): the loop with a pretend key, microphone, model, box and voice. Nothing real is used."""
from __future__ import annotations

import base64
import json
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.llm import ear as ear_mod
from secretary.voice import words
from secretary.voice.service import NoMicrophone, Parts, VoiceService

VK = words.BUTTONS["right ctrl"]


class Rig:
    """The key is down in the given (from, to) seconds; time moves only when the loop sleeps."""

    def __init__(self, downs, *, others=(), heard="開 Gemini", peak=9000, mic_ok=True, deliver_ok=True, **state):
        self.t, self.downs, self.others = 0.0, downs, others
        self.boxes, self.said, self.sent, self.hidden, self.mic_open, self.recorded = [], [], [], 0, False, 0
        self.heard, self.peak, self.mic_ok, self.deliver_ok = heard, peak, mic_ok, deliver_ok
        self.settings = SimpleNamespace(voice_enabled=True, voice_button="right ctrl", voice_replies=True, ai_idle_minutes=15)
        self.state = {"locked": False, "ready": True, "connected": True, **state}
        self.service = VoiceService(
            self.settings, parts=lambda: Parts(self, self, self, self, self), deliver=self.deliver,
            connected=lambda: self.state["connected"], locked=lambda: self.state["locked"], ready=lambda: self.state["ready"],
            names=lambda: ("Gemini",), clock=lambda: self.t, sleep=self.sleep)

    def sleep(self, s):
        self.t += s

    def run(self, until=12.0):
        while self.t < until:
            self.service.tick()
            self.sleep(0.03)
        return self

    # key
    def down(self, vk):
        return vk == VK and any(a <= self.t < b for a, b in self.downs)

    def other_down(self, vk):
        return any(a <= self.t < b for a, b in self.others)

    # microphone
    def start(self):
        if not self.mic_ok:
            raise NoMicrophone
        self.mic_open, self.t0 = True, self.t

    def stop(self):
        self.mic_open, self.recorded = False, self.recorded + 1
        return b"RIFF", self.t - self.t0, self.peak

    # model
    def warm(self):
        pass

    def rest(self, idle_s):
        assert not self.mic_open

    def hear(self, wav, names):
        assert names == ("Gemini",) and not self.mic_open
        if isinstance(self.heard, Exception):
            raise self.heard
        return self.heard

    # box and voice
    def show(self, title, body="", seconds=0):
        self.boxes.append((title, body))

    def hide(self):
        self.hidden += 1

    def close(self):
        pass

    def say(self, text, zh):
        self.said.append((text, zh))

    def hush(self):
        pass

    def deliver(self, kind, text):
        self.sent.append((kind, text, round(self.t, 1)))
        return self.deliver_ok

    @property
    def titles(self):
        return [t for t, _ in self.boxes]


def test_hold_speak_let_go_sends_the_words_after_they_were_shown():
    r = Rig([(1, 3)]).run()
    assert [s[:2] for s in r.sent] == [("ask", "開 Gemini")]
    shown = r.boxes.index(("開 Gemini", "撳 Right Ctrl 取消"))
    assert "Listening" in r.titles[0] and shown < r.boxes.index(("開 Gemini", words.box("working", True)))
    assert r.sent[0][2] >= 4.2  # let go at 3.0, then time to read
    assert not r.mic_open and r.recorded == 1


def test_a_short_press_or_a_shortcut_never_opens_the_microphone():
    assert Rig([(1, 1.1)]).run().boxes == []
    r = Rig([(1, 3)], others=[(1.1, 1.4)]).run()  # Ctrl+C
    assert r.boxes == [] and r.recorded == 0 and r.sent == []


def test_typing_while_holding_drops_the_recording():
    r = Rig([(1, 3)], others=[(2, 2.2)]).run()
    assert r.sent == [] and r.hidden == 1 and not r.mic_open


def test_a_tap_cancels_and_holding_on_starts_again():
    r = Rig([(1, 3), (3.5, 3.6)]).run()
    assert r.sent == [] and "取消咗" in r.titles
    r = Rig([(1, 3), (3.5, 5.5)]).run()
    assert len(r.sent) == 1 and r.recorded == 2


def test_stop_needs_no_waiting():
    for said in ("停", "停呀。", "Stop.", "cancel that"):
        r = Rig([(1, 2)], heard=said).run()
        assert [s[0] for s in r.sent] == ["stop"] and r.sent[0][2] <= 2.2, said
    assert not words.is_stop("stop reminding me about the quiz")


@pytest.mark.parametrize(("kw", "title"), [
    ({"locked": True}, "The app is locked"), ({"ready": False}, "not set up"), ({"connected": False}, "not ready yet"),
    ({"mic_ok": False}, "cannot use the microphone"), ({"peak": 10}, "heard nothing"), ({"heard": "。"}, "heard nothing"),
    ({"heard": ear_mod.EarError("x")}, "could not listen")])
def test_problems_are_said_in_plain_words_and_nothing_is_sent(kw, title):
    r = Rig([(1, 3)], **kw).run()
    assert title in r.titles[-1] and r.sent == [] and not r.mic_open
    if title in ("The app is locked", "not set up", "not ready yet"):
        assert r.recorded == 0


def test_the_answer_is_shown_and_only_a_fixed_sentence_is_spoken():
    r = Rig([(1, 3)])
    r.run(6)
    r.service.report("finished", "**Lab report** is due on Friday")
    r.service.report("approval", "Send this email?")
    r.service.report("rm -rf", "unknown outcomes are ignored")
    r.run(8)
    assert ("做完喇", "Lab report is due on Friday") in r.boxes
    assert r.said == [("做完喇。", True), ("要你撳個掣。", True)]
    r.settings.voice_replies = False
    r.service.report("finished", "x")
    r.run(10)
    assert len(r.said) == 2


def test_a_report_waits_while_the_owner_speaks():
    r = Rig([(1, 3)])
    r.service.report("finished", "earlier job")
    r.t = 1.0
    r.service.tick()  # the whole hold happens inside this round
    assert ("做完喇", "earlier job") not in r.boxes and ("Finished", "earlier job") not in r.boxes
    r.service.tick()
    assert r.boxes[-1][1] == "earlier job"


# ---- the listening model

def _files(tmp_path):
    base = tmp_path / "ai"
    base.mkdir()
    exe = base / "llama-server"
    for p in (exe, base / ear_mod.MODEL_FILE, base / ear_mod.SOUND_FILE):
        p.write_bytes(b"x")
    return Settings(_env_file=None, db_path=tmp_path / "s.db", llama_server_bin=str(exe))


class _Proc:
    def __init__(self):
        self.ended = False

    def poll(self):
        return 0 if self.ended else None

    def terminate(self):
        self.ended = True

    def wait(self, _t=None):
        return 0


def test_the_model_runs_on_the_processor_loads_once_and_unloads_when_idle(tmp_path, monkeypatch):
    monkeypatch.setattr(ear_mod, "_ends_with_us", lambda proc: None)
    started, asked, now = [], [], [0.0]

    def popen(cmd, **kw):
        started.append((cmd, kw))
        return _Proc()

    def answer(req):
        assert req.url.host == "127.0.0.1"
        if req.url.path == "/health":
            return httpx.Response(200)
        asked.append(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "language Cantonese<asr_text>聽日有咩要交"}}]})

    ear = ear_mod.Ear(_files(tmp_path), popen=popen, clock=lambda: now[0],
                      client=lambda: httpx.Client(transport=httpx.MockTransport(answer)))
    assert ear.hear(b"abc", ("Gemini", "Ben")) == "聽日有咩要交"
    ear.hear(b"abc")
    cmd, kw = started[0]
    assert len(started) == 1 and cmd[cmd.index("--device") + 1] == "none" and "--no-mmproj-offload" in cmd
    assert cmd[cmd.index("--host") + 1] == "127.0.0.1" and kw["env"]["CUDA_VISIBLE_DEVICES"] == "-1"
    assert asked[0]["messages"][0] == {"role": "system", "content": "Gemini, Ben"}
    assert base64.b64decode(asked[0]["messages"][1]["content"][0]["input_audio"]["data"]) == b"abc"
    assert len(asked[1]["messages"]) == 1
    ear.rest(60)
    assert ear.loaded
    now[0] = 100
    ear.rest(60)
    assert not ear.loaded
    assert sorted(p.name for p in tmp_path.rglob("*") if p.is_file()) == sorted(
        ["llama-server", ear_mod.MODEL_FILE, ear_mod.SOUND_FILE])  # no sound and no text on the disk


def test_only_what_was_said_is_kept():
    assert ear_mod.clean("language Cantonese<asr_text>開 Gemini") == "開 Gemini"
    assert ear_mod.clean("Open  Gemini.") == "Open Gemini."
    assert ear_mod.clean("language is hard") != ""  # an ordinary sentence is not swallowed


# ---- the page and the settings

@pytest.fixture
def client(tmp_path):
    settings = Settings(_env_file=None, db_path=tmp_path / "s.db", finance_db_path=tmp_path / "f.db", data_label="simulated")
    app = create_dashboard_app(tmp_path / "s.db", settings=settings)
    app.state.settings_for_test = settings
    return TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 5000))


def test_off_until_turned_on_and_changes_work_at_once(client):
    assert client.get("/api/voice").json()["enabled"] is False
    r = client.post("/api/voice", json={"enabled": True, "button": "f9", "replies": False}).json()
    assert (r["enabled"], r["button"], r["replies"]) == (True, "f9", False)
    assert client.app.state.voice.enabled and client.app.state.voice.button == "f9"
    assert client.post("/api/voice", json={"enabled": True}).json()["ok"]  # the same again is not an error
    assert client.post("/api/voice", json={"button": "a"}).status_code == 422


def test_the_words_go_only_to_the_apps_own_page(client):
    for headers in ({}, {"origin": "http://evil.example"}, {"origin": "http://127.0.0.1:3000"}):
        with pytest.raises(Exception):
            with client.websocket_connect("/ws/voice", headers=headers) as ws:
                ws.receive_text()
    line, service = client.app.state.voice_line, client.app.state.voice
    assert not line.send("ask", "hello")
    with client:
        with client.websocket_connect("/ws/voice", headers={"origin": "http://127.0.0.1:8765", "host": "127.0.0.1:8765"}) as ws:
            for _ in range(100):
                if line.open:
                    break
                time.sleep(0.01)
            assert line.send("ask", "開 Gemini")
            assert json.loads(ws.receive_text()) == {"type": "ask", "text": "開 Gemini"}
            ws.send_text("not json")
            ws.send_text(json.dumps({"outcome": "finished", "reply": "ok", "heard": "開"}))
            assert service._reports.get(timeout=3) == ("finished", "ok", True)


def test_changeable_by_chat_without_a_card(conn):
    from secretary import settings_edit
    from secretary.chat import settings_chat

    s = Settings(_env_file=None)
    for key, value in (("voice_enabled", "on"), ("voice_button", "f8"), ("voice_replies", "off")):
        assert key in settings_chat.WORDS and settings_edit._BY_KEY[key] in settings_chat.changeable()
        assert settings_chat.is_everyday(settings_edit.plan_change(conn, s, key, value))
        assert not settings_edit.is_secret_name(key)
