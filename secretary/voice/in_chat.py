"""Speaking in the chat page: one message by the microphone button, or a live call that goes back and forth.

The microphone is never open while the AI thinks or speaks, so it cannot hear its own voice. It opens again a moment after the
last word. To cut an answer short the owner presses the talk key or a button; talking over it does nothing.
What the owner says goes into the chat like a typed message, with the same rules. Runs on the loop's own thread (service.py),
so hold-to-talk and the chat never use the microphone at the same time."""
from __future__ import annotations

import queue
from typing import TYPE_CHECKING, Any

from secretary.llm.ear import EarError, EarUnclear
from secretary.voice import words
from secretary.voice.sound import Listening

if TYPE_CHECKING:
    from secretary.voice.service import Parts, Report, VoiceService

PAUSE_ONCE_S = 1.6  # quiet this long after speech: the message is finished
PAUSE_CALL_S = 1.0
NOBODY_ONCE_S = 8.0
NOBODY_CALL_S = 25.0  # one listening round
ROUNDS = 3  # quiet rounds in a row, then the call ends by itself
ECHO_S = 0.35  # the room and the loudspeaker go quiet
STEP_S = 0.05


class InChat:
    def __init__(self, service: VoiceService) -> None:
        self.s = service
        self.orders: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=50)

    # ---- from the page: once | call | done | end | hush | answer

    def order(self, kind: str, what: Any = None) -> None:
        try:
            self.orders.put_nowait((kind, what))
        except queue.Full:
            pass

    def _next(self) -> tuple[str, Any]:
        try:
            return self.orders.get_nowait()
        except queue.Empty:
            return "", None

    def look(self, p: Parts) -> bool:
        """Something to do for the chat page? Does it, and returns True."""
        kind, _ = self._next()
        if kind not in ("once", "call"):  # an order for a call that has already ended
            return False
        s, end = self.s, ""
        p.mouth.hush()
        try:
            problem = s.problem()
            if problem:
                end = words.box(problem, s.zh)
            else:
                s.no_to_waiting(p)
                p.ear.warm()
                s.wake()
                end = self._once(p) if kind == "once" else self._call(p)
        except Exception:
            end = words.box("failed", s.zh)
            raise
        finally:
            p.mouth.hush()
            s.tell_page("talk_end", end)
            s.let_go_of_key(p)
        return True

    # ---- listening until the owner pauses

    def _listen(self, p: Parts, pause: float, nobody: float, *, key_ends: bool, step: bool = False) -> tuple[str, Any]:
        """("said", words) | ("quiet" | "unclear" | "failed" | "no_mic" | "end", None) | ("answer", Report) | ("closed", None)"""
        from secretary.voice.service import MAX_S, NoMicrophone

        s = self.s
        p.keys.tapped()
        try:
            p.mic.start()
        except NoMicrophone:
            return "no_mic", None
        s.tell_page("talk_state", "listening")
        began, ends, was, out = s.now(), Listening(), False, ("", None)
        try:
            while s.now() - began < MAX_S:
                if s.over():
                    return "end", None
                kind, what = self._next()
                if kind in ("end", "answer"):
                    return kind, what
                if kind == "done" or (key_ends and (p.keys.tapped() or p.keys.down(s.keys))):
                    break
                if step and (got := p.bubble.got()) is not None:
                    return ("said", got[1]) if got[0] == "text" else ("closed", None)
                ends.feed(p.mic.new())
                if ends.spoken and not was:
                    was = True
                    s.tell_page("talk_state", "hearing")
                if ends.spoken and ends.quiet_s >= pause:
                    break
                if not ends.spoken and s.now() - began > nobody:
                    out = ("quiet", None)
                    break
                s.wait(STEP_S)
        finally:
            wav, seconds, peak = p.mic.stop()
        if out[0]:
            return out
        if not s.loud_enough(seconds, peak):
            return "quiet", None
        s.tell_page("talk_state", "writing")
        try:
            text = p.ear.hear(wav, s.names())
        except EarUnclear:
            return "unclear", None
        except EarError:
            return "failed", None
        if s.over():
            return "end", None
        if not text.strip(" .,!?。，！？"):
            return "quiet", None
        s.zh = words.is_chinese(text)
        return "said", text

    def _once(self, p: Parts) -> str:
        how, text = self._listen(p, PAUSE_ONCE_S, NOBODY_ONCE_S, key_ends=True)
        if how == "said":
            self.s.tell_page("talk_text", text)
            return ""
        return "" if how in ("end", "answer") else words.box({"quiet": "nothing"}.get(how, how), self.s.zh)

    # ---- the call

    def _call(self, p: Parts) -> str:
        from secretary.voice.service import YES_WAIT_S

        s, step, again, quiet = self.s, None, False, 0
        deadline = 0.0
        while not s.over():
            agreed = False
            how, got = self._listen(p, PAUSE_CALL_S, NOBODY_CALL_S, key_ends=False, step=step is not None)
            if step is not None and how != "answer" and s.now() >= deadline:
                break
            if how == "quiet":
                quiet += 1
                if quiet >= ROUNDS:
                    self._drop(p, step)
                    return words.box("call_quiet", s.zh)
                continue
            quiet = 0
            if how == "end":
                break
            if how in ("no_mic", "failed"):
                self._drop(p, step)
                return words.box(how, s.zh)
            if how == "unclear":
                if not self._say(p, words.box("unclear", s.zh), s.zh):
                    break
                continue
            if how == "closed":
                self._drop(p, step)
                step = None
                continue
            if how == "said":
                if words.ends_call(got):
                    break
                if step is not None:
                    meant = s.read_yes(got)
                    if s.over() or s.now() >= deadline:
                        break
                    if meant == "unclear" and not again:
                        again = True
                        if not self._say(p, words.box("say_again_call", step.zh), step.zh):
                            break
                        continue
                    p.bubble.hide()
                    s.tell_page("talk_yes" if meant == "yes" else "talk_no", step.step)  # only the step that was shown
                    zh, step, agreed = step.zh, None, meant == "yes"
                    if meant not in ("yes", "other"):
                        if not self._say(p, words.box("no", zh), zh):
                            break
                        continue
                    if meant == "other" and not s.tell_page("talk_ask", got):
                        break
                elif not s.tell_page("talk_ask", got):
                    break
                s.tell_page("talk_state", "thinking")
                got = self._answer()
                if got is None:
                    break
            elif step is not None:  # the owner pressed the card in the chat instead
                p.bubble.hide()
            step, again = None, False
            if got.outcome == "approval" and got.step:
                step = got
                deadline = s.now() + YES_WAIT_S
                p.bubble.ask(words.OUTCOMES["approval"][0][1 if got.zh else 0], f"{got.reply}\n\n{words.box('say_yes', got.zh)}", typing=True)
            aloud, zh = words.for_call(got.outcome, got.reply, got.zh, got.private)
            if agreed and not aloud:
                aloud, zh = words.box("done", got.zh), got.zh
            if aloud and not self._say(p, aloud, zh):
                break
        self._drop(p, step)
        return ""

    def _drop(self, p: Parts, step: Report | None) -> None:
        if step is not None:  # no answer is a no
            p.bubble.hide()
            self.s.tell_page("talk_no", step.step)

    def _answer(self) -> Report | None:
        while not self.s.over():
            kind, what = self._next()
            if kind == "answer":
                return what
            if kind == "end":
                return None
            self.s.wait(STEP_S)
        return None

    def _say(self, p: Parts, text: str, zh: bool) -> bool:
        """Speaks to the end, or until the owner cuts it short. False: the call is over."""
        s = self.s
        s.tell_page("talk_state", "speaking")
        p.keys.tapped()
        p.mouth.say(text, zh)
        until, going = s.now() + 5 + 0.4 * len(text), True
        while p.mouth.busy() and s.now() < until:
            if s.over():
                going = False
                break
            kind, _ = self._next()
            if kind == "end":
                going = False
                break
            if kind == "hush" or p.keys.tapped() or p.keys.down(s.keys):
                break
            s.wait(STEP_S)
        p.mouth.hush()
        if going:
            s.wait(ECHO_S)
        return going
