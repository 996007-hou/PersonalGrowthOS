//! Frozen sidecar supervision: generation, hidden start, bounded handshake, monitoring, graceful stop.
//!
//! Contract points implemented here (projects/Project04-windows-desktop.md):
//!   * secret is generated per launch and passed through the environment, never argv;
//!   * the frozen executable is spawned directly (no cmd/bat), so `pid == child.id()` is meaningful;
//!   * readiness parsing is bounded and tolerates non-JSON noise; raw sidecar text never reaches the window;
//!   * a supervisor thread owns the child, so an exit *while the app runs* is observed, reported and locked;
//!   * graceful stop sends one protocol line then waits at most five seconds before killing our own child.

use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use serde::Deserialize;
use tauri::ipc::CapabilityBuilder;
use tauri::{AppHandle, Manager};

const READY_TIMEOUT: Duration = Duration::from_secs(20);
const SHUTDOWN_WAIT: Duration = Duration::from_secs(5);
const POLL_INTERVAL: Duration = Duration::from_millis(250);
const MAX_HANDSHAKE_LINES: usize = 500;
const MAX_STDERR_LINES: usize = 200;
const SHUTDOWN_LINE: &str = "{\"protocol\":1,\"command\":\"shutdown\"}\n";
/// Extra time granted to observe the child's own exit code once the ready pipe closed.
const EXIT_CODE_WAIT: Duration = Duration::from_secs(2);
/// The sidecar's fixed data-precheck refusal code (R1); never a path or internal detail.
const DATA_INCOMPATIBLE_EXIT: i32 = 9;
/// Fixed user-facing sentence for the data-precheck refusal (no stderr, no paths).
const DATA_INCOMPATIBLE_MESSAGE: &str =
    "资料未通过启动检查，原件未重建。请使用兼容版本或从已核对备份恢复。";
const GENERIC_START_FAILURE_MESSAGE: &str = "本机服务未能启动，请重试。";

/// Commands accepted by the supervisor thread; it owns the child process.
pub enum Control {
    Shutdown,
}

/// Handle used by the window/app events to stop the sidecar exactly once.
pub struct Sidecar {
    pub control: Mutex<Option<mpsc::Sender<Control>>>,
    pub alive: Arc<AtomicBool>,
}

impl Default for Sidecar {
    fn default() -> Self {
        Self { control: Mutex::new(None), alive: Arc::new(AtomicBool::new(false)) }
    }
}

#[derive(Deserialize)]
struct Ready {
    protocol: u32,
    event: String,
    pid: u32,
    port: u16,
}

