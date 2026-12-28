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
from secretary.voice import buttons, consent, sound, words
from secretary.voice.service import NoMicrophone, Parts, VoiceService

VK = buttons.parse("right ctrl")


class Bubble:
    def __init__(self):
        self.asked, self.back, self.shown = [], [], False

    def ask(self, title, body, *, typing, seconds=0):
        self.asked.append((title, body, typing))
        self.shown = True

    def hide(self):
        self.shown = False

    def got(self):
        return self.back.pop(0) if self.back else None

    def close(self):
        pass


class Rig:
    """The key is down in the given (from, to) seconds; time moves only when the loop sleeps."""

    def __init__(self, downs, *, others=(), heard="開 Gemini", peak=9000, mic_ok=True, deliver_ok=True, **state):
        self.t, self.downs, self.others = 0.0, downs, others
        self.boxes, self.said, self.sent, self.hidden, self.mic_open, self.recorded = [], [], [], 0, False, 0
        self.heard, self.peak, self.mic_ok, self.deliver_ok = heard, peak, mic_ok, deliver_ok
        self.bubble, self.woken = Bubble(), 0
        self.settings = SimpleNamespace(voice_enabled=True, voice_button="right ctrl", voice_replies=True, ai_idle_minutes=15)
        self.state = {"locked": False, "ready": True, "connected": True, **state}
        self.service = VoiceService(
            self.settings, parts=lambda: Parts(self, self, self, self, self, self.bubble), deliver=self.deliver,
            connected=lambda: self.state["connected"], locked=lambda: self.state["locked"], ready=lambda: self.state["ready"],
            names=lambda: ("Gemini",), wake=self.wake, clock=lambda: self.t, sleep=self.sleep)

    def wake(self):
        self.woken += 1

    def sleep(self, s):
        self.t += s

    def run(self, until=12.0):
        while self.t < until:
            self.service.tick()
            self.sleep(0.03)
        return self

    # key
    def down(self, keys):
        return keys == buttons.parse(self.settings.voice_button) and any(a <= self.t < b for a, b in self.downs)

    def other_down(self, vk):
        return any(a <= self.t < b for a, b in self.others)

    claimable, claims, looked = False, (), -1.0

    def claim(self, keys):
        self.claims = (*self.claims, keys)
        return self.claimable

    def tapped(self):
        since, self.looked = self.looked, self.t
        return self.claimable and any(since < a <= self.t for a, _ in self.downs)

    def pressed(self):
        return set(self.press) if any(a <= self.t < b for a, b in self.downs) else set()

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
    assert "Listening" in r.titles[0] and shown == len(r.boxes) - 1 and r.hidden == 1  # nothing stays on the screen
    assert r.said == [] and r.woken == 1
    assert r.sent[0][2] >= 3.9  # let go at 3.0, then time to read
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
    ({"heard": ear_mod.EarError("x")}, "could not listen"), ({"heard": ear_mod.EarUnclear("x")}, "did not catch that")])
def test_problems_are_said_in_plain_words_and_nothing_is_sent(kw, title):
    r = Rig([(1, 3)], **kw).run()
    assert title in r.titles[-1] and r.sent == [] and not r.mic_open
    if title in ("The app is locked", "not set up", "not ready yet"):
        assert r.recorded == 0


def test_a_job_that_is_simply_done_shows_and_says_nothing():
    r = Rig([(1, 3)]).run(6)
    boxes = len(r.boxes)
    r.service.report("finished", "Saved.", silent=True)
    r.service.report("rm -rf", "unknown outcomes are ignored")
    r.run(8)
    assert (r.bubble.asked, r.said, len(r.boxes)) == ([], [], boxes)


def test_what_matters_is_shown_and_spoken():
    r = Rig([])
    long = "Lab report is due on Friday. " * 20
    for args in (("finished", "**Lab report** is due on Friday"), ("finished", long), ("question", "Which file?"), ("failed", "No page")):
        r.service.report(*args)
    r.service.report("finished", "You slept 7 hours.", private=True)
    r.run(1)
    assert [a[0:2] for a in r.bubble.asked][0] == ("", "Lab report is due on Friday") and r.bubble.asked[2][2] is True
    assert [t for t, _ in r.said] == ["Lab report is due on Friday", "The answer is on the screen.", "Which file?",
                                      "That did not work.", "The answer is on the screen."]
    r.settings.voice_replies = False
    r.service.report("finished", "x")
    r.run(2)
    assert len(r.said) == 5


