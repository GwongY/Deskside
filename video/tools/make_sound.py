"""Makes every sound effect and the music bed from plain maths (numpy). Nothing is sampled or downloaded.

    python tools/make_sound.py        # writes public/sfx/*.mp3 (needs numpy and ffmpeg)
"""
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

R = 48000
OUT = Path(__file__).resolve().parents[1] / "public" / "sfx"
rng = np.random.default_rng(1022)
T = lambda d: np.arange(int(d * R)) / R  # noqa: E731
st = lambda n: 440 * 2 ** ((n - 69) / 12)  # noqa: E731  (midi note to Hz)


def env(d, a=0.005, k=6.0):
    t = T(d)
    return np.minimum(t / a, 1) * np.exp(-k * t / d)


def tone(f, d, k=6.0, a=0.005, h=(1, .3, .12)):
    t = T(d)
    return sum(g * np.sin(2 * np.pi * f * (i + 1) * t) for i, g in enumerate(h)) * env(d, a, k)


def noise(d, lo, hi, lo2=None, hi2=None):
    """Noise whose band glides from lo-hi to lo2-hi2."""
    n = int(d * R)
    x, size, hop = rng.standard_normal(n + 4096), 2048, 512
    out, w = np.zeros(n + 8192), np.hanning(size)
    fr = np.fft.rfftfreq(size, 1 / R)
    for i in range(0, n, hop):
        p = i / n
        a, b = lo + ((lo2 or lo) - lo) * p, hi + ((hi2 or hi) - hi) * p
        m = 1 / (1 + (a / np.maximum(fr, 1)) ** 6) / (1 + (fr / b) ** 6)
        out[i:i + size] += np.fft.irfft(np.fft.rfft(x[i:i + size] * w) * m, size) * w
    return out[:n]


def sweep(f0, f1, d, k=3.0, a=0.01):
    t = T(d)
    f = f0 * (f1 / f0) ** (t / d)
    return np.sin(2 * np.pi * np.cumsum(f) / R) * env(d, a, k)


def mix(*parts, d=None):
    """(signal, start, gain) -> one signal"""
    n = int((d or max(s + len(x) / R for x, s, _ in parts)) * R)
    o = np.zeros(n)
    for x, s, g in parts:
        i = int(s * R)
        o[i:i + len(x)] += x[:n - i] * g
    return o


def room(x, d=0.9, wet=.25):
    """A soft stereo room, so that nothing sounds dry."""
    t = T(d)
    o = []
    for _ in range(2):
        ir = rng.standard_normal(len(t)) * np.exp(-7 * t / d)
        ir = np.convolve(ir, np.ones(6) / 6, "same")
        n = len(x) + len(ir)
        y = np.fft.irfft(np.fft.rfft(x, n) * np.fft.rfft(ir, n), n)
        y /= np.abs(y).max() + 1e-9
        o.append(np.pad(x, (0, len(ir))) + wet * y * np.abs(x).max())
    return np.stack(o, 1)


def save(name, x, peak=.8, kbps=160):
    if x.ndim == 1:
        x = room(x)
    x = x / (np.abs(x).max() + 1e-9) * peak
    f = OUT / f"{name}.wav"
    with wave.open(str(f), "wb") as w:
        w.setnchannels(2), w.setsampwidth(2), w.setframerate(R)
        w.writeframes((x * 32767).astype("<i2").tobytes())
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", f, "-b:a", f"{kbps}k", f.with_suffix(".mp3")], check=True)
    f.unlink()


def swell(d, p=.6):
    t = np.linspace(0, 1, int(d * R))
    return np.where(t < p, (t / p) ** 2.2, np.exp(-5 * (t - p) / (1 - p)))