/// 32 random bytes, hex encoded: never logged, never written to disk, never passed through argv.
pub fn new_secret() -> String {
    use rand::RngCore;
    let mut bytes = [0u8; 32];
    rand::thread_rng().fill_bytes(&mut bytes);
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

/// Where the sidecar's data directory came from; the shell prefers an explicit isolated path.
#[derive(Debug, PartialEq, Eq)]
pub enum DataDirChoice {
    /// Trusted launch environment provided an absolute path (tests and the isolated launcher).
    Explicit(PathBuf),
    /// Nothing was provided, so the per-user default applies.
    Default(PathBuf),
}

impl DataDirChoice {
    pub fn path(&self) -> &Path {
        match self {
            DataDirChoice::Explicit(path) | DataDirChoice::Default(path) => path,
        }
    }

    /// Only the tests assert which branch was taken; production code just needs the path.
    #[cfg(test)]
    pub fn is_explicit(&self) -> bool {
        matches!(self, DataDirChoice::Explicit(_))
    }
}

/// Pure directory decision, so it can be unit tested without a running Tauri app.
///
/// An empty or whitespace-only value counts as "not provided"; a non-empty value must be an
/// absolute path, otherwise startup fails instead of silently writing somewhere unexpected.
pub fn choose_data_dir(
    env_value: Option<&str>,
    per_user_default: &Path,
) -> Result<DataDirChoice, String> {
    if let Some(raw) = env_value {
        let trimmed = raw.trim();
        if !trimmed.is_empty() {
            let candidate = PathBuf::from(trimmed);
            if !candidate.is_absolute() {
                return Err("隔离数据目录必须是非空绝对路径。".to_string());
            }
            return Ok(DataDirChoice::Explicit(candidate));
        }
    }
    Ok(DataDirChoice::Default(per_user_default.to_path_buf()))
}

/// Per-user data directory, or the explicitly isolated directory when the launch environment
/// provides one (`PGO_DATA_DIR`, set by the isolated launcher; never influenced by the web page).
pub fn prepare_data_dir(app: &AppHandle) -> Result<PathBuf, String> {
    let default_root = app
        .path()
        .app_local_data_dir()
        .map_err(|_| "无法确定本机数据目录。".to_string())?;
    let from_environment = std::env::var("PGO_DATA_DIR").ok();
    let choice = choose_data_dir(from_environment.as_deref(), &default_root.join("data"))?;
    let path = choice.path().to_path_buf();
    std::fs::create_dir_all(&path).map_err(|_| "数据目录不可写，请检查权限。".to_string())?;
    Ok(path)
}

/// Locate the frozen sidecar.
///
/// `PGO_SIDECAR_EXE` exists only for the isolated developer launcher (scripts/start_desktop.ps1);
/// it is read from our own environment and can never be influenced by the web page.
fn sidecar_exe(app: &AppHandle) -> Option<PathBuf> {
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Ok(explicit) = std::env::var("PGO_SIDECAR_EXE") {
        if !explicit.trim().is_empty() {
            candidates.push(PathBuf::from(explicit));
        }
    }
    if let Ok(resource) = app.path().resource_dir() {
        for relative in [
            "resources/backend/pgo-backend/pgo-backend.exe",
            "backend/pgo-backend/pgo-backend.exe",
            "resources/backend/pgo-backend.exe",
        ] {
            candidates.push(resource.join(relative));
        }
    }
    // Portable layout: the sidecar tree sits next to our own executable, so a shipped folder needs
    // no PGO_SIDECAR_EXE and no installer-provided resource directory.
    if let Ok(current) = std::env::current_exe() {
        if let Some(directory) = current.parent() {
            for relative in [
                "resources/backend/pgo-backend/pgo-backend.exe",
                "resources/backend/pgo-backend.exe",
            ] {
                candidates.push(directory.join(relative));
            }
        }
    }
    candidates.into_iter().find(|path| path.is_file())
}

/// Start the frozen sidecar hidden, with private stdin/stdout pipes for supervision.
pub fn start(app: &AppHandle, secret: &str, data_dir: &Path) -> Result<Child, String> {
    let exe = sidecar_exe(app).ok_or_else(|| "本机服务组件缺失，请重新安装应用。".to_string())?;
    let mut command = Command::new(&exe);
    command
        // Working directory is the verified, already-created data directory: running the sidecar
        // from its own resources folder would let any stray cache/output file land inside the
        // delivered package.
        .current_dir(data_dir)
        .env("PGO_LAUNCH_SECRET", secret)
        .env("PGO_DATA_DIR", data_dir)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    command.spawn().map_err(|_| "本机服务未能启动，请重试。".to_string())
}

/// Bounded wait for the child's own exit code after the ready pipe closed.
///
/// The sidecar normally dies right after its failure line; this short bounded wait avoids the
/// exit-timing race without ever waiting forever. `None` means "still running / unknown".
fn bounded_exit_code(child: &mut Child) -> Option<i32> {
    let deadline = Instant::now() + EXIT_CODE_WAIT;
    loop {
        match child.try_wait() {
            Ok(Some(status)) => return status.code(),
            Ok(None) if Instant::now() >= deadline => return None,
            Ok(None) => thread::sleep(Duration::from_millis(50)),
            Err(_) => return None,
        }
    }
}

/// Map a startup failure to the fixed user-facing reason: exit code 9 is the shared
/// data-precheck refusal and gets the dedicated sentence; everything else stays generic.
fn startup_failure_message(exit_code: Option<i32>) -> String {
    if exit_code == Some(DATA_INCOMPATIBLE_EXIT) {
        DATA_INCOMPATIBLE_MESSAGE.to_string()
    } else {
        GENERIC_START_FAILURE_MESSAGE.to_string()
    }
}

/// Read the bounded ready handshake; ignore noise, never surface raw sidecar text.
pub fn wait_ready(child: &mut Child) -> Result<u16, String> {
    let stdout = child.stdout.take().ok_or_else(|| "本机服务输出不可用。".to_string())?;
    let (sender, receiver) = mpsc::channel::<String>();
    thread::spawn(move || {
        let reader = BufReader::new(stdout);
        for line in reader.lines().take(MAX_HANDSHAKE_LINES) {
            match line {
                Ok(text) => {
                    if sender.send(text).is_err() {
                        return;
                    }
                }
                Err(_) => return,
            }
        }
    });

    // Bound stderr too: keep only a small tail in memory, never forward it to the window, never log it.
    if let Some(stderr) = child.stderr.take() {
        thread::spawn(move || {
            let reader = BufReader::new(stderr);
            let mut tail: Vec<String> = Vec::new();
            for line in reader.lines().take(MAX_STDERR_LINES * 4) {
                match line {
                    Ok(text) => {
                        if tail.len() == MAX_STDERR_LINES {
                            tail.remove(0);
                        }
                        tail.push(text);
                    }
                    Err(_) => break,
                }
            }
            let _ = tail;
        });
    }

    let expected_pid = child.id();
    let deadline = Instant::now() + READY_TIMEOUT;
    loop {
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Err("本机服务启动超时，请重试。".to_string());
        }
        let line = match receiver.recv_timeout(remaining) {
            Ok(line) => line,
            Err(mpsc::RecvTimeoutError::Timeout) => {
                return Err("本机服务启动超时，请重试。".to_string())
            }
            Err(mpsc::RecvTimeoutError::Disconnected) => {
                // Ready pipe closed without a ready line: the sidecar wrote its failure and is
                // exiting. Read its own exit code with a bounded wait (no unbounded blocking);
                // only the fixed data-precheck code 9 gets a dedicated sentence, everything
                // else stays the generic failure and stderr never reaches the window.
                let exit_code = bounded_exit_code(child);
                return Err(startup_failure_message(exit_code));
            }
        };
        let Ok(ready) = serde_json::from_str::<Ready>(line.trim()) else {
            continue; // non-JSON noise is ignored on purpose
        };
        if ready.protocol != 1 || ready.event != "ready" {
            continue;
        }
        if ready.pid != expected_pid {
            return Err("本机服务身份校验失败，请重试。".to_string());
        }
        if ready.port == 0 {
            return Err("本机服务端口无效，请重试。".to_string());
        }
        return Ok(ready.port);
    }
}

