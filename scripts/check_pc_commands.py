"""Checks secretary.pc on real Windows without the model. Prints counts and times only, never a file name of the owner."""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from secretary.pc import change, look, places, typed

def timed(label, fn):
    t = time.perf_counter()
    try:
        out = fn()
    except Exception as exc:
        out = f"FAILED {type(exc).__name__}: {exc}"
    print(f"{label}: {out}  [{time.perf_counter() - t:.1f}s]", flush=True)

timed("folders found", lambda: {k: bool(places.known(k) and places.known(k).is_dir()) for k in places.KNOWN})
timed("drives", lambda: [(d, round(f / 2**30), round(t / 2**30)) for d, f, t in look.disk_space()])
def count(root, seconds=20):
    stop = places.Stop(seconds)
    return sum(1 for _ in places.walk(root, stop)), "early" if stop.early else "all seen"
for root in [places.home(), Path(places.home().anchor)]:
    timed("files to look at", lambda: count(root))
timed("find a pdf", lambda: (lambda r: (len(r[0]), "early" if r[1] else "all seen"))(look.find([], kind="pdf")))
timed("find by name", lambda: (lambda r: (len(r[0]), "early" if r[1] else "all seen"))(look.find(["zzqqnothing"])))
timed("biggest in Downloads", lambda: (lambda r: (len(r[0]), len(r[1]), "early" if r[2] else "all seen"))(look.biggest(places.known("downloads"))))
timed("biggest at home", lambda: (lambda r: (len(r[0]), len(r[1]), "early" if r[2] else "all seen"))(look.biggest()))
timed("biggest on C", lambda: (lambda r: (len(r[0]), len(r[1]), "early" if r[2] else "all seen"))(look.biggest(Path(places.home().anchor))))
timed("list Downloads", lambda: look.list_folder(places.known("downloads"))[1])
timed("programs", lambda: len(look.programs()))
timed("top program is big", lambda: look.programs()[0][1] > 10_000_000)
timed("pc facts", lambda: look.pc_facts())
timed("network", lambda: (look.network()[0], len(look.network()[1])))
for line in ("ipconfig", "hostname", "whoami", "getmac", "netstat -an", "driverquery", "nvidia-smi", "tasklist", "systeminfo", "ping 127.0.0.1", "nslookup localhost"):
    timed(line, lambda: f"{len(typed.run(line).splitlines())} lines")
timed("ipconfig is readable", lambda: "\ufffd" not in typed.run("ipconfig"))
with tempfile.TemporaryDirectory(dir=places.known("documents"), prefix="secretary-check-") as tmp:
    tmp = Path(tmp).resolve()
    (tmp / "a.txt").write_text("hello")
    def do(action, **kw):
        change.execute(change.plan(action, **kw)); return "ok"
    timed("new folder", lambda: do("new_folder", folder=tmp, name="Tax"))
    timed("rename", lambda: do("rename", source=tmp / "a.txt", name="b"))
    timed("rename, letters only", lambda: do("rename", source=tmp / "b.txt", name="B"))
    timed("move", lambda: do("move", source=tmp / "B.txt", folder=tmp / "Tax"))
    timed("copy", lambda: do("copy", source=tmp / "Tax/B.txt", folder=tmp))
    timed("result", lambda: sorted(p.relative_to(tmp).as_posix() for p in tmp.rglob("*")))
    timed("taken name refused", lambda: do("copy", source=tmp / "Tax/B.txt", folder=tmp))
    with open(tmp / "B.txt") as held:
        timed("open file", lambda: do("rename", source=tmp / "B.txt", name="C"))