def effects():
    click = mix((noise(.02, 1800, 9000) * env(.02, .001, 7), 0, 1), (tone(1900, .03, 9), 0, .4))
    save("tick", mix((tone(2100, .07, 9), 0, .8), (click, 0, .6)), .55)
    save("click", mix((click, 0, 1), (click, .07, .5)), .6)
    save("pop", mix((sweep(300, 760, .12, 5), 0, 1), (click, 0, .25)), .6)
    save("ping", mix((tone(st(88), .7, 7), 0, 1), (tone(st(95), .6, 7), .05, .4)), .5)
    save("chime", mix((tone(st(76), 1.1, 6), 0, 1), (tone(st(83), 1.1, 6), .09, .8), (tone(st(88), 1.2, 6), .18, .6)), .5)
    save("amber", mix((tone(st(69), .8, 6), 0, 1), (tone(st(66), 1.0, 6), .2, 1)), .6)
    save("whoosh", noise(.75, 250, 1500, 900, 6500) * swell(.75), .6)
    save("whip", noise(.42, 500, 3500, 1800, 11000) * swell(.42, .5), .65)
    save("riser", mix((noise(1.9, 200, 900, 1500, 9000) * np.linspace(0, 1, int(1.9 * R)) ** 2, 0, 1),
                      (sweep(90, 420, 1.9, 0) * np.linspace(0, 1, int(1.9 * R)) ** 2, 0, .35)), .55)
    save("vacuum", mix((noise(1.7, 2500, 9000, 150, 900) * swell(1.7, .85), 0, 1), (sweep(600, 70, 1.7, .5) * swell(1.7, .85), 0, .3)), .6)
    save("laser", mix((sweep(3200, 160, .32, 3, .001), 0, .9), (noise(.3, 2000, 12000) * env(.3, .001, 6), 0, .7), (sweep(110, 38, .5, 4), .02, 1)), .75)
    save("bloom", mix(*[(tone(st(n), 2.6, 3.4, .35, (1, .25, .08)), i * .05, .6) for i, n in enumerate((52, 59, 64, 68, 71))]), .5)
    save("shimmer", mix(*[(tone(st(n), .8, 7), i * .045, .5) for i, n in enumerate((83, 88, 90, 95, 100))]), .4)
    save("lock", mix((click, 0, 1), (tone(190, .16, 8), .015, 1), (tone(st(83), .5, 8), .06, .35)), .7)
    save("snap", mix((click, 0, 1), (tone(420, .09, 9), 0, .6)), .6)
    save("bounce", mix((sweep(620, 190, .2, 4), 0, 1), (noise(.1, 300, 2400) * env(.1), 0, .5)), .65)
    save("type", mix(*[(click * (0.6 + .4 * rng.random()), i * .085 + rng.random() * .03, 1) for i in range(9)]), .4)
    save("scan", mix((noise(1.1, 1500, 2600, 3500, 6500) * swell(1.1, .5), 0, .6), (sweep(700, 1700, 1.1, 1, .2), 0, .25)), .45)
    save("data", mix(*[(tone(st(n), .12, 7), i * .07, .7) for i, n in enumerate((76, 83, 79, 88, 83, 91))]), .4)
    save("keycap", mix((noise(.05, 700, 4200) * env(.05, .001, 6), 0, 1), (tone(140, .08, 8), 0, .9), (click, .075, .5)), .75)
    save("thump", mix((sweep(150, 46, .4, 4), 0, 1), (click, 0, .2)), .75)
    save("thud", mix((sweep(130, 32, .8, 4, .002), 0, 1), (noise(.14, 200, 2600) * env(.14, .001, 6), 0, .8), (tone(240, .3, 8), .02, .35)), .9)
    save("hum", mix((tone(st(40), 2.2, 2.4, .5, (1, .5, .3, .15)), 0, 1), (tone(st(52), 2.2, 2.4, .6), 0, .4)), .4)
    save("alert", mix((tone(st(81), .16, 4), 0, 1), (tone(st(76), .3, 5), .15, 1)), .55)
    save("glitch", mix(*[(noise(.03, 800 + 900 * i, 9000) * env(.03, .001, 3), i * .035, 1) for i in range(5)], (sweep(900, 90, .2, 2), 0, .5)), .55)
    save("impact", mix((sweep(120, 28, 1.3, 4, .002), 0, 1.1), (noise(.3, 300, 5000, 100, 900) * env(.3, .001, 6), 0, .8), (tone(st(64), 1.3, 5), .02, .2)), .9)
    save("tones", mix(*[(tone(st(n), .5, 7), i * .13, .7) for i, n in enumerate((64, 68, 71, 76, 83))]), .5)
    save("bass", mix((sweep(95, 30, 1.9, 3, .01), 0, 1)), .85)
    save("marimba", mix(*[(tone(st(n), .5, 9, .002, (1, 0, 0, .35)), i * .18, .8) for i, n in enumerate((64, 68, 71, 76))]), .6)
    save("final", mix(*[(tone(st(n), 5.5, 3.6, .08, (1, .3, .12, .05)), i * .07, .6) for i, n in enumerate((40, 52, 59, 64, 68, 71, 76))]), .6)


