"""Build the installer for the system this runs on: a Windows setup .exe, or a macOS .dmg (on a Mac only).

    python scripts/build_installer.py              # needs Rust, tauri-cli, and PyInstaller in this Python
    python scripts/build_installer.py --backend    # only the frozen backend

The Python that runs this must have the app installed with its extras, and nothing it should not ship: use a fresh
environment (docs: desktop/README.md). CI uses the same script, so a local build and a CI build are made the same way.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TAURI = ROOT / "desktop" / "src-tauri"
WORK = ROOT / "build" / "installer"
EXE = ".exe" if sys.platform == "win32" else ""


def run(args: list[str], cwd: Path = ROOT, **kw) -> None:
    print("+", " ".join(args[:6]), "..." if len(args) > 6 else "", flush=True)
    subprocess.run(args, cwd=cwd, check=True, **kw)


def triple() -> str:
    out = subprocess.run(["rustc", "-vV"], capture_output=True, text=True, check=True).stdout
    return next(line.split(": ", 1)[1] for line in out.splitlines() if line.startswith("host: "))


def data(rel: str) -> list[str]:
    """One file or folder of the repository, at the same place inside the frozen app."""
    dest = rel if (ROOT / rel).is_dir() else str(Path(rel).parent)
    return ["--add-data", f"{ROOT / rel}{os.pathsep}{dest}"]


def backend() -> Path:
    args = [sys.executable, "-m", "PyInstaller", "--onefile", "--noconfirm", "--name", "secretary-backend",
            "--distpath", str(WORK / "dist"), "--workpath", str(WORK / "work"), "--specpath", str(WORK),
            "--paths", str(ROOT)]
    # Each file here is public source; .env, data/, recon/ and real mail are never added.
    for rel in ("secretary/dashboard/static", "secretary/dashboard/test_attack_mail.txt", "pyproject.toml",
                "scripts/seed_sim_workstation.py"):
        args += data(rel)
    for mod in ("uvicorn.logging", "uvicorn.loops.auto", "uvicorn.protocols.http.auto",
                "uvicorn.protocols.websockets.auto", "uvicorn.lifespan.on", "websockets"):
        args += ["--hidden-import", mod]
    args += ["--collect-submodules", "secretary", "--collect-submodules", "holidays", "--collect-data", "tzdata",
             "--collect-all", "ag_ui", "--collect-submodules", "imap_tools"]
    if sys.platform == "win32":
        # No console: the background bot would otherwise open a black window.
        args += ["--noconsole", "--disable-windowed-traceback", "--hidden-import", "win32com.client",
                 "--collect-submodules", "windows_toasts", "--collect-submodules", "winrt"]
        icon = TAURI / "icons" / "icon.ico"
        if icon.is_file():
            args += ["--icon", str(icon)]
    run([*args, str(ROOT / "desktop" / "backend_entry.py")])
    target = TAURI / "binaries" / f"secretary-backend-{triple()}{EXE}"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(WORK / "dist" / f"secretary-backend{EXE}", target)
    run([str(target), "--help"], stdout=subprocess.DEVNULL, timeout=180)  # it unpacks itself and starts
    print(f"backend: {target} ({target.stat().st_size / 1e6:.0f} MB)")
    return target


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", action="store_true", help="only the frozen backend")
    ap.add_argument("--skip-backend", action="store_true", help="use the backend built before")
    args = ap.parse_args()
    if not (TAURI / "icons" / "icon.ico").is_file():
        run(["cargo", "tauri", "icon", "app-icon.png"], cwd=ROOT / "desktop")
    if not args.skip_backend:
        backend()
    if args.backend:
        return 0
    kind = "nsis" if sys.platform == "win32" else "dmg"
    run(["cargo", "tauri", "build", "--bundles", kind, "--config", "src-tauri/tauri.ci.bundle.json"],
        cwd=ROOT / "desktop")
    for f in sorted((TAURI / "target" / "release" / "bundle" / kind).glob("*.exe" if kind == "nsis" else "*.dmg")):
        print(f"installer: {f} ({f.stat().st_size / 1e6:.0f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
