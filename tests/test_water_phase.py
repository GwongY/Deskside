"""The water background must not race or shake after a tab switch (bug report, 20 Dec 2026).

Cause: the shader moved the water by uTime * (1 + 1.6 * energy). When energy eased from 0 to 1 (chat busy or
telemetry, as after switching tabs), the water jumped by 1.6 x every second since the page opened. The fix
adds the phase up frame by frame, with each step capped at 50 ms."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HTML = (Path(__file__).resolve().parents[1] / "secretary" / "dashboard" / "static" / "index.html").read_text("utf-8")


def test_shader_reads_an_accumulated_phase_not_time_times_speed():
    assert "float t = uPhase;" in HTML
    assert "uTime*(1. + 1.6*uEnergy)" not in HTML
    assert "phase = waterPhaseStep(phase, phaseT, now, api.energy)" in HTML


def _step_source() -> str:
    m = re.search(r"var WATER_MAX_STEP_MS = \d+;\nfunction waterPhaseStep\(.*?\n}\n", HTML, re.S)
    assert m, "waterPhaseStep not found"
    return m.group(0)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run the page's own function")
def test_phase_stays_smooth_through_energy_changes_and_hidden_tabs():
    script = _step_source() + r"""
var out = {};
// 10 minutes open at 60 fps and calm, then chat gets busy (energy eases to 1 over ~1.5 s)
var p = 40, t = null, now = 0, e = 0, steps = [];
for (var i = 0; i < 36000; i++) { now += 1000 / 60; p = waterPhaseStep(p, t, now, e); t = now; }
for (var j = 0; j < 90; j++) { var before = p; e += (1 - e) * .05; now += 1000 / 60;
  p = waterPhaseStep(p, t, now, e); t = now; steps.push(p - before); }
out.maxStepWhileEnergyRises = Math.max.apply(null, steps);
// the tab is hidden for 5 minutes, then shown again
var before2 = p; now += 300000; p = waterPhaseStep(p, t, now, e); t = now;
out.stepAfterHiddenTab = p - before2;
out.firstFrame = waterPhaseStep(40, null, 123456, 1);
console.log(JSON.stringify(out));
"""
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30, check=True)
    out = json.loads(res.stdout)
    # one frame at full energy moves the phase by 1/60 s x 2.6 at most: no jump, however long the page was open
    assert out["maxStepWhileEnergyRises"] <= 2.6 / 60 + 1e-9
    assert out["stepAfterHiddenTab"] <= 0.05 * 2.6 + 1e-9
    assert out["firstFrame"] == 40
