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

`.github/workflows/desktop-release.yml` builds them on a `v*` tag or by hand: it runs the offline
tests, freezes the backend with PyInstaller into `secretary-backend`, ships it via `bundle.externalBin`
and uploads unsigned `.exe`/`.msi` (Windows) and `.dmg` (macOS) as workflow artifacts.

An installed app keeps its data in the per-user app data folder (`data/`, and `.env` if you add one):

- Windows: `%APPDATA%\app.campus-secretary.desktop\`
- macOS: `~/Library/Application Support/app.campus-secretary.desktop/`

The finance vault key is device-bound (DPAPI on Windows, the login Keychain on macOS). If it is lost,
delete `finance.db` and re-import the statements from `vault_drop/`.

**Unsigned student preview build.** The installers are not code-signed or notarised. On Windows,
SmartScreen shows "Windows protected your PC": choose *More info → Run anyway*. On macOS, Gatekeeper
blocks the first open: right-click the app → *Open*, or allow it in *System Settings → Privacy &
Security*.

Not done yet: a single-instance guard (two copies would run two backends on one database), auto-update.
