use serde::{Deserialize, Serialize};
use std::collections::VecDeque;
use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;
use tauri::{AppHandle, Manager, RunEvent, State};
use tauri_plugin_dialog::DialogExt;
use uuid::Uuid;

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
    fn shutdown(&self) {
        if let Ok(mut guard) = self.child.lock() {
            if let Some(mut proc) = guard.take() {
                let _ = proc.kill();
                let _ = proc.wait();
            }
        }
    }
}

impl Drop for SidecarState {
    fn drop(&mut self) {
        self.shutdown();
    }
}

fn candidate_to_runner(path: &std::path::Path) -> Option<(String, Vec<String>)> {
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

fn find_python_runner() -> (String, Vec<String>) {
    if let Ok(explicit) = std::env::var("HARNASS_PYTHON_BIN") {
        if !explicit.trim().is_empty() {
            return (explicit, vec!["-m".into(), "harnass.cli".into()]);
        }
    }

    let mut candidates: Vec<PathBuf> = vec![
        PathBuf::from(".venv/bin/python"),
        PathBuf::from("../.venv/bin/python"),
        PathBuf::from("../../.venv/bin/python"),
    ];

    if let Ok(exe) = std::env::current_exe() {
        for ancestor in exe.ancestors().skip(1).take(5) {
            candidates.push(ancestor.join(".venv/bin/python"));
            candidates.push(ancestor.join("harnassllm"));
        }
    }

    if let Ok(home) = std::env::var("HOME") {
        let h = home.trim();
        if !h.is_empty() {
            candidates.push(PathBuf::from(h).join(".local/bin/harnassllm"));
        }
    }

    candidates.push(PathBuf::from("/usr/local/bin/harnassllm"));
    candidates.push(PathBuf::from("/usr/bin/harnassllm"));

    if let Ok(path_var) = std::env::var("PATH") {
        for dir in std::env::split_paths(&path_var) {
            candidates.push(dir.join("harnassllm"));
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
    if let Ok(cwd) = std::env::current_dir() {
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
        if cwd != std::path::Path::new("/") {
            return Some(cwd.to_string_lossy().to_string());
        }
    }
    std::env::var("HOME")
        .ok()
        .map(|h| h.trim().to_string())
        .filter(|h| !h.is_empty())
}

fn spawn_sidecar() -> SidecarState {
    let token = Uuid::new_v4().to_string();
    let (bin, prefix_args) = find_python_runner();
    let mut cmd = Command::new(&bin);
    cmd.env("PYTHONUNBUFFERED", "1")
        .args(prefix_args)
        .args([
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--auth-token",
            &token,
            "--print-ready-json",
        ]);
    if let Some(ws) = resolve_default_workspace() {
        cmd.args(["--workspace", &ws]);
    }
    cmd.stdout(Stdio::piped()).stderr(Stdio::piped());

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

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let sidecar = spawn_sidecar();

    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .manage(sidecar)
        .invoke_handler(tauri::generate_handler![
            get_backend_connection,
            pick_workspace_folder,
        ])
        .build(tauri::generate_context!())
        .expect("error building harnassLLM Tauri application")
        .run(|app_handle, event| {
            if matches!(event, RunEvent::Exit | RunEvent::ExitRequested { .. }) {
                if let Some(state) = app_handle.try_state::<SidecarState>() {
                    state.shutdown();
                }
            }
        });
}
