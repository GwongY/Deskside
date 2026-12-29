"""Offline regression measurements for the desktop harness. Run with python -m eval.cu_harness.

The app advances one frame per read. The clock counts requested sleeps. No Windows, GPU,
network or inference time is involved. Do not use these numbers as end-to-end latency.
"""
from __future__ import annotations

import statistics
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from secretary.agent_loop import runner, tools
from secretary.collectors.desktop import surface
from secretary.collectors.desktop.policy import DesktopControl
from tests.test_ai_chat_send import ChatApp, Reads, go


class Clock:
    seconds = 0.0

    def monotonic(self) -> float:
        return self.seconds

    def sleep(self, delay: float) -> None:
        self.seconds += delay


class StreamingChat(ChatApp):
    reads = 0

    def observe_window(self, window_id):
        self.reads += 1
        self.near = str(self.reads) if self.answering and self.text else ""
        return super().observe_window(window_id)


def measure_send(frames: int) -> None:
    clock = Clock()
    with tempfile.TemporaryDirectory() as folder, patch.object(runner, "time", clock), patch.object(surface, "time", clock):
        app = StreamingChat(Path(folder), answering=frames)
        llm = Reads("to gemini: hi", busy_states=["busy"] * 50)
        result, _ = go(Path(folder), app, "send hi to gemini", llm)
        print(f"[Simulated] {frames} busy frames, {app.reads} window reads, {len(llm.asked)} model calls, "
              f"{clock.seconds:.2f} s requested sleep, {len(app.sent)} sends, {result.status}")
        if result.status != "done" or app.sent != ["hi"]:
            raise RuntimeError("Expected one exact message")


def measure_ranking() -> None:
    controls = [DesktopControl(1, "edit", "Message")]
    for i in range(1, 200):
        controls.append(DesktopControl(i + 1, "button", "More options"))
        controls.append(DesktopControl(i + 200, "text", f"Old message {i}"))
    samples = []
    for _ in range(12):
        start = time.process_time()
        shown = tools._worth_listing(controls, "AI Chat", "send hi to the app")
        samples.append(time.process_time() - start)
        if controls[0] not in shown:
            raise RuntimeError("The editor was lost")
    print(f"[Simulated] {len(controls)} controls, median {statistics.median(samples) * 1000:.2f} ms CPU per ranking")


if __name__ == "__main__":
    measure_send(0)
    measure_send(25)
    measure_ranking()
