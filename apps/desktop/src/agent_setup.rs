use std::{
    fs,
    io::Write,
    path::{Path, PathBuf},
    sync::Mutex,
};

use serde::Deserialize;
use serde_json::{Value, json};
use tauri::AppHandle;

use crate::{app_data, message, worker};

const QUERY_SKILL: &[u8] = include_bytes!("../../../integrations/skills/heterokb-query/SKILL.md");
static CONNECTION_LOCK: Mutex<()> = Mutex::new(());

pub(crate) fn has_package_identity() -> bool {
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetCurrentPackageFullName(length: *mut u32, name: *mut u16) -> i32;
    }
    let mut length = 0;
    // ERROR_INSUFFICIENT_BUFFER is the documented probe result for a packaged app.
    (unsafe { GetCurrentPackageFullName(&mut length, std::ptr::null_mut()) }) == 122
}

fn store_aliases() -> Option<(PathBuf, PathBuf)> {
    let local = PathBuf::from(std::env::var_os("LOCALAPPDATA")?);
    if !local.is_absolute() {
        return None;
    }
    let bin = local.join("Microsoft/WindowsApps");
    let worker = bin.join("heterokb-kb.exe");
    let bridge = bin.join("kb-agent-bridge.exe");
    (worker.is_file() && bridge.is_file()).then_some((worker, bridge))
}

fn save(path: &Path, bytes: &[u8]) -> Result<(), String> {
    let temporary = path.with_extension("writing");
    fs::write(&temporary, bytes).map_err(message)?;
    fs::rename(&temporary, path).map_err(message)
}

fn save_json(path: &Path, data: serde_json::Value) -> Result<(), String> {
    save(path, &serde_json::to_vec_pretty(&data).map_err(message)?)
}

