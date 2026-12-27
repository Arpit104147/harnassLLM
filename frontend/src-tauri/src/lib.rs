mod files;

use files::FromOutside;
use serde::{Deserialize, Serialize};
use std::collections::VecDeque;
use std::ffi::OsString;
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};
use tauri::webview::{PermissionKind, PermissionResponse};
use tauri::{AppHandle, DragDropEvent, Manager, RunEvent, State, WindowEvent};
use tauri_plugin_dialog::DialogExt;
use uuid::Uuid;

/// How long the backend may take to save everything and stop its engine.
const STOP_LIMIT: Duration = Duration::from_secs(15);

#[derive(Clone, Serialize)]
pub struct BackendConnection {
    pub url: String,
    pub token: String,
}

#[derive(Deserialize)]
struct ReadyBanner {
    event: String,
    host: String,
    port: u16,
}

pub struct SidecarState {
    connection: Result<BackendConnection, String>,
    child: Mutex<Option<Child>>,
}

impl SidecarState {
    /// Close the backend's input, which tells it to stop, and wait until it is gone. The system
    /// closes that input too when this app crashes.
    fn shutdown(&self) {
        let Some(mut proc) = self.child.lock().ok().and_then(|mut guard| guard.take()) else {
            return;
        };
        drop(proc.stdin.take());
        let limit = Instant::now() + STOP_LIMIT;
        while Instant::now() < limit {
            if !matches!(proc.try_wait(), Ok(None)) {
                return;
            }
            thread::sleep(Duration::from_millis(20));
        }
        let _ = proc.kill();
        let _ = proc.wait();
    }
}

impl Drop for SidecarState {
    fn drop(&mut self) {
        self.shutdown();
    }
}

/// What starts this app: its program, or the AppImage that holds it. This is read when the app
/// starts, because after an update the system only knows the replaced file as deleted.
struct OwnProgram(PathBuf);

/// The AppImage that a program runs from. The variables can also come from another AppImage that
/// started this app, for example a terminal, so the program has to lie in the folder they name.
fn appimage_of(program: &Path, appdir: Option<OsString>, appimage: Option<OsString>) -> Option<PathBuf> {
    program.starts_with(appdir?).then_some(PathBuf::from(appimage?))
}

fn own_appimage() -> Option<PathBuf> {
    let program = std::env::current_exe().ok()?;
    appimage_of(&program, std::env::var_os("APPDIR"), std::env::var_os("APPIMAGE"))
}

/// The backend that is packed into an installed app. A source folder has none.
fn packaged_backend(package: &tauri::PackageInfo) -> Option<PathBuf> {
    let resources = tauri::utils::platform::resource_dir(package, &tauri::Env::default()).ok()?;
    #[cfg(target_os = "windows")]
    let rel = "backend/harnassllm.exe";
    #[cfg(not(target_os = "windows"))]
    let rel = "backend/harnassllm";
    Some(resources.join(rel)).filter(|path| path.is_file())
}

/// An AppImage points Python, Perl and library paths at its own files. The backend starts the
/// user's programs, such as git and python3, and those have to find the system's files again.
/// Returns the variables to change, and to remove where there is no new value.
fn undo_appimage(
    vars: impl Iterator<Item = (String, String)>,
    appdir: &str,
) -> Vec<(String, Option<String>)> {
    vars.filter(|(_, value)| value.contains(appdir))
        .map(|(name, value)| {
            let kept: Vec<&str> = value
                .split(':')
                .filter(|part| !part.is_empty() && !part.starts_with(appdir))
                .collect();
            (name, (!kept.is_empty()).then(|| kept.join(":")))
        })
        .collect()
}

/// Start a program with the variables that the user has outside of this app.
fn with_users_variables(cmd: &mut Command) {
    let Ok(appdir) = std::env::var("APPDIR") else {
        return;
    };
    let vars = std::env::vars_os()
        .filter_map(|(name, value)| Some((name.into_string().ok()?, value.into_string().ok()?)));
    for (name, value) in undo_appimage(vars, &appdir) {
        match value {
            Some(value) => cmd.env(name, value),
            None => cmd.env_remove(name),
        };
    }
}

/// The folder that the user started the app from. An AppImage runs in its own folder and keeps
/// the other one in OWD.
fn started_from() -> Option<PathBuf> {
    let kept = std::env::var_os("APPDIR").and_then(|_| std::env::var_os("OWD"));
    kept.map(PathBuf::from).or_else(|| std::env::current_dir().ok())
}

