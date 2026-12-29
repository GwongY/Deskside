"""Hold-to-talk (secretary/voice/): the loop with a pretend key, microphone, model, box and voice. Nothing real is used."""
from __future__ import annotations

import array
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
from secretary.voice.service import NoMicrophone, Parts, Report, VoiceService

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
        assert not self.mic_open
        self.said.append((text, zh))
        self.speaks_until = self.t + 1

    def hush(self):
        self.speaks_until = 0.0

    # speaking in the chat: sound comes in as time passes, and the voice needs a second for every sentence
    speaks_until, talking, heard_to = 0.0, (), 0.0

    def busy(self):
        return self.t < self.speaks_until

    def new(self):
        assert self.mic_open and not self.busy()  # it never listens to itself
        since, self.heard_to = max(self.heard_to, self.t0), self.t
        out = array.array("h")
        for i in range(int((self.t - since) * 16000)):
            loud = any(a <= since + i / 16000 < b for a, b in self.talking)
            out.append(((i * 7919) % 201 - 100) * (60 if loud else 0))
        return out.tobytes()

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


# ---- speaking in the chat page

class Chat(Rig):
    """The page: answers each question of a call after half a second."""

    def __init__(self, sentences, answers=(), *, gap=0.2, **kw):
        super().__init__([], **kw)
        self.sentences, self.answers, self.gap, self.page = list(sentences), list(answers), gap, []
        self.at = []  # orders the owner gives at a moment: (time, kind)

    def start(self):
        super().start()
        if self.sentences:  # the owner speaks for a second whenever it listens
            self.talking = (*self.talking, (self.t + self.gap, self.t + self.gap + 1))

    def hear(self, wav, names):
        self.heard = self.sentences.pop(0)
        return super().hear(wav, names)

    def deliver(self, kind, text):
        self.page.append((kind, text))
        if kind in ("talk_ask", "talk_yes") and self.answers:
            self.at.append((self.t + 0.5, "answer", self.answers.pop(0)))
        return super().deliver(kind, text)

    def sleep(self, s):
        super().sleep(s)
        for one in [o for o in self.at if o[0] <= self.t]:
            self.at.remove(one)
            self.service.chat.order(*one[1:])

    def talk(self, kind):
        self.service.chat.order(kind)
        self.run(1.0 if kind == "once" else 0.1)
        return self

    def got(self, kind):
        return [t for k, t in self.page if k == kind]


def _says(outcome="finished", reply="", **kw):
    return Report(outcome, reply, **kw)


def test_the_microphone_button_writes_into_the_message_box_after_a_pause():
    r = Chat(["what is due this week"]).talk("once")
    assert r.got("talk_text") == ["what is due this week"] and r.got("talk_ask") == [] and r.got("talk_end") == [""]
    assert r.got("talk_state") == ["listening", "hearing", "writing"] and r.said == [] and not r.mic_open
    assert 2.6 < r.t < 3.5  # 0.2 + 1 second of speech + the pause
    r = Chat([], peak=9000).talk("once")
    assert "heard nothing" in r.got("talk_end")[0] and r.t < 10
    r = Chat(["hello"], mic_ok=False).talk("once")
    assert "cannot use the microphone" in r.got("talk_end")[0]
    r = Chat(["hello"], locked=True).talk("once")
    assert "locked" in r.got("talk_end")[0] and r.recorded == 0


def test_the_button_can_end_or_drop_a_message():
    r = Chat(["hello"])
    r.at = [(0.9, "done")]
    assert r.talk("once").got("talk_text") == ["hello"] and r.t < 2
    r = Chat(["hello"])
    r.at = [(0.9, "end")]
    assert r.talk("once").got("talk_text") == [] and not r.mic_open and r.got("talk_end") == [""]


def test_a_call_goes_back_and_forth_and_never_hears_itself():
    r = Chat(["what is due", "聽日有咩做", "bye"], [_says(reply="**Lab report** is due on Friday"), _says(reply="聽日冇嘢做", zh=True)]).talk("call")
    assert r.got("talk_ask") == ["what is due", "聽日有咩做"] and r.got("talk_end") == [""]
    assert r.said == [("Lab report is due on Friday.", False), ("聽日冇嘢做。", True)]  # Rig.new and Rig.say check that it never overlaps
    assert not r.mic_open and r.bubble.asked == []


def test_an_answer_can_be_cut_short_and_the_call_ended():
    r = Chat(["one", "two"], [_says(reply="A long answer")])
    r.at = [(3.6, "hush"), (4.4, "end")]
    r.talk("call")
    assert len(r.said) == 1 and r.t < 5 and not r.mic_open and r.got("talk_end") == [""]
    r = Chat(["one"])  # hung up while it thinks: no answer comes any more
    r.at = [(5, "end"), (6, "answer", _says(reply="late"))]
    assert r.talk("call").said == [] and r.t < 6
    r.run(8)
    assert r.said == [] and r.got("talk_end") == [""]


def test_a_call_ends_by_itself_when_nobody_speaks_or_the_window_closes():
    r = Chat([]).talk("call")
    assert "nobody spoke" in r.got("talk_end")[0] and 70 < r.t < 80 and r.recorded == 3
    r = Chat(["one"])
    r.service._connected = lambda: r.t < 1
    r.talk("call")
    assert not r.mic_open and r.t < 1.5