def music():
    """16 bars at 96 BPM in E major, 40 s, seamless. Two layers that always stay in step."""
    beat = 60 / 96
    n = int(16 * 4 * beat * R)
    calm, drive = np.zeros((n, 2)), np.zeros((n, 2))

    def put(b, x, at, g, pan=.5):
        i = np.arange(int(at * R), int(at * R) + len(x)) % n
        b[i, 0] += x * g * np.cos(pan * np.pi / 2)
        b[i, 1] += x * g * np.sin(pan * np.pi / 2)

    chords = [(40, 64, 68, 71, 75), (37, 64, 68, 71, 76), (45, 64, 69, 73, 76), (47, 63, 66, 71, 76)]
    for bar in range(16):
        c, t0 = chords[(bar // 2) % 4], bar * 4 * beat
        if bar % 2 == 0:
            d = 8 * beat + 1.2
            t = T(d)
            a = np.minimum(t / 1.0, 1) * np.minimum((d - t) / 1.2, 1)
            for i, m in enumerate(c[1:]):
                for det, pan in ((-.06, .15), (.06, .85)):
                    put(calm, np.sin(2 * np.pi * st(m - 12 + det) * t + .6 * np.sin(2 * np.pi * st(m - 12) * t)) * a, t0, .05, pan)
            put(calm, np.sin(2 * np.pi * st(c[0] - 0) * t) * a, t0, .12)
        for s in range(16):  # soft plucks
            if (s * 5 + bar) % 8 in (0, 3, 5):
                m = c[1 + (s * 3 + bar) % 4] + (12 if s % 4 == 3 else 0)
                put(calm, tone(st(m), .9, 8, .003, (1, .2, .05)), t0 + s * beat / 4, .05, .25 + .5 * ((s * 7) % 5) / 4)
        for q in range(4):
            put(drive, sweep(120, 44, .28, 5, .002), t0 + q * beat, .30)
            put(drive, tone(st(c[0]), .3, 5, .004, (1, .5, .2)), t0 + (q + .5) * beat, .13)
            for h in (.5, .75) if q % 2 else (.5,):
                put(drive, noise(.05, 7000, 14000) * env(.05, .001, 7), t0 + (q + h) * beat, .05, .6)
        for q in (1, 3):
            put(drive, noise(.13, 1200, 6500) * env(.13, .001, 7), t0 + q * beat, .07)
    wet = lambda x: np.stack([x[:, k] + .25 * np.roll(x[:, 1 - k], int(beat * .75 * R)) for k in (0, 1)], 1)  # noqa: E731
    save("music_calm", wet(calm), .7, 192)
    save("music_drive", wet(drive), .7, 192)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    effects()
    music()
    print(len(list(OUT.glob("*.mp3"))), "sounds in", OUT, file=sys.stderr)