fn candidate_to_runner(path: &Path) -> Option<(String, Vec<String>)> {
    if !path.is_file() {
        return None;
    }
    let name = path.file_name().and_then(|n| n.to_str()).unwrap_or("");
    let s = path.to_string_lossy().to_string();
    if name.starts_with("python") {
        Some((s, vec!["-m".into(), "harnass.cli".into()]))
    } else {
        Some((s, vec![]))
    }
}

fn find_backend(packaged: Option<PathBuf>) -> (String, Vec<String>) {
    if let Ok(explicit) = std::env::var("HARNASS_PYTHON_BIN") {
        if !explicit.trim().is_empty() {
            return (explicit, vec!["-m".into(), "harnass.cli".into()]);
        }
    }
    // Before everything below: the folder it is started from may hold another project's Python
    if let Some(path) = packaged {
        return (path.to_string_lossy().to_string(), vec![]);
    }

    let mut candidates: Vec<PathBuf> = vec![
        PathBuf::from(".venv/bin/python"),
        PathBuf::from("../.venv/bin/python"),
        PathBuf::from("../../.venv/bin/python"),
        PathBuf::from(".venv/Scripts/python.exe"),
        PathBuf::from("../.venv/Scripts/python.exe"),
        PathBuf::from("../../.venv/Scripts/python.exe"),
    ];

    if let Ok(exe) = std::env::current_exe() {
        for ancestor in exe.ancestors().skip(1).take(5) {
            candidates.push(ancestor.join(".venv/bin/python"));
            candidates.push(ancestor.join(".venv/Scripts/python.exe"));
            candidates.push(ancestor.join("harnassllm"));
            candidates.push(ancestor.join("harnassllm.exe"));
        }
    }

    if let Ok(home) = std::env::var("HOME").or_else(|_| std::env::var("USERPROFILE")) {
        let h = home.trim();
        if !h.is_empty() {
            candidates.push(PathBuf::from(h).join(".local/bin/harnassllm"));
            candidates.push(PathBuf::from(h).join(".local/bin/harnassllm.exe"));
        }
    }

    candidates.push(PathBuf::from("/usr/local/bin/harnassllm"));
    candidates.push(PathBuf::from("/usr/bin/harnassllm"));

    if let Ok(path_var) = std::env::var("PATH") {
        for dir in std::env::split_paths(&path_var) {
            candidates.push(dir.join("harnassllm"));
            candidates.push(dir.join("harnassllm.exe"));
        }
    }

    for cand in candidates {
        if let Some(runner) = candidate_to_runner(&cand) {
            return runner;
        }
    }

    ("harnassllm".into(), vec![])
}

fn resolve_default_workspace() -> Option<String> {
    if let Ok(explicit) = std::env::var("HARNASS_WORKSPACE") {
        let trimmed = explicit.trim();
        if !trimmed.is_empty() {
            return Some(trimmed.to_string());
        }
    }
    if let Some(cwd) = started_from() {
        // When launched via `npm --prefix frontend run tauri dev`, CWD is `frontend/` or `frontend/src-tauri/`.
        if cwd.file_name().and_then(|n| n.to_str()) == Some("src-tauri") {
            if let Some(repo) = cwd.parent().and_then(|p| p.parent()) {
                if repo.join("backend").exists() {
                    return Some(repo.to_string_lossy().to_string());
                }
            }
        } else if cwd.file_name().and_then(|n| n.to_str()) == Some("frontend") {
            if let Some(repo) = cwd.parent() {
                if repo.join("backend").exists() {
                    return Some(repo.to_string_lossy().to_string());
                }
            }
        }
        if cwd != Path::new("/") {
            return Some(cwd.to_string_lossy().to_string());
        }
    }
    std::env::var("HOME")
        .or_else(|_| std::env::var("USERPROFILE"))
        .ok()
        .map(|h| h.trim().to_string())
        .filter(|h| !h.is_empty())
}

