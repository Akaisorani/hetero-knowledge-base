//! Workspace-scoped trusted model adapters. The webview never receives connection secrets.
use super::{app_data, message, worker};
use serde::Deserialize;
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    ffi::OsString,
    path::{Path, PathBuf},
    process::Stdio,
    time::Duration,
};
use tauri::{AppHandle, Emitter};
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    process::{Child, ChildStdout, Command},
};

#[derive(Deserialize, PartialEq)]
pub struct Binding {
    id: String,
    digest: String,
    workspace: PathBuf,
}

#[derive(Deserialize)]
struct Connection {
    url: String,
    model: String,
    secret: String,
}

impl Connection {
    fn validate(&self) -> Result<(), String> {
        let port = self
            .url
            .strip_prefix("http://127.0.0.1:")
            .and_then(|s| s.strip_suffix("/v1"))
            .and_then(|s| s.parse::<u16>().ok())
            .unwrap_or(0);
        if port == 0
            || self.url != format!("http://127.0.0.1:{port}/v1")
            || !(32..=1024).contains(&self.secret.len())
            || !self.secret.bytes().all(|b| b.is_ascii_graphic())
            || self.model.trim().is_empty()
            || self.model.len() > 128
            || self.model.chars().any(char::is_control)
        {
            return Err("模型插件返回的本机连接无效".into());
        }
        Ok(())
    }
}

struct Service {
    binding: Binding,
    home: PathBuf,
    child: Child,
    output: BufReader<ChildStdout>,
    connection: Option<Connection>,
}
static SERVICE: tokio::sync::Mutex<Option<Service>> = tokio::sync::Mutex::const_new(None);

async fn resolve(kb: &Path, home: &Path, binding: &Binding) -> Result<PathBuf, String> {
    let command = Command::new(kb)
        .args(["plugin", "model-entry"])
        .arg(home)
        .arg(&binding.id)
        .arg(&binding.workspace)
        .arg(&binding.digest)
        .creation_flags(0x08000000)
        .kill_on_drop(true)
        .output();
    let result = tokio::time::timeout(Duration::from_secs(20), command)
        .await
        .map_err(|_| "验证模型插件超时")?
        .map_err(message)?;
    if !result.status.success() {
        return Err("无法验证模型插件。请检查文件和当前知识库的版本授权。".into());
    }
    let data: Value = serde_json::from_slice(&result.stdout).map_err(message)?;
    Ok(PathBuf::from(data["entry"].as_str().ok_or("插件入口无效")?))
}

impl Service {
    fn start(binding: Binding, home: PathBuf, entry: &Path) -> Result<Self, String> {
        let mut cmd = Command::new(entry);
        cmd.current_dir(entry.parent().ok_or("缺少插件目录")?)
            .env_clear();
        for name in [
            "SystemRoot",
            "WINDIR",
            "PATH",
            "PATHEXT",
            "TEMP",
            "TMP",
            "USERPROFILE",
            "LOCALAPPDATA",
            "APPDATA",
            "ProgramData",
            "SystemDrive",
            "COMSPEC",
        ] {
            if let Some(value) = std::env::var_os(name) {
                cmd.env(name, value);
            }
        }
        let mut child = cmd
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .creation_flags(0x08000000)
            .kill_on_drop(true)
            .spawn()
            .map_err(message)?;
        let output = BufReader::new(child.stdout.take().ok_or("无法连接插件")?);
        Ok(Self {
            binding,
            home,
            child,
            output,
            connection: None,
        })
    }

    async fn call(&mut self, window: &tauri::Window, mut request: Value) -> Result<Value, String> {
        request["version"] = 1.into();
        let mut data = serde_json::to_vec(&request).map_err(message)?;
        if data.len() > 65536 {
            return Err("插件请求过大".into());
        }
        data.push(b'\n');
        self.child
            .stdin
            .as_mut()
            .ok_or("插件已退出")?
            .write_all(&data)
            .await
            .map_err(message)?;
        let mut budget = 2 * 1024 * 1024;
        loop {
            let mut line = Vec::new();
            let n = (&mut self.output)
                .take(budget)
                .read_until(b'\n', &mut line)
                .await
                .map_err(message)?;
            if line.last() != Some(&b'\n') {
                return Err("插件响应过大或不完整".into());
            }
            budget -= n as u64;
            let mut result: Value =
                serde_json::from_slice(&line).map_err(|_| "插件响应不是有效 JSON")?;
            if result["version"] != 1 {
                return Err("插件协议版本不兼容".into());
            }
            if let Some(delta) = result["delta"].as_str() {
                if request["op"] != "preview" {
                    return Err("意外的插件增量".into());
                }
                window.emit("provider-delta", delta).map_err(message)?;
                continue;
            }
            if let Some(error) = result["error"].as_str() {
                return Ok(serde_json::json!({"error":error}));
            }
            let raw = result
                .get_mut("connection")
                .ok_or("缺少插件连接状态")?
                .take();
            if !raw.is_null() {
                let connection: Connection =
                    serde_json::from_value(raw).map_err(|_| "插件连接无效")?;
                connection.validate()?;
                if result["active"] != connection.model
                    || (request["op"] != "activate"
                        && self.connection.as_ref().is_none_or(|c| {
                            c.model != connection.model
                                || c.url != connection.url
                                || c.secret != connection.secret
                        }))
                {
                    return Err("请先确认并启用模型".into());
                }
                self.connection = Some(connection);
            } else {
                if !result["active"].is_null() {
                    return Err("插件缺少活动连接".into());
                }
                self.connection = None;
            }
            return Ok(result);
        }
    }
}

