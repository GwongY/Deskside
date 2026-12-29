"""Hold the key, speak, let go: the loop behind it. Everything that touches Windows is handed in, so tests use fakes."""
from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from secretary.llm.ear import EarError, EarUnclear
from secretary.voice import buttons, consent, words
from secretary.voice.in_chat import InChat

log = logging.getLogger(__name__)

HOLD_S = 0.2  # a shorter press is an ordinary key press
MAX_S = 30.0
MIN_S = 0.4
STEP_S = 0.03
QUIET_PEAK = 250  # of 32,767: below this nobody spoke
CHOOSE_S = 12.0  # to press the key the owner wants
YES_WAIT_S = 280.0  # a step that waits for a yes: no answer by then is a no (its signed approval ends at 300)
TAP_S = 0.15  # a button that lets go sooner cannot be held


class NoMicrophone(RuntimeError):
    """The microphone could not be opened."""


class Keys(Protocol):
    def down(self, keys: tuple[int, ...]) -> bool: ...
    def other_down(self, keys: tuple[int, ...]) -> bool: ...
    def pressed(self) -> set[int]: ...
    def claim(self, keys: tuple[int, ...]) -> bool: ...
    def tapped(self) -> bool: ...
    def close(self) -> None: ...


class Mic(Protocol):
    def start(self) -> None: ...
    def stop(self) -> tuple[bytes, float, int]: ...  # wav, seconds, loudest sample
    def new(self) -> bytes: ...  # what came in since the last look, while it is open


class Box(Protocol):
    def show(self, title: str, body: str = "", seconds: float = 0) -> None: ...
    def hide(self) -> None: ...
    def close(self) -> None: ...


class Mouth(Protocol):
    def say(self, text: str, zh: bool) -> None: ...
    def busy(self) -> bool: ...  # still speaking
    def hush(self) -> None: ...
    def close(self) -> None: ...


class Bubble(Protocol):
    def ask(self, title: str, body: str, *, typing: bool, seconds: float = 0) -> None: ...
    def hide(self) -> None: ...
    def got(self) -> tuple[str, str] | None: ...
    def close(self) -> None: ...


@dataclass
class Report:
    """What the page says back about one job."""
    outcome: str
    reply: str = ""
    zh: bool = False
    step: str = ""  # the one step a yes is for
    silent: bool = False  # it was done and nobody asked for an answer
    private: bool = False  # money or health: shown, never read out loud


@dataclass
class Parts:
    keys: Keys
    mic: Mic
    ear: Any
    box: Box
    mouth: Mouth
    bubble: Bubble
    cursor: Any = None  # the AI's drawn cursor (voice/cursor.py)