fn spawn_sidecar(package: &tauri::PackageInfo) -> SidecarState {
    let token = Uuid::new_v4().to_string();
    let (bin, prefix_args) = find_backend(packaged_backend(package));
    let mut cmd = Command::new(&bin);
    with_users_variables(&mut cmd);
    if let Some(file) = own_appimage() {
        cmd.env("HARNASS_APPIMAGE", file); // the file that an update replaces
    }
    // Other users of this computer can read command lines, but not this
    cmd.env("HARNASS_AUTH_TOKEN", &token);
    cmd.env("PYTHONUNBUFFERED", "1")
        .args(prefix_args)
        .args([
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--print-ready-json",
            "--stop-with-app",
        ]);
    if let Some(ws) = resolve_default_workspace() {
        cmd.args(["--workspace", &ws]);
    }
    cmd.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped());
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
    }

    let mut child = match cmd.spawn() {
        Ok(proc) => proc,
        Err(e) => {
            return SidecarState {
                connection: Err(format!("Failed to spawn harnassLLM sidecar `{bin}`: {e}")),
                child: Mutex::new(None),
            };
        }
    };

    // Always drain stderr on a dedicated thread so the OS pipe buffer never stalls the backend.
    let stderr_tail: Arc<Mutex<VecDeque<String>>> = Arc::new(Mutex::new(VecDeque::with_capacity(20)));
    if let Some(stderr) = child.stderr.take() {
        let tail_ref = Arc::clone(&stderr_tail);
        let _ = thread::Builder::new()
            .name("harnassllm-stderr".into())
            .spawn(move || {
                let mut err_reader = BufReader::new(stderr);
                let mut err_line = String::new();
                while let Ok(n) = err_reader.read_line(&mut err_line) {
                    if n == 0 {
                        break;
                    }
                    let trimmed = err_line.trim_end().to_string();
                    if !trimmed.is_empty() {
                        if let Ok(mut guard) = tail_ref.lock() {
                            if guard.len() >= 20 {
                                guard.pop_front();
                            }
                            guard.push_back(trimmed);
                        }
                    }
                    err_line.clear();
                }
            });
    }

    let Some(stdout) = child.stdout.take() else {
        let _ = child.kill();
        let _ = child.wait();
        return SidecarState {
            connection: Err("Sidecar stdout pipe unavailable".into()),
            child: Mutex::new(None),
        };
    };

    let mut reader = BufReader::new(stdout);
    let mut line = String::new();
    let read_res = reader.read_line(&mut line);

    // Keep draining stdout for the lifetime of the child so print calls never hit BrokenPipe/stall.
    let _ = thread::Builder::new()
        .name("harnassllm-stdout".into())
        .spawn(move || {
            let mut dump = String::new();
            while let Ok(n) = reader.read_line(&mut dump) {
                if n == 0 {
                    break;
                }
                dump.clear();
            }
        });

    let stderr_summary = || -> String {
        stderr_tail
            .lock()
            .map(|g| g.iter().cloned().collect::<Vec<_>>().join(" | "))
            .unwrap_or_default()
    };

    if let Err(e) = read_res {
        let _ = child.kill();
        let _ = child.wait();
        return SidecarState {
            connection: Err(format!("Failed reading sidecar readiness line: {e}")),
            child: Mutex::new(None),
        };
    }

    let trimmed = line.trim();
    if trimmed.is_empty() {
        let _ = child.kill();
        let _ = child.wait();
        let extra = stderr_summary();
        let msg = if extra.is_empty() {
            format!("Sidecar `{bin}` exited before emitting readiness banner")
        } else {
            format!("Sidecar `{bin}` exited early: {extra}")
        };
        return SidecarState {
            connection: Err(msg),
            child: Mutex::new(None),
        };
    }

    let banner: ReadyBanner = match serde_json::from_str(trimmed) {
        Ok(b) => b,
        Err(e) => {
            let _ = child.kill();
            let _ = child.wait();
            let extra = stderr_summary();
            let suffix = if extra.is_empty() {
                String::new()
            } else {
                format!(" ({extra})")
            };
            return SidecarState {
                connection: Err(format!("Invalid sidecar handshake `{trimmed}`: {e}{suffix}")),
                child: Mutex::new(None),
            };
        }
    };

    if banner.event != "harnassllm_ready" {
        let _ = child.kill();
        let _ = child.wait();
        return SidecarState {
            connection: Err(format!("Unexpected sidecar event: {}", banner.event)),
            child: Mutex::new(None),
        };
    }

    SidecarState {
        connection: Ok(BackendConnection {
            url: format!("http://{}:{}", banner.host, banner.port),
            token,
        }),
        child: Mutex::new(Some(child)),
    }
}

#[tauri::command]
fn get_backend_connection(state: State<'_, SidecarState>) -> Result<BackendConnection, String> {
    state.connection.clone()
}

#[tauri::command]
async fn pick_workspace_folder(app: AppHandle) -> Result<Option<String>, String> {
    let picked = app.dialog().file().blocking_pick_folder();
    Ok(picked.map(|fp| fp.to_string()))
}

fn is_web_link(url: &str) -> bool {
    ["https://", "http://", "mailto:"].iter().any(|start| url.starts_with(start))
}