pub async fn stop(id: Option<&str>) {
    let mut slot = SERVICE.lock().await;
    if slot
        .as_ref()
        .is_some_and(|s| id.is_none_or(|id| id == s.binding.id))
    {
        if let Some(mut s) = slot.take() {
            // EOF lets packaged plugins close their server and clean temporary files.
            drop(s.child.stdin.take());
            let _ = tokio::time::timeout(Duration::from_secs(3), s.child.wait()).await;
        }
    }
}

#[tauri::command]
pub async fn model_provider(
    app: AppHandle,
    window: tauri::Window,
    binding: Option<Binding>,
    request: Value,
) -> Result<Value, String> {
    if request["op"] == "disconnect" {
        stop(None).await;
        return Ok(Value::Null);
    }
    if request["op"] == "activate" && forced_connection(&app_data(&app)?.join("plugins")) {
        return Ok(serde_json::json!({"error":"检测到强制企业连接，请先停用它再启用插件。"}));
    }
    let mut binding = binding.ok_or("请选择模型插件")?;
    binding.workspace = std::fs::canonicalize(&binding.workspace).map_err(message)?;
    let mut slot = SERVICE.lock().await;
    let home = app_data(&app)?.join("plugins");
    let entry = resolve(&worker(&app)?, &home, &binding).await?;
    if slot.as_ref().is_none_or(|s| s.binding != binding) {
        if request["op"] != "status" {
            return Err("请重新选择已授权的模型插件".into());
        }
        *slot = Some(Service::start(binding, home, &entry)?);
    }
    let result = tokio::time::timeout(
        Duration::from_secs(180),
        slot.as_mut().unwrap().call(&window, request),
    )
    .await;
    match result {
        Ok(Ok(data)) => Ok(data),
        failure => {
            *slot = None;
            Err(match failure {
                Ok(Err(reason)) => reason,
                _ => "模型插件响应超时".to_owned(),
            })
        }
    }
}

fn forced_connection(home: &Path) -> bool {
    std::env::var_os("KB_ENTERPRISE_MODEL_CONFIG").is_some()
        || home
            .parent()
            .is_some_and(|p| p.join("enterprise-model.json").exists())
}

pub async fn configure(cmd: &mut Command, kb: &Path, args: &[OsString]) -> Result<bool, String> {
    let workspace = match args.first().and_then(|s| s.to_str()) {
        Some("__maintain-facts" | "__maintain-slides") => args.get(1),
        Some(
            "ask" | "answer" | "memory-curate" | "index-agent" | "visual-answer"
            | "multimodal-search" | "ingest" | "discover-formats",
        ) => args[1..]
            .chunks_exact(2)
            .find(|pair| pair[0] == "--data-dir")
            .map(|p| &p[1]),
        _ => return Ok(false),
    };
    let mut slot = SERVICE.lock().await;
    let Some(service) = slot.as_mut() else {
        return Ok(false);
    };
    let Some(connection) = &service.connection else {
        return Ok(false);
    };
    if std::fs::canonicalize(workspace.ok_or("模型请求缺少知识库")?).map_err(message)?
        != service.binding.workspace
    {
        return Err("模型插件仅对已授权的知识库生效，请重新选择连接".into());
    }
    if service.child.try_wait().map_err(message)?.is_some() {
        return Err("模型插件已退出，请重新登录".into());
    }
    resolve(kb, &service.home, &service.binding).await?;
    if forced_connection(&service.home) {
        return Err("检测到强制企业连接，请先切回原有连接".into());
    }
    cmd.env(
        "KB_LLM_PROFILE",
        format!(
            "provider-{:x}",
            Sha256::digest(connection.secret.as_bytes())
        ),
    )
    .env("KB_LLM_API_URL", &connection.url)
    .env("KB_LLM_PROTOCOL", "chat_completions")
    .env("KB_LLM_MODEL", &connection.model)
    .env("KB_LLM_API_KEY", &connection.secret);
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn require_local_endpoint_and_session_key() {
        let mut c = Connection {
            url: "http://127.0.0.1:23456/v1".into(),
            secret: "a".repeat(40),
            model: "sample".into(),
        };
        assert!(c.validate().is_ok());
        for url in [
            "https://example.org/v1",
            "http://127.0.0.1:1@other/v1",
            "http://127.0.0.1:0/v1",
            "http://localhost:123/v1",
        ] {
            c.url = url.into();
            assert!(c.validate().is_err());
        }
    }
}
