use super::*;
use sha2::{Digest, Sha256};

#[derive(Default)]
pub(crate) struct Cloud(tokio::sync::Mutex<()>);

#[tauri::command]
pub(crate) async fn object_storage(
    app: AppHandle,
    state: State<'_, Cloud>,
    mut request: serde_json::Value,
) -> Result<serde_json::Value, String> {
    let _guard = state
        .0
        .try_lock()
        .map_err(|_| "对象存储正在执行其他操作，请稍后重试。")?;
    let kb = worker(&app)?;
    let helper = kb.with_file_name("cloud").join("kb-storage.exe");
    if !helper.is_file() {
        return Err("未安装对象存储组件，请使用包含该组件的 Windows 安装包。".into());
    }
    if request["model_dir"].is_null() {
        request["model_dir"] = serde_json::json!(app_defaults(&app)?.model);
    }
    let body = serde_json::to_string(&request).map_err(message)?;
    if body.len() > 65536 {
        return Err("请求过大。".into());
    }
    let (_tx, rx) = oneshot::channel();
    let parser = request["action"] == "metadata_catalog";
    if parser {
        let root = PathBuf::from(request["root"].as_str().ok_or("请选择目录")?).canonicalize().map_err(message)?;
        if root.iter().any(|component| component.eq_ignore_ascii_case(".git")) {
            return Err("不能扫描 Git 内部目录，请选择仓库工作目录。".into());
        }
    }
    let operation = run_worker(
        &helper,
        vec![app_data(&app)?.join("storage").into(), kb.into()],
        Some(body),
        parser.then_some(WorkerOptions {
            manifests: None,
            progress: None,
            background: true,
            parser: true,
        }),
        rx,
    );
    let output = if parser {
        tokio::time::timeout(std::time::Duration::from_secs(600), operation)
            .await
            .map_err(|_| "格式分析超时，任务已停止。请缩小目录并重试。".to_string())?
            .map_err(|_| {
                "格式分析进程未完成。请检查资源限额和组件，或缩小目录后重试。".to_string()
            })?
    } else {
        operation
            .await
            .map_err(|_| "存储组件未能完成操作，请检查安装文件。".to_string())?
    };
    if let Some(e) = output["error"].as_str() {
        return Err(e.to_string());
    }
    Ok(output)
}

// Desktop-only metadata. Never accept device grants, keys or paths in a project.
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Project {
    id: String,
    name: String,
    members: Vec<String>,
    refs: Vec<Citation>,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Citation {
    id: String,
    version: i64,
    source: String,
    label: String,
}

fn validate(items: &[Project]) -> Result<String, String> {
    let json = serde_json::to_string(items).map_err(message)?;
    if json.len() > 4 * 1024 * 1024
        || items.iter().any(|p| {
            !p.id.starts_with("project:")
                || p.name.trim().is_empty()
                || !(1..=16).contains(&p.members.len())
                || p.refs.len() > 100
                || p.refs.iter().any(|r| r.version < 1 || r.id.is_empty())
        })
    {
        return Err("项目定义或收藏格式有误。".into());
    }
    Ok(format!("{:x}", Sha256::digest(json.as_bytes())))
}

pub(crate) fn read_projects(path: &Path) -> Result<Vec<Project>, String> {
    let file = path.join("desktop-projects.json");
    if !file.try_exists().map_err(message)? {
        return Ok(vec![]);
    }
    if file.is_symlink() || file.metadata().map_err(message)?.len() > 5 * 1024 * 1024 {
        return Err("项目备份无效。".into());
    }
    let (digest, items): (String, Vec<Project>) =
        serde_json::from_slice(&fs::read(file).map_err(message)?).map_err(message)?;
    if validate(&items)? != digest {
        return Err("项目收藏校验失败。".into());
    }
    Ok(items)
}

pub(crate) fn save_projects(path: &Path, items: &[Project]) -> Result<(), String> {
    if items.is_empty() {
        return Ok(());
    }
    let bytes = serde_json::to_vec(&(validate(items)?, items)).map_err(message)?;
    let mut file = fs::File::create_new(path.join("desktop-projects.json")).map_err(message)?;
    file.write_all(&bytes)
        .and_then(|_| file.sync_all())
        .map_err(message)
}
