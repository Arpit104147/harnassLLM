use serde::{Deserialize, Serialize};
use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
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
    connection: BackendConnection,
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

fn find_python_runner() -> (String, Vec<String>) {
    if let Ok(explicit) = std::env::var("HARNASS_PYTHON_BIN") {
        if !explicit.trim().is_empty() {
            return (explicit, vec!["-m".into(), "harnass.cli".into()]);
        }
    }

    let candidates = [
        PathBuf::from("../.venv/bin/python"),
        PathBuf::from("../../.venv/bin/python"),
        PathBuf::from("/usr/local/bin/harnassllm"),
    ];
    for cand in candidates {
        if cand.exists() {
            let s = cand.to_string_lossy().to_string();
            if s.ends_with("python") {
                return (s, vec!["-m".into(), "harnass.cli".into()]);
            }
            return (s, vec![]);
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

fn spawn_sidecar() -> Result<SidecarState, String> {
    let token = Uuid::new_v4().to_string();
    let (bin, prefix_args) = find_python_runner();
    let mut cmd = Command::new(&bin);
    cmd.args(prefix_args).args([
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

    let mut child = cmd
        .spawn()
        .map_err(|e| format!("Failed to spawn harnassLLM sidecar `{bin}`: {e}"))?;

    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| "Sidecar stdout pipe unavailable".to_string())?;
    let mut reader = BufReader::new(stdout);
    let mut line = String::new();
    reader
        .read_line(&mut line)
        .map_err(|e| format!("Failed reading sidecar readiness line: {e}"))?;

    let banner: ReadyBanner = serde_json::from_str(line.trim())
        .map_err(|e| format!("Invalid sidecar handshake `{line}`: {e}"))?;
    if banner.event != "harnassllm_ready" {
        let _ = child.kill();
        return Err(format!("Unexpected sidecar event: {}", banner.event));
    }

    Ok(SidecarState {
        connection: BackendConnection {
            url: format!("http://{}:{}", banner.host, banner.port),
            token,
        },
        child: Mutex::new(Some(child)),
    })
}

#[tauri::command]
fn get_backend_connection(state: State<'_, SidecarState>) -> BackendConnection {
    state.connection.clone()
}

#[tauri::command]
async fn pick_workspace_folder(app: AppHandle) -> Result<Option<String>, String> {
    let picked = app.dialog().file().blocking_pick_folder();
    Ok(picked.map(|fp| fp.to_string()))
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let sidecar = spawn_sidecar().expect("harnassLLM sidecar failed to start");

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