#[tauri::command]
pub async fn agent_connection(
    app: AppHandle,
    workspace: PathBuf,
    action: ConnectionAction,
    capture_root: Option<PathBuf>,
) -> Result<serde_json::Value, String> {
    let data = app_data(&app)?;
    tauri::async_runtime::spawn_blocking(move || {
        let _guard = CONNECTION_LOCK.lock().map_err(message)?;
        let profile = data.join("agent-connection.json");
        let marketplace = data.join("host-marketplace");
        let paused = data.join("host-access-paused");
        let zip=marketplace.join("heterokb-local.zip");
        let runtime=std::path::absolute(worker(&app)?).map_err(message)?;
        // Let the lightweight plugin find the active sidecar even before the first index.
        let link=runtime.with_file_name("link").join("kb-link.exe");
        let locator=data.join("knowledge-link-runtime.json");
        if link.is_file() && fs::read(&locator).ok().and_then(|bytes| serde_json::from_slice::<Value>(&bytes).ok())
            .is_none_or(|saved| saved["path"]!=json!(link)) {
            save_json(&locator,json!({"path":link}))?;
        }
        let packaged = has_package_identity();
        let aliases = packaged.then(store_aliases).flatten();
        let (kb, bridge) = if let Some(pair) = aliases.as_ref() {
            pair.clone()
        } else {
            (runtime.clone(), bundled_bridge(&runtime)?)
        };
        let mut hooks_installed = None;
        match action {
            ConnectionAction::Show => (),
            ConnectionAction::Ensure | ConnectionAction::Resume => {
                let resume=matches!(action,ConnectionAction::Resume);
                if resume && !workspace.join(".knowledge-workspace").is_file() {
                    return Err("当前知识库需要先完成一次来源索引。".into());
                }
                if (resume || !paused.is_file()) && workspace.is_absolute() && workspace.join(".knowledge-workspace").is_file() {
                    let mut saved=connection_profile(&profile)?;
                    let previous = fs::read(&paused).unwrap_or_default();
                    let paused_profile: Value = serde_json::from_slice(&previous).unwrap_or(Value::Null);
                    let allow_write = saved["allow_write"].as_bool().unwrap_or_else(|| {
                        paused_profile["allow_write"].as_bool()
                            .unwrap_or_else(|| previous == b"write" || !paused.is_file())
                    });
                    if configured_for(&workspace,&saved) {
                        if saved["kb_path"] != json!(kb) {
                            saved["kb_path"] = json!(kb);
                            save_json(&profile, saved)?;
                        }
                    } else {
                        fs::create_dir_all(&data).map_err(message)?;
                        let mut next = json!({
                            "version":1,"workspace_id":"desktop","scope_id":"desktop","principal_id":"local-user",
                            "data_dir":workspace,"kb_path":kb,"whole_workspace":true,"allow_excerpts":true,
                            "allow_sql":true,"allow_model":false,"allow_write":allow_write,"allow_memory":true
                        });
                        if resume && allow_write && configured_for(&workspace, &paused_profile)
                            && let Some(root) = paused_profile["auto_capture_root"].as_str()
                            && Path::new(root).is_dir()
                        {
                            next["auto_capture_root"] = json!(root);
                        }
                        save_json(&profile, next)?;
                    }
                    if resume && paused.is_file() { fs::remove_file(&paused).map_err(message)?; }
                    if !marketplace_ready(&marketplace,&profile,&bridge) {
                        package_chatgpt(&marketplace,&bridge,&profile)?;
                    }
                }
            }
            ConnectionAction::Revoke => {
                fs::create_dir_all(&data).map_err(message)?;
                let saved = connection_profile(&profile)?;
                if saved.is_object() || !paused.exists() {
                    save_json(&paused, json!({
                        "allow_write":saved["allow_write"].as_bool().unwrap_or(false),
                        "data_dir":saved["data_dir"],"auto_capture_root":saved["auto_capture_root"]
                    }))?;
                }
                if profile.is_file() { fs::remove_file(&profile).map_err(message)?; }
            }
            ConnectionAction::ConfigureCapture => {
                let mut saved = connection_profile(&profile)?;
                if paused.is_file() || !configured_for(&workspace, &saved) {
                    return Err("请先启用当前知识库的本机插件连接。".into());
                }
                if let Some(root) = capture_root {
                    if !can_capture(&saved) {
                        return Err("自动沉淀需要此连接允许写入和保存记忆。".into());
                    }
                    if !root.is_absolute() || !root.is_dir() {
                        return Err("请选择现有的项目文件夹。".into());
                    }
                    saved["auto_capture_root"] = json!(root.canonicalize().map_err(message)?);
                } else if let Some(fields) = saved.as_object_mut() {
                    fields.remove("auto_capture_root");
                }
                save_json(&profile, saved)?;
            }
            ConnectionAction::InstallCaptureHooks => {
                let saved = connection_profile(&profile)?;
                if paused.is_file() || !configured_for(&workspace, &saved) || !can_capture(&saved) {
                    return Err("请先在当前知识库启用宿主自动沉淀。".into());
                }
                let project = saved["auto_capture_root"].as_str().map(Path::new)
                    .ok_or("请先选择项目文件夹并启用自动沉淀。")?;
                let hooks = codex_capture_hooks(&bridge, &profile)?;
                hooks_installed = Some(install_hooks(project, &hooks)?);
            }
        }
        let saved = connection_profile(&profile)?;
        let dsh=runtime.with_file_name("dsh-heterokb-1.3.3.tgz");
        let ready=marketplace_ready(&marketplace,&profile,&bridge);
        let current = configured_for(&workspace, &saved);
        let capture_allowed = current && !paused.is_file() && can_capture(&saved);
        let capture_project = if current { saved["auto_capture_root"].clone() } else { Value::Null };
        let capture_hooks = if capture_allowed && capture_project.is_string() {
            codex_capture_hooks(&bridge, &profile).ok()
        } else { None };
        Ok(json!({"workspace":saved["data_dir"], "current":current, "paused":paused.is_file(),
            "allow_write":saved["allow_write"], "marketplace":ready.then_some(marketplace),
            "zip":(ready && zip.is_file()).then_some(zip),"dsh":dsh.is_file().then_some(dsh),
            "capture_allowed":capture_allowed,"capture_root":capture_project,"capture_hooks":capture_hooks,"hooks_installed":hooks_installed,
            "store_package":packaged,"store_aliases":aliases.is_some()}))
    }).await.map_err(message)?
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ConnectionAction {
    Show,
    Ensure,
    Resume,
    Revoke,
    ConfigureCapture,
    InstallCaptureHooks,
}

fn can_capture(profile: &Value) -> bool {
    profile["allow_write"] == true && profile["allow_memory"] == true
}

fn codex_capture_hooks(bridge: &Path, profile: &Path) -> Result<Value, String> {
    let shell_path = |path: &Path| -> Result<String, String> {
        let path = path.to_str().filter(|s| !s.contains(['%', '!', '"', '\r', '\n', '^']))
            .ok_or("桥接程序或配置路径含有命令行无法安全转义的字符。")?;
        Ok(path.into())
    };
    let command = format!("cmd.exe /d /c call \"{}\" --agent-capture codex \"{}\"",
        shell_path(bridge)?, shell_path(profile)?);
    let handler = |background| json!({"type":"command","command":command,"commandWindows":command,"timeout":15,"async":background});
    Ok(json!({"hooks":{
        "UserPromptSubmit":[{"hooks":[handler(false)]}],
        "PreToolUse":[{"matcher":"Bash|exec_command|shell_command","hooks":[handler(false)]}],
        "PostToolUse":[{"matcher":"Bash|exec_command|shell_command|apply_patch|Edit|Write","hooks":[handler(false)]}],
        "Stop":[{"hooks":[handler(false)]}],
        "SessionStart":[{"matcher":"startup|resume","hooks":[handler(true)]}]
    }}))
}

fn install_hooks(root: &Path, hooks: &Value) -> Result<PathBuf, String> {
    let root = root.canonicalize().map_err(message)?;
    let dir = root.join(".codex");
    fs::create_dir_all(&dir).map_err(message)?;
    if dir.canonicalize().map_err(message)? != dir {
        return Err("项目的 .codex 目录指向其他位置。请复制 Codex 配置并在目标位置合并。".into());
    }
    let path = dir.join("hooks.json");
    if let Ok(metadata) = fs::symlink_metadata(&path) {
        if metadata.is_file() && !metadata.file_type().is_symlink()
            && let Ok(existing) = connection_profile(&path)
        {
            if existing == *hooks {
                return Ok(path);
            }
            let mut previous = hooks.clone();
            if let Some(entries) = previous["hooks"].as_object_mut() {
                entries.remove("PreToolUse");
            }
            previous["hooks"]["PostToolUse"][0]["matcher"] = json!("Bash|exec_command|shell_command");
            previous["hooks"]["PostToolUse"][0]["hooks"][0]["async"] = json!(true);
            previous["hooks"]["Stop"][0]["hooks"][0]["async"] = json!(true);
            if existing == previous {
                save_json(&path, hooks.clone())?;
                return Ok(path);
            }
        }
        return Err("项目已有 Codex 钩子。请用「复制 Codex 配置」取得可合并的配置。".into());
    }
    let bytes = serde_json::to_vec_pretty(hooks).map_err(message)?;
    let mut file = fs::OpenOptions::new().write(true).create_new(true).open(&path).map_err(message)?;
    file.write_all(&bytes).map_err(message)?;
    file.sync_all().map_err(message)?;
    Ok(path)
}

fn marketplace_ready(root: &Path, profile: &Path, bridge: &Path) -> bool {
    root.join(".agents/plugins/marketplace.json").is_file()
        && root
            .join("plugins/heterokb/.codex-plugin/plugin.json")
            .is_file()
        && root.join("heterokb-local.zip").is_file()
        && fs::read(root.join("plugins/heterokb/skills/heterokb-query/SKILL.md"))
            .is_ok_and(|saved| saved == QUERY_SKILL)
        && connection_profile(&root.join("plugins/heterokb/.mcp.json")).is_ok_and(|value| {
            let server = &value["mcpServers"]["heterokb"];
            server["command"] == json!(bridge)
                && server["cwd"] == json!(bridge.parent())
                && server["args"] == json!(["--desktop-profile", profile])
        })
}

fn bundled_bridge(kb: &Path) -> Result<PathBuf, String> {
    let bridge = kb.with_file_name("kb-agent-bridge.exe");
    if !bridge.is_file() {
        return Err("安装缺少 Agent 连接组件，请重新安装 Hetero KB。".into());
    }
    Ok(bridge)
}

fn connection_profile(path: &Path) -> Result<Value, String> {
    match fs::read(path) {
        Ok(bytes) => serde_json::from_slice(&bytes).map_err(message),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(Value::Null),
        Err(error) => Err(message(error)),
    }
}

fn configured_for(workspace: &Path, saved: &Value) -> bool {
    let Some(registered) = saved["data_dir"].as_str() else {
        return false;
    };
    if workspace == Path::new(registered) {
        return true;
    }
    workspace.canonicalize().is_ok_and(|canonical| {
        Path::new(registered)
            .canonicalize()
            .is_ok_and(|old| old == canonical)
    })
}

fn package_chatgpt(marketplace: &Path, bridge: &Path, profile: &Path) -> Result<(), String> {
    let plugin = marketplace.join("plugins/heterokb");
    for sub in [
        marketplace.join(".agents/plugins"),
        plugin.join(".codex-plugin"),
        plugin.join("skills/heterokb-query"),
    ] {
        fs::create_dir_all(sub).map_err(message)?;
    }
    // This private marketplace is generated per machine. Legacy Codex hosts
    // can leave PLUGIN_ROOT literal in both the executable and working directory.
    let runtime = bridge.parent().ok_or("找不到 Agent 连接组件目录。")?;
    save_json(
        &plugin.join(".mcp.json"),
        json!({"mcpServers":{"heterokb":{
            "type":"stdio", "command":bridge,
            "args":["--desktop-profile",profile], "cwd":runtime
        }}}),
    )?;
    save_json(
        &plugin.join(".codex-plugin/plugin.json"),
        json!({
            "name":"heterokb", "version":env!("CARGO_PKG_VERSION"),
            "description":"Query and cite the connected local Hetero KB workspace.",
            "skills":"./skills/", "mcpServers":"./.mcp.json", "requires_local_executor":true
        }),
    )?;
    save(&plugin.join("skills/heterokb-query/SKILL.md"), QUERY_SKILL)?;
    save_json(
        &marketplace.join(".agents/plugins/marketplace.json"),
        json!({
            "name":"heterokb-local", "plugins":[{"name":"heterokb", "source":{"source":"local", "path":"./plugins/heterokb"},
                "policy":{"installation":"AVAILABLE", "authentication":"ON_INSTALL"}}]
        }),
    )?;
    let tar = std::env::var_os("SystemRoot")
        .map(PathBuf::from)
        .ok_or("找不到 Windows 系统目录")?
        .join("System32/tar.exe");
    use std::os::windows::process::CommandExt;
    let staged = marketplace.join("heterokb-local.writing.zip");
    let output = std::process::Command::new(tar)
        .creation_flags(0x08000000)
        .arg("-caf")
        .arg(&staged)
        .current_dir(marketplace)
        .args([
            ".agents/plugins/marketplace.json",
            "plugins/heterokb/.codex-plugin/plugin.json",
            "plugins/heterokb/.mcp.json",
            "plugins/heterokb/skills/heterokb-query/SKILL.md",
        ])
        .output()
        .map_err(message)?;
    if !output.status.success() {
        return Err(format!(
            "无法创建本机插件 ZIP · {}",
            String::from_utf8_lossy(&output.stderr)
        ));
    }
    fs::rename(staged, marketplace.join("heterokb-local.zip")).map_err(message)?;
    Ok(())
}

/// Local plugin connection only. Never accept a profile or executable from the webview.
#[tauri::command]
pub async fn project_memory(
    app: AppHandle,
    curate: Option<bool>,
    handbook: Option<bool>,
    workspace: PathBuf,
    query: Option<String>,
    object_id: Option<String>,
    file_version: Option<i64>,
) -> Result<Value, String> {
    let data = app_data(&app)?;
    let path = data.join("agent-connection.json");
    let profile = connection_profile(&path)?;
    let permitted = |saved: &Value| {
        !data.join("host-access-paused").exists()
            && configured_for(&workspace, saved)
            && saved["allow_memory"] == true
            && saved["allow_excerpts"] == true
    };
    let maintenance = query.is_none() && object_id.is_none() && !handbook.unwrap_or(false);
    if !permitted(&profile) || !workspace.join("agent-records.sqlite3").is_file() {
        return Ok(Value::Null);
    }
    let engine = worker(&app)?;
    let input = json!({
        "handbook":handbook.unwrap_or(false),
        "workspace":workspace,"query":query,"maintenance":maintenance,
        "object_id":object_id,"file_version":file_version
    });
    let (_sender,cancel) = tokio::sync::oneshot::channel();
    let options = super::WorkerOptions {
        manifests: None,
        progress: None,
        background: true,
        parser: false,
    };
    let result = if curate.unwrap_or(false) {
        if !maintenance || profile["allow_write"] != true {
            return Err("整理记忆需要当前知识库的写入权限。".into());
        }
        super::run_worker(&engine, vec!["memory-curate".into(),
            "--profile".into(), path.clone().into_os_string(),
            "--data-dir".into(), workspace.clone().into_os_string(),
            "--share-memory".into(), "yes".into()], None, Some(options), cancel).await?
    } else {
        let bridge = bundled_bridge(&engine)?;
        super::run_worker(&bridge,
            vec!["--desktop-memory".into(),path.clone().into_os_string()],
            Some(input.to_string()),Some(options),cancel).await?
    };
    if !permitted(&connection_profile(&path)?) {
        return Err("知识库连接已更改，请重新检索。".into());
    }
    Ok(result)
}
