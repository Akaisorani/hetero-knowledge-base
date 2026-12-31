//! Sharing and the desktop's private, reusable stdio clients.
use crate::{app_data, message, resident, scheduler, worker};
use serde_json::{Value, json};
use std::{path::Path, process::Stdio, sync::Arc, time::Duration};
use tauri::{AppHandle, Emitter, State};
use tokio::{
    io::BufReader,
    process::{Child, ChildStdout, Command},
    sync::Mutex,
    time::{Instant, sleep_until, timeout},
};

#[derive(Default)]
pub struct Links {
    operation: Client,
    probes: Client,
    service: Mutex<Option<Child>>,
    relay: Mutex<Option<UpdateRelay>>,
}

struct UpdateRelay {
    child: Child,
    source: String,
    _job: std::os::windows::io::OwnedHandle,
}

impl Links {
    async fn update_relay(
        &self,
        exe: &Path,
        home: &Path,
        request: &Value,
    ) -> Result<Value, String> {
        let mut current = self.relay.lock().await;
        let enabled = request["enabled"] == true;
        let source = request["source"].as_str().unwrap_or("auto");
        if !matches!(source, "github" | "sas207" | "auto")
            || crate::agent_setup::has_package_identity()
        {
            return Err("不支持此更新来源".into());
        }
        if let Some(old) = current.as_mut() {
            if enabled
                && request["refresh"] != true
                && old.source == source
                && old.child.try_wait().map_err(message)?.is_none()
            {
                return Ok(json!({"running":true}));
            }
            let _ = old.child.kill().await;
        }
        *current = None;
        if enabled {
            let child = Command::new(exe)
                .args(["update", "--relay", "--source", source, "--home"])
                .arg(home)
                .creation_flags(0x08004000)
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .kill_on_drop(true)
                .spawn()
                .map_err(message)?;
            let job = crate::background_scan::own_process(&child, false).map_err(message)?;
            *current = Some(UpdateRelay {
                child,
                source: source.to_owned(),
                _job: job,
            });
        }
        Ok(json!({"running":enabled}))
    }
}

const IDLE: Duration = Duration::from_secs(40);

struct Helper {
    child: Child,
    pipe: BufReader<ChildStdout>,
    expires: Instant,
}

#[derive(Default)]
struct Client(Arc<Mutex<Option<Helper>>>);

impl Client {
    fn start(&self, exe: &Path, home: &Path) -> Result<Helper, String> {
        let mut child = Command::new(exe)
            .args(["desktop", "--persistent", "--home"])
            .arg(home)
            .current_dir(exe.parent().ok_or("缺少连接组件目录")?)
            .creation_flags(0x08000000)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .spawn()
            .map_err(message)?;
        let pipe = BufReader::new(child.stdout.take().ok_or("无法读取连接组件输出")?);
        let slot = Arc::downgrade(&self.0);
        let id = child.id();
        let expires = Instant::now() + IDLE;
        tokio::spawn(async move {
            let mut next = expires;
            loop {
                sleep_until(next).await;
                let Some(slot) = slot.upgrade() else { return };
                let mut guard = slot.lock().await;
                let Some(active) = guard.as_ref() else { return };
                if active.child.id() != id {
                    return;
                }
                next = active.expires;
                if next <= Instant::now() {
                    let mut old = guard.take().unwrap();
                    drop(guard);
                    // Closing stdin lets kb-link close its remote sessions first.
                    drop(old.child.stdin.take());
                    let _ = timeout(Duration::from_secs(5), old.child.wait()).await;
                    return;
                }
            }
        });
        Ok(Helper {
            child,
            pipe,
            expires,
        })
    }

    async fn request(&self, app: &AppHandle, exe: &Path, home: &Path, request: &Value) -> Result<Value, String> {
        let mut data = serde_json::to_vec(request).map_err(message)?;
        data.push(b'\n');
        if data.len() > 16 * 1024 * 1024 {
            return Err("连接请求过大".into());
        }
        let mut slot = self.0.lock().await;
        let _activity = scheduler::Activity::begin(false);
        // Keep the pipe out of the slot until a complete reply arrives. Never
        // replay a partially sent operation or deliver a stale reply to the next caller.
        let mut helper = match slot.take() {
            Some(mut active) => {
                if active.child.try_wait().map_err(message)?.is_none() {
                    active
                } else {
                    self.start(exe, home)?
                }
            }
            None => self.start(exe, home)?,
        };
        let mut reply = resident::exchange(&mut helper.child, &mut helper.pipe, &data).await?;
        if request["action"] == "search" && let Some(id) = request["progress_id"].as_str() {
            while let Some(progress) = reply.get("progress") {
                let _ = app.emit("library-search-progress", json!({
                    "id": id, "stage": progress["stage"], "library": progress["library"]
                }));
                reply = resident::read_reply(&mut helper.pipe).await?;
            }
        }
        if reply.get("result").is_none() && !reply["error"].is_string() {
            return Err("连接组件返回无效响应".into());
        }
        helper.expires = Instant::now() + IDLE;
        *slot = Some(helper);
        if let Some(error) = reply["error"].as_str() {
            return Err(error.to_owned());
        }
        Ok(reply["result"].take())
    }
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
    if action == "update-relay" {
        return state.update_relay(&exe, &root, &request).await;
    }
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
    let client = if action == "versions" {
        &state.probes
    } else {
        &state.operation
    };
    client.request(&app, &exe, &root, &request).await
}