def _asks(heard, downs=((1, 3),), **kw):
    r = Rig(downs, heard=heard, **kw)
    r.service.report("approval", "Send to Ben: see you at 7", step="t1", zh=False)
    r.run(0.5)
    assert r.bubble.asked == [("May I do this?", "Send to Ben: see you at 7\n\nSay yes or no, or type it below.", True)]
    return r


@pytest.mark.parametrize(("heard", "sent"), [
    ("Yes.", [("yes", "t1")]), ("好呀", [("yes", "t1")]), ("Go on", [("yes", "t1")]), ("no", [("no", "t1")]), ("唔好", [("no", "t1")]),
    ("stop", [("stop", "stop")])])
def test_a_spoken_answer_goes_to_the_step_on_the_screen(heard, sent):
    r = _asks(heard).run()
    assert [s[:2] for s in r.sent] == sent and not r.bubble.shown
    r.service._take(r.service._parts, "yes")  # nothing is waiting now: it is an ordinary sentence
    assert r.sent[-1][:2] == ("ask", "yes")


def test_an_unclear_answer_is_asked_once_more_and_is_then_a_no():
    r = _asks("hmm maybe", ((1, 3), (6, 8))).run()
    assert "Was that a yes?" in r.bubble.asked[1][1] and "see you at 7" in r.bubble.asked[1][1]
    assert [s[:2] for s in r.sent] == [("no", "t1")]


def test_something_else_instead_of_an_answer_is_a_no_and_a_new_job():
    r = _asks("open Spotify", ())
    r.service._read_yes = lambda text: "other"
    r.downs = ((1, 3),)
    r.run()
    assert [s[:2] for s in r.sent] == [("no", "t1"), ("ask", "open Spotify")]


def test_silence_and_closing_are_a_no():
    r = _asks("x", ()).run(279)
    assert r.sent == []
    r.run(285)
    assert [s[:2] for s in r.sent] == [("no", "t1")] and "did not do it" in r.bubble.asked[-1][1]
    r = _asks("x", ())
    r.bubble.back.append(("closed", ""))
    assert [s[:2] for s in r.run(2).sent] == [("no", "t1")]


def test_typing_answers_too_but_not_while_the_app_is_locked():
    r = _asks("x", ())
    r.bubble.back.append(("text", "ok"))
    assert [s[:2] for s in r.run(2).sent] == [("yes", "t1")]
    r = _asks("x", (), locked=True)
    r.bubble.back.append(("text", "ok"))
    assert r.run(2).sent == []


def test_words_said_before_the_question_was_shown_are_not_its_answer():
    r = Rig([(1, 3)], heard="yes")
    r.t = 1.0
    r.service.report("approval", "Delete a.txt", step="t2")
    r.service.tick()  # the whole hold happens inside this round
    assert [s[:2] for s in r.sent] == [("ask", "yes")]


def test_what_counts_as_a_yes():
    class Llm:
        def __init__(self, choice, sure=0.99):
            self.choice, self.sure = choice, sure

        def short_reply(self, *, step, messages):
            return self.choice, self.sure

    for said in ("yes", "Yes.", "ok, go on", "go ahead please", "sure, do it", "looks good, send it", "approve", "可以呀", "好,幫我send",
                 "okay send that", "得啦", "冇問題", "that's fine", "好呀你send啦可以喇", "yeah go for it thanks", "係呀做啦唔該"):
        assert consent.read(said) == "yes", said
    given = Llm("permission given")  # whatever the model says, only code gives a yes
    for said in ("yes but not to Ben", "ok wait", "yes if he is free", "唔係咁", "好但改一改", "得唔得", "可以嗎", "ok?", "open Spotify",
                 "ok, open Spotify", "好,開個計數機", "yes and then delete the old one", "send it to Amy", "please", "I'm good", "唔好做住",
                 "not ok", "no go ahead without me", "唔可以", "唔得啦", "y" * 90):
        assert consent.read(said, given) != "yes", said
    assert consent.read("don't") == "no" and consent.read("") == "unclear" and consent.read("nah") == "unclear"
    assert consent.read("nah", Llm("permission refused")) == "no" and consent.read("nah", Llm("permission refused", 0.4)) == "unclear"
    assert consent.read("what time is it", Llm("a different request")) == "other"


