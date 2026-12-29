//! Keep one workspace scheduler alive independently of the remote link client.
use crate::{app_data, background_scan, message, resident, worker};
use serde_json::Value;
use std::{os::windows::io::OwnedHandle, path::PathBuf, process::Stdio};
use tauri::{AppHandle, State};
use tokio::{
    io::BufReader,
    process::{Child, ChildStdout, Command},
    sync::Mutex,
};

type Binding = (PathBuf, Option<PathBuf>, bool);

struct Service {
    binding: Binding,
    child: Child,
    pipe: BufReader<ChildStdout>,
    _job: OwnedHandle,
}

#[derive(Default)]
pub struct Connectors(Mutex<Option<Service>>);

fn start(app: &AppHandle, binding: Binding) -> Result<Service, String> {
    let kb = worker(app)?;
    let helper = kb.with_file_name("link").join("kb-link.exe");
    if !helper.is_file() {
        return Err("缺少连接器服务，请安装包含 kb-link 的完整包。".into());
    }
    let mut cmd = Command::new(&helper);
    cmd.arg("connector")
        .arg("--home")
        .arg(app_data(app)?)
        .arg("--kb")
        .arg(&kb)
        .arg("--workspace")
        .arg(&binding.0);
    if binding.2 {
        cmd.arg("--test-embedding");
    } else if let Some(model) = &binding.1 {
        cmd.arg("--model-dir").arg(model);
    }
    let mut child = cmd
        .arg("stdio")
        .current_dir(kb.parent().ok_or("缺少查询组件目录")?)
        .creation_flags(0x08000000)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .kill_on_drop(true)
        .spawn()
        .map_err(message)?;
    let job = background_scan::own_process(&child, false).map_err(message)?;
    let pipe = BufReader::new(child.stdout.take().ok_or("连接器服务启动失败")?);
    Ok(Service {
        binding,
        child,
        pipe,
        _job: job,
    })
}

#[tauri::command]
pub async fn connector(
    app: AppHandle,
    state: State<'_, Connectors>,
    workspace: PathBuf,
    model: Option<PathBuf>,
    test_model: bool,
    request: Value,
) -> Result<Value, String> {
    if !workspace.is_absolute() {
        return Err("请指定知识库绝对路径".into());
    }
    let mut data = serde_json::to_vec(&request).map_err(message)?;
    data.push(b'\n');
    if data.len() > 1024 * 1024 {
        return Err("连接器请求过大".into());
    }
    let binding = (workspace, model, test_model);
    let mut slot = state.0.lock().await;
    let mut service = match slot.take() {
        Some(mut s) if s.binding == binding && s.child.id().is_some() => {
            if s.child.try_wait().map_err(message)?.is_none() {
                s
            } else {
                start(&app, binding)?
            }
        }
        other => {
            drop(other);
            start(&app, binding)?
        }
    };
    let mut reply = resident::exchange(&mut service.child, &mut service.pipe, &data).await?;
    *slot = Some(service);
    if let Some(reason) = reply["error"].as_str() {
        return Err(reason.into());
    }
    Ok(reply["result"].take())
}