def test_money_and_health_are_never_read_out_in_a_call():
    r = Chat(["how much did I spend", "bye"], [_says(reply="You spent $420", private=True)]).talk("call")
    assert r.said == [("The answer is on the screen.", False)]


STEP = {"outcome": "approval", "reply": "Send to Ben: see you at 7", "step": "t1"}


@pytest.mark.parametrize(("answer", "sent", "last"), [
    ("yes", [("talk_yes", "t1")], "Done."), ("no", [("talk_no", "t1")], "OK, I did not do it."),
    ("open Spotify", [("talk_no", "t1")], "ok")])
def test_a_step_in_a_call_needs_a_yes_to_exactly_that_step(answer, sent, last):
    r = Chat(["tell Ben", answer, "bye"], [_says(**STEP), _says(reply="" if answer == "yes" else "ok")])
    r.service._read_yes = lambda t: {"open Spotify": "other"}.get(t) or consent.read(t)
    r.talk("call")
    assert [p for p in r.page if p[0] in ("talk_yes", "talk_no")] == sent
    assert r.bubble.asked[0][1].startswith("Send to Ben: see you at 7") and not r.bubble.shown
    assert "Ben" not in str(r.said) and r.said[1][0].startswith(last)
    assert r.got("talk_ask") == ["tell Ben"] + (["open Spotify"] if answer == "open Spotify" else [])


def test_an_unclear_answer_is_asked_once_more_and_hanging_up_is_a_no():
    r = Chat(["tell Ben", "hmm", "hmm", "bye"], [_says(**STEP)]).talk("call")
    assert "Was that a yes" in r.said[1][0] and r.got("talk_no") == ["t1"] and r.got("talk_yes") == []
    r = Chat(["tell Ben", "bye"], [_says(**STEP)]).talk("call")
    assert r.got("talk_no") == ["t1"] and not r.bubble.shown
    r = Chat(["tell Ben", "bye"], [_says("look")]).talk("call")  # cannot be shown whole: only the card in the chat
    assert r.bubble.asked == [] and "check this one" in r.said[0][0]


def test_what_is_read_out_in_a_call():
    say = words.for_call
    assert say("finished", "Due this week:\n- **Quiz** on Monday\n- Essay on Friday\nhttps://x.example/a", False, False)[0] == (
        "Due this week: Quiz on Monday. Essay on Friday.")
    long = say("finished", "This is one sentence of it. " * 40, False, False)[0]
    assert len(long) < 360 and long.endswith("of it. The rest is in the chat.")
    assert say("finished", "呢個係一句說話。" * 80, False, False)[0].endswith("。 其餘嘅喺對話度。")
    assert say("failed", "Traceback", False, False)[0] == "That did not work."
    assert words.ends_call("OK, bye!") and words.ends_call("收線。") and words.ends_call("停") and not words.ends_call("say bye to Ben")


def test_the_pause_after_speech_is_found_in_room_noise():
    import random

    rnd, hears = random.Random(1), sound.Listening()
    noise = lambda s, amp: array.array("h", [rnd.randint(-amp, amp) for _ in range(int(16000 * s))]).tobytes()  # noqa: E731
    hears.feed(noise(3, 150))
    assert not hears.spoken
    hears.feed(noise(1, 5000))
    assert hears.spoken and hears.quiet_s < 0.1
    hears.feed(noise(1.2, 150))
    assert 1.1 < hears.quiet_s < 1.3


def test_the_page_starts_a_call_and_sends_answers(client):
    service = client.app.state.voice
    with client:
        with client.websocket_connect("/ws/voice", headers={"origin": "http://127.0.0.1:8765", "host": "127.0.0.1:8765"}) as ws:
            for d in ({"talk": "call"}, {"talk": "nonsense"},
                      {"talk": "answer", "outcome": "finished", "reply": "7 hours", "heard": "how did I sleep last night?"}):
                ws.send_text(json.dumps(d))
            assert service.chat.orders.get(timeout=3) == ("call", None)
            kind, r = service.chat.orders.get(timeout=3)
            assert (kind, r.reply, r.private) == ("answer", "7 hours", True) and service._reports.empty()


def test_late_typed_yes_is_neither_approval_nor_a_new_job():
    r = _asks("x", ())
    r.t = r.service._waiting_until
    r.bubble.back.append(("text", "yes"))
    r.service.tick()
    assert [s[:2] for s in r.sent] == [("no", "t1")]


def test_the_approval_can_expire_while_the_model_reads_the_answer():
    r = _asks("yes")

    def slow_read(text):
        r.sleep(281)
        return "yes"

    r.service._read_yes = slow_read
    r.run()
    assert [s[:2] for s in r.sent] == [("no", "t1")]


def test_lock_during_hold_discards_the_recording():
    r = Rig([(1, 3)], heard="yes")
    r.service._locked = lambda: r.t >= 2
    r.run()
    assert not r.mic_open and not r.sent and r.recorded == 1 and not r.boxes[1:]


@pytest.mark.parametrize("cause", ["locked", "disabled", "late"])
def test_call_rechecks_before_applying_a_yes(cause):
    r = Chat(["tell Ben", "yes"], [_says(**STEP)])

    def interrupted(text):
        if cause == "locked":
            r.state["locked"] = True
        elif cause == "disabled":
            r.settings.voice_enabled = False
        else:
            r.sleep(281)
        return "yes"

    r.service._read_yes = interrupted
    r.talk("call")
    assert r.got("talk_yes") == [] and r.got("talk_no") == ["t1"]
