#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

//! PersonalGrowthOS desktop shell.
//!
//! Responsibilities (WorkBuddy ownership, contract projects/Project04-windows-desktop.md):
//!   * one instance only, focusing the existing window;
//!   * generate the per-launch secret and hand it to the frozen sidecar through the environment only;
//!   * spawn the frozen sidecar directly (no cmd/bat wrapper, so `pid == child.id()` stays meaningful);
//!   * parse the bounded ready handshake, ignoring non-JSON noise, and never forward raw sidecar text;
//!   * open the webview on the sidecar's exact loopback origin and lock navigation to it;
//!   * inject launch material into the main frame only, in memory, on every top-level document;
//!   * expose exactly one IPC command (`set_close_guard`) for the close-protection report,
//!     including a bounded description of the unfinished work the page is reporting;
//!   * keep the close decision discoverable (A4/U04): the FIRST close request already shows the
//!     full 「返回编辑 / 退出应用」choice — there is no hidden double-close gesture and no timer;
//!   * stop the sidecar gracefully, then kill only our own child.

mod dialogs;
mod sidecar;

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;

use tauri::webview::PageLoadEvent;
use tauri::{Manager, RunEvent, WebviewUrl, WebviewWindowBuilder, WindowEvent};

/// Close-protection state. Locked by default: a page that never reports (wrong origin, crashed
/// script, missing IPC) must not be able to close the window unnoticed.
struct GuardState {
    sequence: u64,
    locked: bool,
    /// Bounded description of unfinished work reported with the latest guard update (A4/U04),
    /// shown in the first-close dialog so the user knows what they are deciding about.
    detail: String,
}

impl Default for GuardState {
    fn default() -> Self {
        Self { sequence: 0, locked: true, detail: String::new() }
    }
}

#[derive(Default)]
struct CloseGuard {
    /// Sequence and lock live in one mutex so a stale report can never unlock a newer one.
    state: Mutex<GuardState>,
    /// Origin captured at startup so the command can re-check its caller without trusting the page.
    origin: Mutex<String>,
    /// Set when the sidecar exits while the app is running: keeps the guard locked.
    backend_dead: AtomicBool,
}

impl CloseGuard {
    fn mark_backend_dead(&self) {
        self.backend_dead.store(true, Ordering::SeqCst);
        if let Ok(mut state) = self.state.lock() {
            state.locked = true;
        }
    }
}

/// The one and only IPC command: the page reports whether unfinished work must block closing,
/// together with a bounded description of that unfinished work (A4/U04 close discoverability).
#[tauri::command]
fn set_close_guard(
    window: tauri::WebviewWindow,
    state: tauri::State<'_, CloseGuard>,
    sequence: u64,
    locked: bool,
    detail: Option<String>,
) -> Result<(), String> {
    if window.label() != "main" {
        return Err("close guard is only accepted from the main window".into());
    }
    let expected = state.origin.lock().map(|value| value.clone()).unwrap_or_default();
    let actual = window.url().ok().map(|url| origin_of(&url)).unwrap_or_default();
    if expected.is_empty() || actual != expected {
        return Err("close guard is only accepted from the app origin".into());
    }
    let mut guard = state.state.lock().map_err(|_| "close guard unavailable".to_string())?;
    if sequence <= guard.sequence {
        return Err("stale close guard report".into());
    }
    guard.sequence = sequence;
    // A dead backend always wins: the page may not report "unlocked" after the service stopped.
    guard.locked = locked || state.backend_dead.load(Ordering::SeqCst);
    guard.detail = dialogs::bounded_detail(detail.as_deref().unwrap_or_default());
    Ok(())
}

fn origin_of(url: &tauri::Url) -> String {
    match url.port() {
        Some(port) => format!("{}://{}:{}", url.scheme(), url.host_str().unwrap_or_default(), port),
        None => format!("{}://{}", url.scheme(), url.host_str().unwrap_or_default()),
    }
}

/// A fresh document starts locked again: the previous page's reports must not carry over.
fn reset_guard_for_new_document(window: &tauri::WebviewWindow) {
    if let Some(guard) = window.try_state::<CloseGuard>() {
        if let Ok(mut state) = guard.state.lock() {
            state.sequence = 0;
            state.locked = true;
            state.detail = String::new();
        }
    }
}