/// Hand the child to a supervisor thread: it owns the process, watches it and stops it on request.
pub fn supervise(app: AppHandle, child: Child) -> mpsc::Sender<Control> {
    let (sender, receiver) = mpsc::channel::<Control>();
    let alive = app
        .try_state::<Sidecar>()
        .map(|state| state.alive.clone())
        .unwrap_or_else(|| Arc::new(AtomicBool::new(false)));
    alive.store(true, Ordering::SeqCst);
    thread::spawn(move || {
        let mut child = child;
        loop {
            match receiver.recv_timeout(POLL_INTERVAL) {
                Ok(Control::Shutdown) | Err(mpsc::RecvTimeoutError::Disconnected) => {
                    shutdown(&mut child);
                    break;
                }
                Err(mpsc::RecvTimeoutError::Timeout) => {}
            }
            match child.try_wait() {
                Ok(Some(status)) => {
                    report_unexpected_exit(&app, status);
                    break;
                }
                Ok(None) => {}
                Err(_) => break,
            }
        }
        alive.store(false, Ordering::SeqCst);
    });
    sender
}

/// The page cannot fake success when the backend dies mid-session: report generically and keep the
/// close guard locked so an unfinished edit can never be dismissed silently.
fn report_unexpected_exit(app: &AppHandle, status: ExitStatus) {
    if let Some(guard) = app.try_state::<crate::CloseGuard>() {
        guard.mark_backend_dead();
    }
    let code = status.code().unwrap_or(-1);
    // Still shown on the main thread: a native dialog belongs to the UI thread.
    let _ = app.run_on_main_thread(move || {
        crate::dialogs::error(
            "PersonalGrowthOS",
            &format!(
                "本机服务已停止（退出码 {code}）。已保存的内容仍在本地；请关闭应用后重新打开以继续。"
            ),
        );
    });
}

/// One round-trip to the sidecar's stop line; wait, then kill only our own child.
pub fn shutdown(child: &mut Child) {
    if let Some(stdin) = child.stdin.as_mut() {
        let _ = stdin.write_all(SHUTDOWN_LINE.as_bytes());
        let _ = stdin.flush();
    }
    let deadline = Instant::now() + SHUTDOWN_WAIT;
    while Instant::now() < deadline {
        match child.try_wait() {
            Ok(Some(_)) => return,
            Ok(None) => thread::sleep(Duration::from_millis(50)),
            Err(_) => break,
        }
    }
    let _ = child.kill();
    let _ = child.wait();
}

/// Stop the sidecar we started and wait briefly, so a normal exit never leaves an orphan process.
pub fn shutdown_managed(app: &AppHandle) {
    let Some(state) = app.try_state::<Sidecar>() else { return };
    let sender = state.control.lock().ok().and_then(|mut slot| slot.take());
    if let Some(sender) = sender {
        let _ = sender.send(Control::Shutdown);
        let deadline = Instant::now() + SHUTDOWN_WAIT;
        while state.alive.load(Ordering::SeqCst) && Instant::now() < deadline {
            thread::sleep(Duration::from_millis(50));
        }
    }
}

/// Startup failure: one generic native message, no white window, no raw diagnostics.
pub fn fatal(app: &AppHandle, reason: &str) {
    crate::dialogs::error("PersonalGrowthOS", reason);
    app.exit(1);
}

