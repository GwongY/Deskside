# Campus Secretary desktop app (Tauri v2, Windows + macOS)

A thin native shell: it starts the local Python workspace on `127.0.0.1` (port 8765, or a free port
if that is taken), waits for `/health`, then shows `http://127.0.0.1:<port>/` in the window. The close
button hides to the tray / menu bar; **Quit** in the tray (or Cmd+Q) stops the Python process.

## One-time setup

Install Rust (`rustup`) and the Tauri CLI, then make the icons from the committed source image:

```powershell
cargo install tauri-cli --version "^2" --locked
cd desktop
cargo tauri icon app-icon.png
```

## Run from the repository (dev)

The app finds the repo (`secretary/` next to it, or `SECRETARY_PROJECT_ROOT`) and starts
`.venv\Scripts\pythonw.exe -m secretary dashboard` (`.venv/bin/python` on macOS). Data stays in the
repo's `data/` folder, exactly as with the CLI.

```powershell
cd desktop
cargo tauri dev
```

## Installers

One script builds the installer for the system it runs on: `scripts/build_installer.py` freezes the backend with
PyInstaller into `secretary-backend`, then makes a setup `.exe` (Windows) or a `.dmg` (Mac). A Mac installer can only be
built on a Mac. Use a fresh environment, so nothing extra is shipped:

```powershell
uv venv --python 3.12 build\venv
uv pip install --python build\venv\Scripts\python.exe ".[vault,outlook]" pyinstaller
build\venv\Scripts\python scripts\build_installer.py
```

The result is in `desktop/src-tauri/target/release/bundle/` (about 140 MB; the AI is downloaded later by the setup guide).
`.github/workflows/desktop-release.yml` runs the offline tests and the same script on Windows and Mac, on a `v*` tag or by
hand, and keeps the unsigned installers as workflow artifacts.

The Windows setup needs no administrator rights. An update or uninstall first closes the background bot.

An installed app keeps its data in the per-user app data folder (`data/`, and `.env` if you add one):

- Windows: `%APPDATA%\app.campus-secretary.desktop\`
- macOS: `~/Library/Application Support/app.campus-secretary.desktop/`

The finance vault key is device-bound (DPAPI on Windows, the login Keychain on macOS). If it is lost,
delete `finance.db` and re-import the statements from `vault_drop/`.

**Unsigned student preview build.** The installers are not code-signed or notarised. On Windows,
SmartScreen shows "Windows protected your PC": choose *More info → Run anyway*. On macOS, Gatekeeper
blocks the first open: right-click the app → *Open*, or allow it in *System Settings → Privacy &
Security*.

Opening the app twice shows the window that is already open. Not done yet: auto-update, code signing.

**Licence:** the installer contains PyMuPDF (AGPL-3.0). Anyone who gets the installer must also be able to get the app's
source code.