fn main() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            if let Some(window) = app.get_webview_window("main") {
                // A second launch must also restore an existing window that is currently minimized:
                // `show()`/`set_focus()` alone leave it iconic.
                let _ = window.unminimize();
                let _ = window.show();
                let _ = window.set_focus();
            }
        }))
        .manage(CloseGuard::default())
        .manage(sidecar::Sidecar::default())
        .invoke_handler(tauri::generate_handler![set_close_guard])
        .setup(|app| {
            let secret = sidecar::new_secret();
            let data_dir = match sidecar::prepare_data_dir(app.handle()) {
                Ok(path) => path,
                Err(reason) => {
                    sidecar::fatal(app.handle(), &reason);
                    return Ok(());
                }
            };
            let mut child = match sidecar::start(app.handle(), &secret, &data_dir) {
                Ok(child) => child,
                Err(reason) => {
                    sidecar::fatal(app.handle(), &reason);
                    return Ok(());
                }
            };
            let port = match sidecar::wait_ready(&mut child) {
                Ok(port) => port,
                Err(reason) => {
                    sidecar::shutdown(&mut child);
                    sidecar::fatal(app.handle(), &reason);
                    return Ok(());
                }
            };
            let origin = format!("http://127.0.0.1:{port}");
            if let Ok(mut slot) = app.state::<CloseGuard>().origin.lock() {
                *slot = origin.clone();
            }

            let url: tauri::Url = match origin.parse() {
                Ok(url) => url,
                Err(_) => {
                    sidecar::shutdown(&mut child);
                    sidecar::fatal(app.handle(), "本机服务地址无效，请重试。");
                    return Ok(());
                }
            };
            if let Err(reason) = sidecar::allow_remote_ipc(app.handle(), &origin) {
                sidecar::shutdown(&mut child);
                sidecar::fatal(app.handle(), &reason);
                return Ok(());
            }

            let script = sidecar::init_script(&origin, &secret);
            let navigation_origin = origin.clone();
            let built = WebviewWindowBuilder::new(app, "main", WebviewUrl::External(url))
                .title("PersonalGrowthOS")
                .inner_size(1180.0, 820.0)
                .min_inner_size(720.0, 560.0)
                .initialization_script(&script)
                .on_navigation(move |candidate| origin_of(candidate) == navigation_origin)
                .on_page_load(|window, payload| {
                    if matches!(payload.event(), PageLoadEvent::Started) {
                        reset_guard_for_new_document(&window);
                    }
                })
                .build();
            if let Err(error) = built {
                sidecar::shutdown(&mut child);
                sidecar::fatal(app.handle(), &format!("窗口创建失败：{error}"));
                return Ok(());
            }

            // Hand the child to the supervisor thread: it watches for an unexpected exit and owns
            // the graceful stop, so exit handling never double-owns the process.
            let control = sidecar::supervise(app.handle().clone(), child);
            if let Ok(mut slot) = app.state::<sidecar::Sidecar>().control.lock() {
                *slot = Some(control);
            }
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("failed to build the desktop application");

    app.run(|app, event| match event {
        RunEvent::WindowEvent { label, event: WindowEvent::CloseRequested { api, .. }, .. }
            if label == "main" =>
        {
            let guard = app.state::<CloseGuard>();
            let (locked, detail) = guard
                .state
                .lock()
                .map(|state| (state.locked, state.detail.clone()))
                .unwrap_or((true, String::new()));
            if !locked {
                return; // nothing reported as unfinished: close normally and clean up on exit
            }
            // A4/U04: the FIRST close request already shows the full choice. No timer, no hidden
            // second gesture — 「返回编辑」(default; X / Esc / dismiss too) or 「退出应用」(explicit).
            api.prevent_close();
            let message = dialogs::close_notice_message(&detail);
            let exit = dialogs::confirm_exit("PersonalGrowthOS：关闭前确认", &message);
            if exit {
                sidecar::shutdown_managed(app);
                app.exit(0);
            }
            // Return-to-edit: the window stays open and the page keeps its state untouched.
        }
        RunEvent::ExitRequested { .. } => sidecar::shutdown_managed(app),
        _ => {}
    });
}