# ---- only speech goes on

def test_speech_is_told_from_noise_at_any_volume():
    import random

    rnd = random.Random(1)
    noise = [rnd.gauss(0, 300) for _ in range(16000 * 2)]
    assert not sound.speech_in(noise, 16000) and not sound.speech_in([0] * 16000, 16000)
    for loud in (1.0, 0.05):
        spoken = [(n + (3000 * ((i // 40) % 2 * 2 - 1) if 8000 < i < 20000 else 0)) * loud for i, n in enumerate(noise)]
        assert sound.speech_in(spoken, 16000), loud


def test_a_sentence_that_goes_round_is_not_a_sentence():
    assert ear_mod.goes_round("我想開 Gemini。" * 30) and ear_mod.goes_round("open the file " * 20)
    for fine in ("no no no", "開 Gemini 打 hello", "Tell Ben I will be there at seven and bring the report, then open the calendar"):
        assert not ear_mod.goes_round(fine), fine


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
    assert ear_mod.clean("send 'see you' at 'seven' to Ben, don't wait") == "send see you at seven to Ben, don't wait"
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
    assert client.post("/api/voice", json={"button": "enter"}).status_code == 409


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
            ws.send_text(json.dumps({"outcome": "finished", "reply": "ok", "heard": "開 Spotify", "did": True}))
            ws.send_text(json.dumps({"outcome": "finished", "reply": "7 hours", "heard": "how did I sleep last night?", "did": True}))
            got = [service._reports.get(timeout=3) for _ in range(2)]
            assert [(g.outcome, g.reply, g.zh, g.silent, g.private) for g in got] == [
                ("finished", "ok", True, True, False), ("finished", "7 hours", False, False, True)]


def test_one_switch_for_the_ai_the_voice_and_the_apps(client, monkeypatch):
    from secretary.llm import on_demand

    s = client.app.state.voice.settings
    r = client.post("/api/voice", json={"enabled": True}).json()
    assert r["enabled"] and s.desktop_control_enabled and not on_demand.turned_off(s)
    r = client.post("/api/voice", json={"enabled": False}).json()
    assert not r["enabled"] and not s.desktop_control_enabled and on_demand.turned_off(s)
    assert client.get("/api/model-server").json()["turned_off"] is True


def test_changeable_by_chat(conn):
    from secretary import settings_edit
    from secretary.bot.natural import PC_ONLY_SETTINGS
    from secretary.chat import settings_chat

    s = Settings(_env_file=None)
    for key, value in (("voice_enabled", "on"), ("voice_button", "ctrl d"), ("voice_replies", "off")):
        assert key in settings_chat.WORDS and settings_edit._BY_KEY[key] in settings_chat.changeable()
        # the switch also lets the AI use the owner's apps, so it needs a yes and cannot be changed from a phone
        assert settings_chat.is_everyday(settings_edit.plan_change(conn, s, key, value)) is (key != "voice_enabled")
        assert not settings_edit.is_secret_name(key)
    assert "voice_enabled" in PC_ONLY_SETTINGS


# ---- the owner's own key

def test_key_names():
    assert buttons.word_of(buttons.parse("Ctrl D")) == buttons.word_of(buttons.parse("d+ctrl")) == "ctrl + d"
    assert buttons.name_of("ctrl + d") == "Ctrl + D" and buttons.parse("ctrl-alt-m") == buttons.parse("m + alt + ctrl")
    for word in ("right ctrl", "f13", "mouse 4", "numpad 5", "numpad plus", "-", "key 180", "ctrl + -", "right alt", "caps lock"):
        assert buttons.word_of(buttons.parse(word)) == word and buttons.name_of(word)
    for bad in ("enter", "Delete", "esc", "left win", "alt + f4", "ctrl + enter", "banana", "", "key 1", "key 999", "a+b+c+d"):
        with pytest.raises(buttons.ButtonError):
            buttons.parse(bad)
    assert buttons.tidy({0x11, 0xA3}) == {0xA3}
    assert buttons.tidy({0x11, 0xA2, 0x44}) == {0x11, 0x44}
    assert "typing" in buttons.caution("a") and "typing" in buttons.caution("shift + a") and buttons.caution("right ctrl") == ""
    assert "only talks" in buttons.caution("ctrl + d") and "Another program" in buttons.caution("ctrl + d", taken=True)
    assert [buttons.can_claim(buttons.parse(w)) for w in ("ctrl + d", "f9", "right ctrl", "a", "mouse 4", "caps lock")] == [
        True, True, False, False, False, False]


def _ctrl_d(downs, *, claimable=True, **kw):
    r = Rig(downs, **kw)
    r.settings.voice_button, r.claimable = "ctrl + d", claimable
    return r


def test_a_combination_is_held_like_a_single_key_and_claimed_once():
    r = _ctrl_d([(1, 3)]).run()
    assert [s[:2] for s in r.sent] == [("ask", "開 Gemini")] and r.claims == (buttons.parse("ctrl d"),) and not r.service.taken
    r = _ctrl_d([(1, 3)], claimable=False).run()
    assert len(r.sent) == 1 and r.service.taken


@pytest.mark.parametrize("long", [0.0, 0.01, 0.1])
def test_a_button_that_only_taps_starts_and_ends_a_sentence(long):
    r = _ctrl_d([(1, 1 + long), (4, 4 + long)], others=[(2, 3)]).run()
    assert [s[1] for s in r.sent] == ["開 Gemini"] and r.recorded == 1 and "press Ctrl + D again" in r.titles[0]
    r = _ctrl_d([(1, 1 + long), (4, 4 + long), (4.5, 4.5 + long)]).run()  # the third tap cancels and starts nothing
    assert r.sent == [] and r.recorded == 1 and "取消咗" in r.titles
    assert _ctrl_d([(1, 1.1), (4, 4.1)], claimable=False).run(8).recorded == 0


def _choose(r, press, downs):
    import threading

    r.press, r.downs, r.t, got = press, downs, 0.0, []

    def ask():
        try:
            got.append(r.service.choose())
        except buttons.ButtonError as exc:
            got.append(str(exc))

    t = threading.Thread(target=ask)
    t.start()
    while not r.service._wanted.is_set():
        time.sleep(0.001)
    r.service.tick()
    t.join(3)
    assert r.recorded == 0
    return got[0]


def test_the_owner_presses_the_key_they_want():
    r = Rig([])
    assert _choose(r, {0x11, 0xA2, 0x44}, [(0, 0.5), (1, 2)]) == "ctrl + d"  # what was already down does not count
    assert _choose(r, {0x11, 0xA2, 0x44}, [(1, 1.05)]) == "ctrl + d"  # a tap is enough for a key that can be claimed
    assert _choose(r, {0x05}, [(1, 2)]) == "mouse 4"
    assert "quick tap" in _choose(r, {0x05}, [(1, 1.05)])
    assert "sends messages" in _choose(r, {0x0D}, [(1, 2)])
    assert _choose(r, {0x1B}, [(1, 2)]) == "" and _choose(r, set(), []) == ""
    r.settings.voice_enabled = False
    assert r.service.choose() == ""


def test_the_pressed_key_is_saved(client, monkeypatch):
    client.post("/api/voice", json={"enabled": True})
    service = client.app.state.voice
    monkeypatch.setattr(service, "choose", lambda: "ctrl + d")
    r = client.post("/api/voice/key", json={}).json()
    assert r["button"] == "ctrl + d" and r["button_name"] == "Ctrl + D" and r["replies"] is True
    monkeypatch.setattr(service, "choose", lambda: "")
    r = client.post("/api/voice/key", json={})
    assert r.status_code == 409 and "No key came through" in r.json()["detail"] and service.button == "ctrl + d"
