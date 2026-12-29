"""Did somebody speak? Speech goes up and down; an empty room, a fan or a switched-off microphone stays level. The listening
model writes sentences nobody said when it gets only noise, so such a recording is dropped before it."""
from __future__ import annotations

import array
import math

FRAME_S = 0.03
RISE_DB = 7.0  # speech stands out this much from the quiet parts
SPEECH_FRAMES = 5  # 0.15 seconds of it; a click is shorter


def _level(part: array.array) -> float:
    mean = sum(part) / len(part)
    return 10 * math.log10(max(1.0, sum(x * x for x in part) / len(part) - mean * mean))


def speech_in(samples: array.array, rate: int) -> bool:
    size = max(1, int(rate * FRAME_S))
    levels = []
    for at in range(0, len(samples) - size + 1, size):
        levels.append(_level(samples[at:at + size]))
    if len(levels) < SPEECH_FRAMES:
        return False
    floor = sorted(levels)[len(levels) // 10]
    return sum(x >= floor + RISE_DB for x in levels) >= SPEECH_FRAMES


class Listening:
    """Follows a recording while it runs: has somebody spoken, and for how long has it been quiet since?"""

    LOWEST_DB = 34.0  # below this it is the microphone's own noise

    def __init__(self, rate: int = 16000) -> None:
        self._size, self._rest = max(1, int(rate * FRAME_S)), array.array("h")
        self._levels: list[float] = []
        self.spoken, self.quiet_s = False, 0.0

    def feed(self, raw: bytes) -> None:
        if not raw:
            return
        self._rest.frombytes(raw[:len(raw) // 2 * 2])
        at = 0
        while at + self._size <= len(self._rest):
            self._levels.append(_level(self._rest[at:at + self._size]))
            at += self._size
        if not at:
            return
        self._rest = self._rest[at:]
        floor = max(sorted(self._levels)[len(self._levels) // 10] + RISE_DB, self.LOWEST_DB)
        loud = [i for i, x in enumerate(self._levels) if x >= floor]
        if len(loud) >= SPEECH_FRAMES:
            self.spoken = True
        self.quiet_s = (len(self._levels) - 1 - loud[-1]) * FRAME_S if loud else len(self._levels) * FRAME_S
