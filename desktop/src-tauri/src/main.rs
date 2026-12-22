// Campus Secretary desktop shell: starts the local Python workspace on 127.0.0.1 and shows it.
// The page is served by the backend (same origin), so LoopbackGuard, CSP and WebSockets behave
// exactly as in a browser. The workspace page gets no Tauri IPC (remote content, see capabilities).
// GUI subsystem in every build: a console-subsystem exe makes Windows open a terminal window next to the
// app (the template only did this for release builds). Backend errors are shown on the boot page instead.
#![windows_subsystem = "windows"]

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, RunEvent, Url, WindowEvent};

const DEFAULT_PORT: u16 = 8765;
const STARTUP_TIMEOUT_S: u64 = 120; // a one-file frozen backend unpacks itself on first start
const STDERR_TAIL_BYTES: usize = 8 * 1024;
#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

struct BackendState {
    child: Mutex<Option<Child>>,
    port: Mutex<u16>,
    // Last few KB of the backend's stderr. The pipe is drained continuously: an unread pipe fills
    // up (~64 KB) and would then block the Python process on its next log line.
    stderr_tail: Arc<Mutex<String>>,
}

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

fn pick_loopback_port() -> Result<u16, String> {
    if let Ok(listener) = TcpListener::bind(("127.0.0.1", DEFAULT_PORT)) {
        drop(listener);
        return Ok(DEFAULT_PORT);
    }
    let listener = TcpListener::bind(("127.0.0.1", 0))
        .map_err(|e| format!("Failed to bind a local port on 127.0.0.1: {e}"))?;
    let port = listener
        .local_addr()
        .map_err(|e| format!("Failed to read the assigned port: {e}"))?
        .port();
    drop(listener);
    Ok(port)
}

/// Dev mode only: the repository that holds `secretary/` and `.venv`.
fn locate_project_root() -> PathBuf {
    if let Ok(env_root) = std::env::var("SECRETARY_PROJECT_ROOT") {
        let p = PathBuf::from(env_root);
        if p.is_dir() {
            return p;
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        for candidate in [cwd.clone(), cwd.join(".."), cwd.join("../..")] {
            if candidate.join("secretary").is_dir() {
                return candidate.canonicalize().unwrap_or(candidate);
            }
        }
    }
    std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

/// Installed builds: the frozen backend shipped via `bundle.externalBin` sits next to this exe
/// (Contents/MacOS on macOS).
fn find_bundled_backend() -> Option<PathBuf> {
    let bin_name = if cfg!(target_os = "windows") {
        "secretary-backend.exe"
    } else {
        "secretary-backend"
    };
    let exe = std::env::current_exe().ok()?;
    let p = exe.parent()?.join(bin_name);
    p.is_file().then_some(p)
}

fn resolve_python(project_root: &Path) -> PathBuf {
    if let Ok(custom) = std::env::var("SECRETARY_PYTHON") {
        if !custom.is_empty() {
            return PathBuf::from(custom);
        }
    }
    #[cfg(target_os = "windows")]
    let candidates = [".venv\\Scripts\\pythonw.exe", ".venv\\Scripts\\python.exe"];
    #[cfg(not(target_os = "windows"))]
    let candidates = [".venv/bin/python", ".venv/bin/python3"];
    for rel in candidates {
        let p = project_root.join(rel);
        if p.is_file() {
            return p;
        }
    }
    PathBuf::from(if cfg!(target_os = "windows") { "python" } else { "python3" })
}

fn spawn_backend(app: &AppHandle, port: u16) -> Result<Child, String> {
    let port_str = port.to_string();
    let mut cmd = if let Some(bin) = find_bundled_backend() {
        // An installed app starts in "/" (macOS) or Program Files (Windows): neither is writable,
        // so the backend works in the per-user app data folder (data/, .env live there).
        let data_dir = app
            .path()
            .app_data_dir()
            .map_err(|e| format!("No app data folder: {e}"))?;
        std::fs::create_dir_all(&data_dir)
            .map_err(|e| format!("Cannot create {}: {e}", data_dir.display()))?;
        let mut c = Command::new(bin);
        c.current_dir(&data_dir)
            .args(["dashboard", "--host", "127.0.0.1", "--port", &port_str]);
        c
    } else {
        let root = locate_project_root();
        let mut c = Command::new(resolve_python(&root));
        c.current_dir(&root).args([
            "-m", "secretary", "dashboard", "--host", "127.0.0.1", "--port", &port_str,
        ]);
        c
    };

    cmd.stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::piped());

    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    cmd.spawn()
        .map_err(|e| format!("Failed to start the local backend: {e}"))
}

fn drain_stderr(child: &mut Child, tail: Arc<Mutex<String>>) {
    let Some(mut stderr) = child.stderr.take() else {
        return;
    };
    std::thread::spawn(move || {
        let mut chunk = [0u8; 4096];
        loop {
            match stderr.read(&mut chunk) {
                Ok(0) | Err(_) => break,
                Ok(n) => {
                    let mut buf = lock(&tail);
                    buf.push_str(&String::from_utf8_lossy(&chunk[..n]));
                    if buf.len() > STDERR_TAIL_BYTES {
                        let mut cut = buf.len() - STDERR_TAIL_BYTES;
                        while !buf.is_char_boundary(cut) {
                            cut += 1;
                        }
                        buf.drain(..cut);
                    }
                }
            }
        }
    });
}

fn health_ok(port: u16) -> bool {
    let addr: SocketAddr = ([127, 0, 0, 1], port).into();
    let Ok(mut stream) = TcpStream::connect_timeout(&addr, Duration::from_millis(250)) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(400)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(400)));
    let req = format!("GET /health HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n");
    if stream.write_all(req.as_bytes()).is_err() {
        return false;
    }
    let mut resp = String::new();
    let _ = stream.read_to_string(&mut resp);
    resp.starts_with("HTTP/1.1 200")
        && (resp.contains("\"status\":\"ok\"") || resp.contains("\"status\": \"ok\""))
}