/// Open a link in the user's browser. The window itself only ever shows the app.
#[tauri::command]
fn open_link(url: String) -> Result<(), String> {
    if !is_web_link(&url) {
        return Err(format!("This is not a link to a web page: {url}"));
    }
    #[cfg(target_os = "windows")]
    let mut cmd = {
        let mut c = Command::new("rundll32");
        c.args(["url.dll,FileProtocolHandler", &url]);
        c
    };
    #[cfg(target_os = "macos")]
    let mut cmd = {
        let mut c = Command::new("open");
        c.arg(&url);
        c
    };
    #[cfg(not(any(target_os = "windows", target_os = "macos")))]
    let mut cmd = {
        let mut c = Command::new("xdg-open");
        c.arg(&url);
        c
    };
    with_users_variables(&mut cmd);
    cmd.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    let mut opener = cmd.spawn().map_err(|e| e.to_string())?;
    thread::spawn(move || opener.wait()); // an ended program stays in the list until somebody asks
    Ok(())
}

/// Close the app and start it again, after an update put a new version in its place.
#[tauri::command]
async fn restart_app(app: AppHandle) -> Result<(), String> {
    // This is not the thread of the window, so the page can still say what happens
    app.state::<SidecarState>().shutdown();
    let mut cmd = Command::new(&app.state::<OwnProgram>().0);
    with_users_variables(&mut cmd);
    if let Some(folder) = started_from().filter(|folder| folder.is_dir()) {
        cmd.current_dir(folder);
    }
    cmd.args(std::env::args_os().skip(1)).spawn().map_err(|e| e.to_string())?;
    app.exit(0);
    Ok(())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let context = tauri::generate_context!();
    let program = own_appimage().or_else(|| std::env::current_exe().ok()).unwrap_or_default();
    let sidecar = spawn_sidecar(context.package_info());

    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .on_permission_request(|webview, kind| {
            if webview.label() == "main" && matches!(kind, PermissionKind::Microphone) {
                PermissionResponse::Allow
            } else {
                PermissionResponse::Default
            }
        })
        .on_window_event(|window, event| {
            if let WindowEvent::DragDrop(DragDropEvent::Drop { paths, .. }) = event {
                window.state::<FromOutside>().drop_files(paths);
            }
        })
        .manage(FromOutside::default())
        .manage(sidecar)
        .manage(OwnProgram(program))
        .invoke_handler(tauri::generate_handler![
            get_backend_connection,
            pick_workspace_folder,
            open_link,
            restart_app,
            files::dropped_files,
            files::pasted_files,
            files::file_content,
        ])
        .build(context)
        .expect("error building harnassLLM Tauri application")
        .run(|app_handle, event| {
            if matches!(event, RunEvent::Exit | RunEvent::ExitRequested { .. }) {
                if let Some(state) = app_handle.try_state::<SidecarState>() {
                    state.shutdown();
                }
            }
        });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_appimage_leaves_no_trace_in_the_backends_environment() {
        let vars = [
            ("PATH", "/tmp/.mount_a/usr/bin/:/tmp/.mount_a/bin/:/usr/bin:/home/me/bin"),
            ("PYTHONHOME", "/tmp/.mount_a/usr/"),
            ("LD_LIBRARY_PATH", "/tmp/.mount_a/usr/lib/:"),
            ("HOME", "/home/me"),
        ];
        let vars = vars.iter().map(|(name, value)| (name.to_string(), value.to_string()));
        assert_eq!(
            undo_appimage(vars, "/tmp/.mount_a"),
            [
                ("PATH".to_string(), Some("/usr/bin:/home/me/bin".to_string())),
                ("PYTHONHOME".to_string(), None),
                ("LD_LIBRARY_PATH".to_string(), None),
            ]
        );
    }

    #[test]
    fn only_the_appimage_around_the_program_is_its_own() {
        let program = Path::new("/tmp/.mount_a/usr/bin/harnassllm-desktop");
        let vars = |dir: &str| (Some(dir.into()), Some("/home/me/harnassLLM.AppImage".into()));
        let (dir, file) = vars("/tmp/.mount_a");
        assert_eq!(appimage_of(program, dir, file), Some("/home/me/harnassLLM.AppImage".into()));
        let (dir, file) = vars("/tmp/.mount_terminal");
        assert_eq!(appimage_of(program, dir, file), None);
        assert_eq!(appimage_of(program, None, None), None);
    }

    #[test]
    fn only_links_to_web_pages_are_opened() {
        assert!(is_web_link("https://github.com/Arpit104147/harnassLLM"));
        for other in ["file:///etc/passwd", "--version", "/usr/bin/id", "javascript:alert(1)", " https://a.b", ""] {
            assert!(!is_web_link(other), "{other}");
        }
    }

    #[test]
    fn an_installed_app_uses_its_own_backend() {
        let own = PathBuf::from("/usr/lib/harnassLLM/backend/harnassllm");
        assert_eq!(find_backend(Some(own.clone())).0, own.to_string_lossy());
        assert_ne!(find_backend(None).0, own.to_string_lossy());
    }
}