/// Launch material for the main frame only, held in memory for the lifetime of the document.
///
/// The page reads `window.__PGO_DESKTOP_LAUNCH__` and deletes it; `window.__PGO_DESKTOP_CLOSE__`
/// is the single IPC entry point and can only report the close guard.
pub fn init_script(origin: &str, secret: &str) -> String {
    let origin_json = serde_json::to_string(origin).unwrap_or_else(|_| "\"\"".into());
    let secret_json = serde_json::to_string(secret).unwrap_or_else(|_| "\"\"".into());
    format!(
        r#"(function(){{try{{
  if (window.top !== window) {{ return; }}
  if (location.origin !== {origin_json}) {{ return; }}
  window.__PGO_DESKTOP_LAUNCH__ = {secret_json};
  window.__PGO_DESKTOP_CLOSE__ = function(sequence, locked, detail) {{
    try {{
      return window.__TAURI__.core.invoke('set_close_guard', {{ sequence: sequence, locked: !!locked, detail: typeof detail === 'string' ? detail : '' }});
    }} catch (error) {{
      return Promise.reject(error);
    }}
  }};
  // Defence in depth only: the native layer already answers unhandled new-window requests with
  // `SetHandled(true)` (denied), so this is not the mechanism that blocks popups.
  window.open = function() {{ return null; }};
}}catch (error) {{}}}})();"#
    )
}

/// Grant the single close-guard command to this runtime's exact loopback origin.
///
/// `allow-set-close-guard` is generated from the app manifest in build.rs; no wildcard port and no
/// unrelated core permission is granted here.
pub fn allow_remote_ipc(app: &AppHandle, origin: &str) -> Result<(), String> {
    let capability = CapabilityBuilder::new("main-close-guard")
        .remote(origin.to_string())
        .window("main")
        .permission("allow-set-close-guard");
    app.add_capability(capability)
        .map_err(|error| format!("本地通信授权失败：{error}"))
}

#[cfg(test)]
mod tests {
    use super::{choose_data_dir, bounded_exit_code, startup_failure_message, DataDirChoice};
    use std::path::{Path, PathBuf};
    use std::process::{Command, Stdio};

    fn default_path() -> PathBuf {
        PathBuf::from(std::env::temp_dir()).join("pgo-per-user-default")
    }

    #[test]
    fn explicit_absolute_value_wins_over_the_per_user_default() {
        let isolated = std::env::temp_dir().join("pgo-isolated-tests");
        let choice = choose_data_dir(Some(&isolated.to_string_lossy()), &default_path()).unwrap();
        assert!(choice.is_explicit(), "an explicit value must not fall back to the default");
        assert_eq!(choice.path(), isolated.as_path());
        assert_ne!(choice.path(), default_path().as_path());
    }

    #[test]
    fn missing_or_blank_value_falls_back_to_the_per_user_default() {
        for value in [None, Some(""), Some("   ")] {
            let choice = choose_data_dir(value, &default_path()).unwrap();
            assert_eq!(choice, DataDirChoice::Default(default_path()));
            assert!(!choice.is_explicit());
        }
    }

    #[test]
    fn relative_value_is_rejected_instead_of_resolving_against_the_working_directory() {
        for value in ["relative/data", ".\\data", "data"] {
            let failure = choose_data_dir(Some(value), &default_path()).unwrap_err();
            assert!(failure.contains("绝对路径"), "unexpected reason: {failure}");
        }
    }

    #[test]
    fn trailing_whitespace_is_trimmed() {
        let isolated = std::env::temp_dir().join("pgo-trimmed");
        let padded = format!("  {}  ", isolated.to_string_lossy());
        let choice = choose_data_dir(Some(&padded), &default_path()).unwrap();
        assert_eq!(choice.path(), isolated.as_path());
    }

    #[test]
    fn default_choice_is_built_from_the_platform_root() {
        let root = Path::new("C:\\Users\\example\\AppData\\Local\\com.personalgrowthos.desktop");
        let choice = choose_data_dir(None, &root.join("data")).unwrap();
        assert_eq!(choice, DataDirChoice::Default(root.join("data")));
    }

    #[test]
    fn exit_code_nine_maps_to_the_fixed_data_precheck_sentence() {
        let message = startup_failure_message(Some(9));
        assert!(message.contains("资料未通过启动检查"), "unexpected: {message}");
        assert!(message.contains("原件未重建"), "unexpected: {message}");
        assert!(message.contains("已核对备份"), "unexpected: {message}");
    }

    #[test]
    fn other_exit_codes_and_unknown_stay_generic() {
        for code in [None, Some(0), Some(1), Some(8), Some(-1)] {
            let message = startup_failure_message(code);
            assert_eq!(message, "本机服务未能启动，请重试。");
            assert!(!message.contains("资料"), "code {code:?} must stay generic: {message}");
        }
    }

    #[cfg(windows)]
    #[test]
    fn bounded_exit_code_reads_a_real_child_exit() {
        let mut child = Command::new("cmd")
            .args(["/C", "exit 9"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        assert_eq!(bounded_exit_code(&mut child), Some(9));
    }
}
