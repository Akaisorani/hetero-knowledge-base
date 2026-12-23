//! One owned sharing process. MCP is a transport implementation detail.
use crate::{app_data, message, run_worker, worker};
use serde_json::{json, Value};
use std::process::Stdio;
use tauri::{AppHandle, State};
use tokio::{
    process::{Child, Command},
    sync::{oneshot, Mutex},
};

#[derive(Default)]
pub struct Links {
    operation: Mutex<()>,
    service: Mutex<Option<Child>>,
}

#[tauri::command]
pub async fn knowledge_links(
    app: AppHandle,
    state: State<'_, Links>,
    request: Value,
) -> Result<Value, String> {
    let root = app_data(&app)?;
    let exe = worker(&app)?.with_file_name("link").join("kb-link.exe");
    if !exe.is_file() {
        return Err("请安装包含连接组件的完整版本".into());
    }
    let action = request["action"].as_str().unwrap_or("");
    if action == "configuration" {
        return Ok(json!({"path":exe}));
    }
    if matches!(action, "ensure" | "restart" | "stop" | "status") {
        let mut service = state.service.lock().await;
        if let Some(child) = &mut *service {
            if child.try_wait().map_err(message)?.is_some() {
                *service = None;
            }
        }
        if matches!(action, "restart" | "stop") {
            if let Some(mut child) = service.take() {
                drop(child.stdin.take());
                if tokio::time::timeout(std::time::Duration::from_secs(4), child.wait())
                    .await
                    .is_err()
                {
                    let _ = child.kill().await;
                }
            }
        }
        if matches!(action, "restart" | "ensure") && service.is_none() {
            let port = request["port"]
                .as_u64()
                .filter(|n| (1024..=65535).contains(n))
                .unwrap_or(38763);
            let mut cmd = Command::new(&exe);
            cmd.arg("serve")
                .arg("--managed")
                .arg("--home")
                .arg(&root)
                .arg("--port")
                .arg(port.to_string());
            if request["lan"] == false {
                cmd.arg("--no-lan");
            }
            if let Some(host) = request["gateway"].as_str().filter(|v| !v.is_empty()) {
                cmd.arg("--gateway").arg(host);
            }
            *service = Some(
                cmd.kill_on_drop(true)
                    .creation_flags(0x08000000)
                    .stdin(Stdio::piped())
                    .stdout(Stdio::null())
                    .stderr(Stdio::null())
                    .spawn()
                    .map_err(message)?,
            );
        }
        if let Some(child) = service.as_ref() {
            let status: Value = std::fs::read(root.join("sharing-status.json"))
                .ok()
                .and_then(|b| serde_json::from_slice(&b).ok())
                .unwrap_or(Value::Null);
            if status["pid"].as_u64() == child.id().map(u64::from) {
                return Ok(status);
            }
            return Ok(json!({"starting":true}));
        }
        return Ok(json!({"stopped":true}));
    }
    // Read-only network probes must not serialize local settings and searches.
    let _lock = if action == "versions" { None } else { Some(state.operation.lock().await) };
    let (_guard, receiver) = oneshot::channel();
    run_worker(
        &exe,
        vec!["desktop".into(), "--home".into(), root.into()],
        Some(request.to_string()),
        None,
        receiver,
    )
    .await
}