class VoiceService:
    def __init__(self, settings: Any, *, parts: Callable[[], Parts], deliver: Callable[[str, str], bool],
                 connected: Callable[[], bool], locked: Callable[[], bool], ready: Callable[[], bool],
                 names: Callable[[], tuple[str, ...]] = tuple, wake: Callable[[], None] = lambda: None, pressed: Callable[[], None] = lambda: None,
                 read_yes: Callable[[str], str] = consent.read, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.settings = settings
        self._make, self._deliver, self._connected = parts, deliver, connected
        self._locked, self._ready, self._names = locked, ready, names
        self._wake, self._read_yes, self._pressed = wake, read_yes, pressed
        self._clock, self._sleep = clock, sleep
        self._waiting: Report | None = None  # the step on the screen that waits for a yes
        self._waiting_until, self._asked_again = 0.0, False
        self._parts: Parts | None = None
        self._reports: queue.Queue[Report] = queue.Queue(maxsize=20)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._choosing, self._wanted = threading.Lock(), threading.Event()
        self._chosen: queue.Queue[str | buttons.ButtonError] = queue.Queue()
        self._claimed_for: tuple[int, ...] = ()
        self._claimed = False  # Windows gives the key to us alone, so a quick tap can start and end a sentence too
        self.zh = False  # the language of the last thing that was said
        self.chat = InChat(self)

    # ---- the owner's choices, read each time so that a change works at once

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.settings, "voice_enabled", False))

    @property
    def keys(self) -> tuple[int, ...]:
        try:
            return buttons.parse(str(getattr(self.settings, "voice_button", "") or buttons.DEFAULT))
        except buttons.ButtonError:
            return buttons.parse(buttons.DEFAULT)

    @property
    def taken(self) -> bool:
        """Another program already has this key, so that program acts on it as well."""
        return bool(self._claimed_for) and self._claimed_for == self.keys and not self._claimed and buttons.can_claim(self.keys)

    @property
    def button(self) -> str:
        return buttons.word_of(self.keys)

    # ---- choosing the key: the owner presses it once, and only then every key is looked at

    def choose(self) -> str:
        """Waits for the owner's key. Returns its words; "" when nothing came; raises ButtonError when it cannot be used."""
        if not self.enabled or not self._choosing.acquire(blocking=False):
            return ""
        try:
            self._chosen = queue.Queue()
            self._wanted.set()
            try:
                got = self._chosen.get(timeout=CHOOSE_S + 6)
            except queue.Empty:
                return ""
            if isinstance(got, buttons.ButtonError):
                raise got
            return got
        finally:
            self._wanted.clear()
            self._choosing.release()

    def _choose(self, p: Parts) -> None:
        answer: str | buttons.ButtonError = ""
        until = self._clock() + CHOOSE_S
        while p.keys.pressed() and self._clock() < until and not self._stop.is_set():
            self._sleep(STEP_S)  # the click or the key that started this
        while self._clock() < until and not self._stop.is_set():
            seen = p.keys.pressed()
            if not seen:
                self._sleep(0.01)
                continue
            began, held = self._clock(), seen
            while held and self._clock() - began < 3 and not self._stop.is_set():
                seen = seen | held
                self._sleep(0.01)
                held = p.keys.pressed()
            keys = buttons.tidy(seen)
            if keys == {0x1B}:
                break
            try:
                if self._clock() - began < TAP_S and not buttons.can_claim(tuple(keys)):
                    raise buttons.ButtonError("That was only a quick tap. Hold it for a second. If your button always sends a "
                                              "quick tap, it cannot be held, so choose another one.")
                answer = buttons.word_of(buttons.parse(buttons.word_of(keys)))
            except buttons.ButtonError as exc:
                answer = exc
            while p.keys.pressed() and self._clock() < until and not self._stop.is_set():
                self._sleep(STEP_S)  # let go first, or the new key would start listening at once
            break
        self._wanted.clear()
        self._chosen.put(answer)

    # ---- life

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="voice", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(3)
        self._put_away()

    def _put_away(self) -> None:
        p, self._parts = self._parts, None
        self._claimed_for, self._claimed = (), False
        if p is not None:
            for part in (p.keys, p.ear, p.box, p.mouth, p.bubble, *([p.cursor] if p.cursor else [])):
                try:
                    part.close()
                except Exception:  # noqa: BLE001 - closing one part must not keep the others open
                    pass

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                if not self.enabled:
                    self._put_away()
                    self._stop.wait(1.0)
                    continue
                self.tick()
                self._sleep(STEP_S)
            except Exception as exc:  # noqa: BLE001 - the key must keep working after any problem
                log.warning("voice: %s", type(exc).__name__)
                self._put_away()
                self._stop.wait(2.0)

    # ---- one round

    def tick(self) -> None:
        if self._parts is None:
            self._parts = self._make()
        p, keys = self._parts, self.keys
        if self._wanted.is_set():
            self._choose(p)
            return
        if keys != self._claimed_for:
            p.keys.close()
            self._claimed = buttons.can_claim(keys) and p.keys.claim(keys)
            self._claimed_for = keys
        tapped = p.keys.tapped()
        if tapped or p.keys.down(keys):
            self._held(p, keys)
            return
        if self.chat.look(p):
            return
        self._typed(p)
        self._tell(p)
        p.ear.rest(60.0 * max(1, int(getattr(self.settings, "ai_idle_minutes", 15) or 15)))

    # ---- for the chat page (in_chat.py)

    def problem(self) -> str:
        return ("locked" if self._locked() else "not_ready" if not self._ready()
                else "no_page" if not self._connected() else "")

    def over(self) -> bool:
        """The switch went off, the app is locked, or its window is gone."""
        return self._stop.is_set() or not self.enabled or not self._connected() or self._locked()

    def now(self) -> float:
        return self._clock()

    def wait(self, seconds: float) -> None:
        self._sleep(seconds)

    def wake(self) -> None:
        self._wake()

    def names(self) -> tuple[str, ...]:
        return self._names()

    def read_yes(self, text: str) -> str:
        return self._read_yes(text)

    def tell_page(self, kind: str, text: str) -> bool:
        return self._deliver(kind, text)

    def loud_enough(self, seconds: float, peak: int) -> bool:
        return seconds >= MIN_S and peak >= QUIET_PEAK

    def no_to_waiting(self, p: Parts) -> None:
        """A step from a quiet job still waits for its yes: a new conversation begins, so it is a no."""
        if self._waiting is not None:
            self._deliver("no", self._waiting.step)
            self._waiting = None
        p.bubble.hide()
        p.box.hide()

    def let_go_of_key(self, p: Parts) -> None:
        self._released(p, self.keys)

    def _released(self, p: Parts, keys: tuple[int, ...]) -> None:
        while p.keys.down(keys) and not self._stop.is_set():
            self._sleep(STEP_S)
        p.keys.tapped()

    def _let_go(self, p: Parts, keys: tuple[int, ...]) -> None:
        """Forgets a short press; a key that stays down goes on to a new sentence."""
        began = self._clock()
        while p.keys.down(keys) and self._clock() - began < HOLD_S:
            self._sleep(STEP_S)
        p.keys.tapped()

    def _held(self, p: Parts, keys: tuple[int, ...]) -> None:
        began = self._clock()
        by_tap = False
        while self._clock() - began < HOLD_S:
            if not p.keys.down(keys):
                if not self._claimed:
                    return
                by_tap = True
                break
            if p.keys.other_down(keys):  # Ctrl+C and the like
                self._released(p, keys)
                return
            self._sleep(STEP_S)
        self._pressed()  # before anything is drawn
        p.mouth.hush()
        problem = self.problem()
        if problem:
            p.box.show(words.box(problem, self.zh), seconds=5)
            self._released(p, keys)
            return
        p.ear.warm()
        if self.over():
            return
        self._wake()  # the AI may be resting: it loads while the owner speaks
        try:
            p.mic.start()
        except NoMicrophone:
            p.box.show(words.box("no_mic", self.zh), seconds=7)
            self._released(p, keys)
            return
        p.box.show(words.box("listening_tap", self.zh, button=buttons.name_of(self.button)) if by_tap
                   else words.box("listening", self.zh))
        p.keys.tapped()  # the press that started this
        began, dropped = self._clock(), False
        try:
            while self._clock() - began < MAX_S and not self.over():
                if (p.keys.tapped() or p.keys.down(keys)) if by_tap else not p.keys.down(keys):
                    break
                if not by_tap and p.keys.other_down(keys):
                    dropped = True
                    break
                self._sleep(STEP_S)
        finally:
            wav, seconds, peak = p.mic.stop()
        if dropped or self.over():
            p.box.hide()
            self._released(p, keys)
            return
        if seconds < MIN_S:
            p.box.hide()
            self._let_go(p, keys)
            return
        if peak < QUIET_PEAK:
            p.box.show(words.box("nothing", self.zh), seconds=4)
            self._released(p, keys)
            return
        p.box.show(words.box("writing", self.zh))
        try:
            text = p.ear.hear(wav, self._names())
        except EarUnclear:
            p.box.show(words.box("unclear", self.zh), seconds=4)
            self._released(p, keys)
            return
        except EarError:
            p.box.show(words.box("failed", self.zh), seconds=4)
            self._released(p, keys)
            return
        if self.over():
            p.box.hide()
            return
        if not text.strip(" .,!?。，！？"):
            p.box.show(words.box("nothing", self.zh), seconds=4)
            self._released(p, keys)
            return
        self.zh = words.is_chinese(text)
        self._released(p, keys)
        self._hand_over(p, keys, text)

    def _hand_over(self, p: Parts, keys: tuple[int, ...], text: str) -> None:
        if words.is_stop(text):
            self._waiting = None
            p.bubble.hide()
            self._deliver("stop", text)
            return
        # the words stay on the screen for a moment: a wrong word is seen before anything happens
        p.box.show(text, words.box("again", self.zh, button=buttons.name_of(self.button)))
        until = self._clock() + min(2.5, 0.9 + 0.02 * len(text))
        while self._clock() < until:
            if self.over():
                p.box.hide()
                return
            if p.keys.tapped() or p.keys.down(keys):  # a tap cancels; holding on starts a new sentence
                p.box.show(words.box("cancelled", self.zh), seconds=1.5)
                self._let_go(p, keys)
                return
            self._sleep(STEP_S)
        self._take(p, text)

    def _take(self, p: Parts, text: str) -> None:
        """The owner's words, spoken or typed: the answer to the step that waits, or something new."""
        if self.over() or self._expired(p):
            p.box.hide()
            return
        step, zh = self._waiting, self.zh
        if step is not None:
            meant = self._read_yes(text)
            if self.over() or self._expired(p):  # the local model can take time
                p.box.hide()
                return
            if meant == "unclear" and not self._asked_again:
                self._asked_again = True
                p.box.hide()
                self._ask_yes(p, step, words.box("say_again", step.zh))
                return
            self._waiting = None
            p.bubble.hide()
            self._send(p, "yes" if meant == "yes" else "no", step.step)  # only for the step that was on the screen
            if meant == "yes":  # the bubble is gone and the work goes on: nothing more to say
                p.box.hide()
                return
            if meant != "other":
                p.box.show(words.box("no", zh), seconds=1.5)
                return
        p.bubble.hide()
        if self._send(p, "ask", text):
            p.box.hide()

    def _send(self, p: Parts, kind: str, text: str) -> bool:
        if self._deliver(kind, text):
            return True
        p.box.show(words.box("no_page", self.zh), seconds=5)
        return False

    def _typed(self, p: Parts) -> None:
        got = p.bubble.got()
        step = self._waiting
        if got is not None and got[0] == "text":
            if self._locked():
                p.box.show(words.box("locked", self.zh), seconds=5)
                return
            self.zh = words.is_chinese(got[1])
            p.mouth.hush()
            if words.is_stop(got[1]):
                self._waiting = None
                self._deliver("stop", got[1])
                return
            self._take(p, got[1])
        elif got is not None:
            p.mouth.hush()
            self._waiting = None
            if step is not None:  # closing the question is a no
                self._deliver("no", step.step)
        else:
            self._expired(p)

    def _expired(self, p: Parts) -> bool:
        step = self._waiting
        if step is not None and self._clock() >= self._waiting_until:
            self._waiting = None
            self._deliver("no", step.step)
            p.bubble.ask("", words.box("no_answer", step.zh), typing=False, seconds=20)
            return True
        return False

    # ---- what the chat page says back

    def report(self, outcome: str, reply: str = "", *, zh: bool | None = None, step: str = "", silent: bool = False,
               private: bool = False) -> None:
        if outcome in words.OUTCOMES or outcome == "queued":
            try:
                self._reports.put_nowait(Report(outcome, reply[:6000], self.zh if zh is None else zh, step, silent, private))
            except queue.Full:
                pass

    def _ask_yes(self, p: Parts, r: Report, how: str) -> None:
        self._waiting, self._waiting_until = r, self._clock() + YES_WAIT_S if self._waiting is not r else self._waiting_until
        title, spoken = (pair[1 if r.zh else 0] for pair in words.OUTCOMES["approval"])
        p.bubble.ask(title, f"{r.reply}\n\n{how}", typing=True)
        self._speak(p, spoken, r.zh)

    def _speak(self, p: Parts, text: str, zh: bool) -> None:
        if text and getattr(self.settings, "voice_replies", False):
            p.mouth.say(text, zh)

    def _tell(self, p: Parts) -> None:
        """Nothing appears and nothing is said when a job is simply done."""
        if self._waiting is not None:
            return
        try:
            r = self._reports.get_nowait()
        except queue.Empty:
            return
        if r.outcome in ("queued", "stopped"):
            p.box.show(words.box("queued", r.zh) if r.outcome == "queued" else words.OUTCOMES["stopped"][0][1 if r.zh else 0],
                       words.plain(r.reply, 200), seconds=2)
            return
        if r.silent and r.outcome == "finished":
            return
        if r.outcome == "approval":
            self._asked_again = False
            self._ask_yes(p, r, words.box("say_yes", r.zh))
            return
        title, spoken = (pair[1 if r.zh else 0] for pair in words.OUTCOMES[r.outcome])
        body = words.plain(r.reply)
        if r.outcome in ("finished", "question"):
            if not body:
                return
            aloud = "" if r.private else words.aloud(r.reply)
            zh = words.is_chinese(aloud) if aloud else r.zh
            spoken = aloud or spoken or words.box("on_screen", zh)
        else:
            zh = r.zh
        if r.outcome == "question":
            p.bubble.ask(title, f"{body}\n\n{words.box('say_answer', r.zh)}", typing=True)
        else:
            p.bubble.ask(title, body, typing=False, seconds=min(60.0, 8.0 + 0.08 * len(body)))
        self._speak(p, spoken, zh)
