"""Hold the key, speak, let go: the loop behind it. Everything that touches Windows is handed in, so tests use fakes."""
from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from secretary.voice import words
from secretary.voice.ear import EarError

log = logging.getLogger(__name__)

HOLD_S = 0.2  # a shorter press is an ordinary key press
MAX_S = 30.0
MIN_S = 0.4
STEP_S = 0.03
QUIET_PEAK = 250  # of 32,767: below this nobody spoke
DEFAULT_BUTTON = "right ctrl"


class NoMicrophone(RuntimeError):
    """The microphone could not be opened."""


class Keys(Protocol):
    def down(self, vk: int) -> bool: ...
    def other_down(self, vk: int) -> bool: ...


class Mic(Protocol):
    def start(self) -> None: ...
    def stop(self) -> tuple[bytes, float, int]: ...  # wav, seconds, loudest sample


class Box(Protocol):
    def show(self, title: str, body: str = "", seconds: float = 0) -> None: ...
    def hide(self) -> None: ...
    def close(self) -> None: ...


class Mouth(Protocol):
    def say(self, text: str, zh: bool) -> None: ...
    def hush(self) -> None: ...
    def close(self) -> None: ...


@dataclass
class Parts:
    keys: Keys
    mic: Mic
    ear: Any
    box: Box
    mouth: Mouth


class VoiceService:
    def __init__(self, settings: Any, *, parts: Callable[[], Parts], deliver: Callable[[str, str], bool],
                 connected: Callable[[], bool], locked: Callable[[], bool], ready: Callable[[], bool],
                 names: Callable[[], tuple[str, ...]] = tuple, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.settings = settings
        self._make, self._deliver, self._connected = parts, deliver, connected
        self._locked, self._ready, self._names = locked, ready, names
        self._clock, self._sleep = clock, sleep
        self._parts: Parts | None = None
        self._reports: queue.Queue[tuple[str, str, bool]] = queue.Queue(maxsize=20)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._zh = False  # the language of the last thing that was said

    # ---- the owner's choices, read each time so that a change works at once

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.settings, "voice_enabled", False))

    @property
    def button(self) -> str:
        name = str(getattr(self.settings, "voice_button", "") or DEFAULT_BUTTON)
        return name if name in words.BUTTONS else DEFAULT_BUTTON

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
        if p is not None:
            for part in (p.ear, p.box, p.mouth):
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
        p, vk = self._parts, words.BUTTONS[self.button]
        if p.keys.down(vk):
            self._held(p, vk)
            return
        self._tell(p)
        p.ear.rest(60.0 * max(1, int(getattr(self.settings, "ai_idle_minutes", 15) or 15)))

    def _released(self, p: Parts, vk: int) -> None:
        while p.keys.down(vk) and not self._stop.is_set():
            self._sleep(STEP_S)

    def _held(self, p: Parts, vk: int) -> None:
        began = self._clock()
        while self._clock() - began < HOLD_S:
            if not p.keys.down(vk):
                return
            if p.keys.other_down(vk):  # Ctrl+C and the like
                self._released(p, vk)
                return
            self._sleep(STEP_S)
        p.mouth.hush()
        problem = ("locked" if self._locked() else "not_ready" if not self._ready()
                   else "no_page" if not self._connected() else "")
        if problem:
            p.box.show(words.box(problem, self._zh), seconds=5)
            self._released(p, vk)
            return
        p.ear.warm()
        try:
            p.mic.start()
        except NoMicrophone:
            p.box.show(words.box("no_mic", self._zh), seconds=7)
            self._released(p, vk)
            return
        p.box.show(words.box("listening", self._zh))
        began, dropped = self._clock(), False
        try:
            while p.keys.down(vk) and self._clock() - began < MAX_S and not self._stop.is_set():
                if p.keys.other_down(vk):
                    dropped = True
                    break
                self._sleep(STEP_S)
        finally:
            wav, seconds, peak = p.mic.stop()
        if dropped or self._stop.is_set():
            p.box.hide()
            self._released(p, vk)
            return
        if seconds < MIN_S:
            p.box.hide()
            return
        if peak < QUIET_PEAK:
            p.box.show(words.box("nothing", self._zh), seconds=4)
            self._released(p, vk)
            return
        p.box.show(words.box("writing", self._zh))
        try:
            text = p.ear.hear(wav, self._names())
        except EarError:
            p.box.show(words.box("failed", self._zh), seconds=4)
            return
        if not text.strip(" .,!?。，！？"):
            p.box.show(words.box("nothing", self._zh), seconds=4)
            return
        self._zh = words.is_chinese(text)
        self._released(p, vk)
        self._hand_over(p, vk, text)

    def _hand_over(self, p: Parts, vk: int, text: str) -> None:
        if words.is_stop(text):
            self._deliver("stop", text)
            return
        # the words stay on the screen for a moment: a wrong word is seen before anything happens
        p.box.show(text, words.box("again", self._zh, button=words.BUTTON_NAMES[self.button]))
        until = self._clock() + min(3.0, 1.2 + 0.03 * len(text))
        while self._clock() < until:
            if self._stop.is_set():
                return
            if p.keys.down(vk):  # a tap cancels; holding on starts a new sentence
                p.box.show(words.box("cancelled", self._zh), seconds=1.5)
                return
            self._sleep(STEP_S)
        if self._deliver("ask", text):
            p.box.show(text, words.box("working", self._zh), seconds=2.5)
        else:
            p.box.show(words.box("no_page", self._zh), seconds=5)

    # ---- what the chat page says back

    def report(self, outcome: str, reply: str = "", *, zh: bool | None = None) -> None:
        if outcome in words.OUTCOMES or outcome == "queued":
            try:
                self._reports.put_nowait((outcome, reply[:2000], self._zh if zh is None else zh))
            except queue.Full:
                pass

    def _tell(self, p: Parts) -> None:
        try:
            outcome, reply, zh = self._reports.get_nowait()
        except queue.Empty:
            return
        if outcome == "queued":
            p.box.show(words.box("queued", zh), seconds=3)
            return
        title, spoken = (pair[1 if zh else 0] for pair in words.OUTCOMES[outcome])
        body = words.short(reply)
        p.box.show(title, body, seconds=min(12.0, 3.0 + 0.05 * len(body)))
        if getattr(self.settings, "voice_replies", True):
            p.mouth.say(spoken, zh)