fn stop_backend(state: &BackendState) {
    let Some(mut child) = lock(&state.child).take() else {
        return;
    };

    #[cfg(unix)]
    {
        // SIGTERM lets uvicorn shut down cleanly; a PyInstaller one-file parent forwards it.
        let _ = Command::new("kill").args(["-TERM", &child.id().to_string()]).status();
        let deadline = Instant::now() + Duration::from_millis(2000);
        while Instant::now() < deadline {
            if let Ok(Some(_)) = child.try_wait() {
                return;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
    }

    #[cfg(target_os = "windows")]
    {
        // Kill the whole tree: a one-file frozen backend is a launcher plus a child Python process,
        // and killing only the launcher would leave the server running on the port.
        use std::os::windows::process::CommandExt;
        let _ = Command::new("taskkill")
            .args(["/PID", &child.id().to_string(), "/T", "/F"])
            .creation_flags(CREATE_NO_WINDOW)
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }

    let _ = child.kill();
    let _ = child.wait();
}

fn show_main_window(app: &AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.unminimize();
        let _ = win.show();
        let _ = win.set_focus();
    }
}

fn workspace_url(port: u16) -> Option<Url> {
    Url::parse(&format!("http://127.0.0.1:{port}/")).ok()
}

fn report_boot_error(app: &AppHandle, msg: &str) {
    let Some(win) = app.get_webview_window("main") else {
        return;
    };
    let Ok(escaped) = serde_json::to_string(msg) else {
        return;
    };
    // Also stored on window: if the boot page has not finished loading, it shows it on load.
    let js = format!("window.__bootError={escaped};window.__showBootError&&window.__showBootError({escaped});");
    let _ = win.eval(&js);
    let retry = win.clone();
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_millis(800));
        let _ = retry.eval(&js);
    });
}

#[cfg(target_os = "macos")]
fn macos_app_menu<R: tauri::Runtime>(handle: &AppHandle<R>) -> tauri::Result<Menu<R>> {
    // WKWebView needs an Edit menu for Cmd+C / Cmd+V / Cmd+A to work in the chat box.
    use tauri::menu::{PredefinedMenuItem, Submenu};
    let app_menu = Submenu::with_items(
        handle,
        "Campus Secretary",
        true,
        &[
            &PredefinedMenuItem::about(handle, None, None)?,
            &PredefinedMenuItem::separator(handle)?,
            &PredefinedMenuItem::hide(handle, None)?,
            &PredefinedMenuItem::hide_others(handle, None)?,
            &PredefinedMenuItem::show_all(handle, None)?,
            &PredefinedMenuItem::separator(handle)?,
            &PredefinedMenuItem::quit(handle, None)?,
        ],
    )?;
    let edit_menu = Submenu::with_items(
        handle,
        "Edit",
        true,
        &[
            &PredefinedMenuItem::undo(handle, None)?,
            &PredefinedMenuItem::redo(handle, None)?,
            &PredefinedMenuItem::separator(handle)?,
            &PredefinedMenuItem::cut(handle, None)?,
            &PredefinedMenuItem::copy(handle, None)?,
            &PredefinedMenuItem::paste(handle, None)?,
            &PredefinedMenuItem::select_all(handle, None)?,
        ],
    )?;
    let window_menu = Submenu::with_items(
        handle,
        "Window",
        true,
        &[
            &PredefinedMenuItem::minimize(handle, None)?,
            &PredefinedMenuItem::close_window(handle, None)?,
        ],
    )?;
    Menu::with_items(handle, &[&app_menu, &edit_menu, &window_menu])
}

