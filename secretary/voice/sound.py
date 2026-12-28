"""Did somebody speak? Speech goes up and down; an empty room, a fan or a switched-off microphone stays level. The listening
model writes sentences nobody said when it gets only noise, so such a recording is dropped before it."""
from __future__ import annotations

import array
import math

FRAME_S = 0.03
RISE_DB = 7.0  # speech stands out this much from the quiet parts
SPEECH_FRAMES = 5  # 0.15 seconds of it; a click is shorter


def speech_in(samples: array.array, rate: int) -> bool:
    size = max(1, int(rate * FRAME_S))
    levels = []
    for at in range(0, len(samples) - size + 1, size):
        part = samples[at:at + size]
        mean = sum(part) / size
        levels.append(10 * math.log10(max(1.0, sum(x * x for x in part) / size - mean * mean)))
    if len(levels) < SPEECH_FRAMES:
        return False
    floor = sorted(levels)[len(levels) // 10]
    return sum(x >= floor + RISE_DB for x in levels) >= SPEECH_FRAMES