fn build_tray(app: &tauri::App) -> tauri::Result<()> {
    let open_item = MenuItem::with_id(app, "open", "Open Campus Secretary", true, None::<&str>)?;
    let reload_item = MenuItem::with_id(app, "reload", "Reload Workspace", true, None::<&str>)?;
    let quit_item = MenuItem::with_id(app, "quit", "Quit Campus Secretary", true, None::<&str>)?;
    let tray_menu = Menu::with_items(app, &[&open_item, &reload_item, &quit_item])?;

    let mut builder = TrayIconBuilder::with_id("main-tray")
        .tooltip("Campus Secretary (local only)")
        .menu(&tray_menu)
        .on_menu_event(|app, event| match event.id().as_ref() {
            "open" => show_main_window(app),
            "reload" => {
                if let Some(state) = app.try_state::<Arc<BackendState>>() {
                    let port = *lock(&state.port);
                    if let (Some(win), Some(url)) = (app.get_webview_window("main"), workspace_url(port)) {
                        let _ = win.navigate(url);
                        show_main_window(app);
                    }
                }
            }
            "quit" => app.exit(0),
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            // Windows: left click opens the window, right click shows the menu.
            // macOS: a click on a menu-bar item shows its menu (the platform convention).
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                if cfg!(not(target_os = "macos")) {
                    show_main_window(tray.app_handle());
                }
            }
        });

    #[cfg(not(target_os = "macos"))]
    {
        builder = builder.show_menu_on_left_click(false);
    }

    if let Some(icon) = app.default_window_icon().cloned() {
        builder = builder.icon(icon);
        #[cfg(target_os = "macos")]
        {
            builder = builder.icon_as_template(true);
        }
    }

    builder.build(app)?;
    Ok(())
}

fn start_backend(handle: AppHandle, state: Arc<BackendState>) {
    let port = match pick_loopback_port() {
        Ok(p) => p,
        Err(e) => return report_boot_error(&handle, &e),
    };
    *lock(&state.port) = port;

    let mut child = match spawn_backend(&handle, port) {
        Ok(c) => c,
        Err(e) => return report_boot_error(&handle, &e),
    };
    drain_stderr(&mut child, Arc::clone(&state.stderr_tail));
    *lock(&state.child) = Some(child);

    let deadline = Instant::now() + Duration::from_secs(STARTUP_TIMEOUT_S);
    while Instant::now() < deadline {
        if health_ok(port) {
            if let (Some(win), Some(url)) = (handle.get_webview_window("main"), workspace_url(port)) {
                let _ = win.navigate(url);
            }
            return;
        }
        // Report an early crash (missing .venv, import error) instead of waiting for the timeout.
        let exited = {
            let mut guard = lock(&state.child);
            match guard.as_mut().map(|c| c.try_wait()) {
                Some(Ok(Some(status))) => {
                    *guard = None;
                    Some(status)
                }
                _ => None,
            }
        };
        if let Some(status) = exited {
            std::thread::sleep(Duration::from_millis(300)); // let the drain thread catch the last lines
            let tail = lock(&state.stderr_tail).trim().to_string();
            return report_boot_error(&handle, &format!("The backend exited early ({status}).\n{tail}"));
        }
        std::thread::sleep(Duration::from_millis(120));
    }
    report_boot_error(&handle, &format!("Timed out waiting for http://127.0.0.1:{port}/health"));
}

fn main() {
    let backend_state = Arc::new(BackendState {
        child: Mutex::new(None),
        port: Mutex::new(DEFAULT_PORT),
        stderr_tail: Arc::new(Mutex::new(String::new())),
    });

    // First plugin: opening the app again (it may be hidden in the tray) shows the window that is already running,
    // so there is never a second backend on the same database.
    let builder = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| show_main_window(app)))
        .manage(Arc::clone(&backend_state));
    #[cfg(target_os = "macos")]
    let builder = builder.menu(|handle| macos_app_menu(handle));

    let app = builder
        .setup(|app| {
            build_tray(app)?;
            let handle = app.handle().clone();
            let state = Arc::clone(app.state::<Arc<BackendState>>().inner());
            std::thread::spawn(move || start_backend(handle, state));
            Ok(())
        })
        .on_window_event(|window, event| {
            // The close button hides to the tray / menu bar; Quit (tray, Cmd+Q) exits and stops Python.
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = window.hide();
            }
        })
        .build(tauri::generate_context!())
        .expect("failed to build the Campus Secretary desktop app");

    let exit_state = Arc::clone(&backend_state);
    app.run(move |app_handle, event| match event {
        #[cfg(target_os = "macos")]
        RunEvent::Reopen { has_visible_windows, .. } => {
            if !has_visible_windows {
                show_main_window(app_handle);
            }
        }
        RunEvent::Exit => stop_backend(&exit_state),
        _ => {
            let _ = app_handle;
        }
    });
}
