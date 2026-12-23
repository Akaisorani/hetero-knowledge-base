use super::{WorkerOptions, app_data, message, run_worker, worker};
use std::{fs, path::Path};
use tauri::AppHandle;
use tokio::sync::oneshot;

pub(super) fn preferences(root: &Path) -> serde_json::Value {
    serde_json::json!({
        "vision": !root.join("vision.disabled").is_file(),
        "speech": !root.join("speech.disabled").is_file(),
    })
}

#[tauri::command]
pub(super) fn set_local_model_enabled(
    app: AppHandle,
    model: String,
    enabled: bool,
) -> Result<(), String> {
    if !matches!(model.as_str(), "vision" | "speech") {
        return Err("未知的可选模型".into());
    }
    let root = app_data(&app)?.join("models");
    let path = root.join(format!("{model}.disabled"));
    if enabled {
        match fs::remove_file(path) {
            Err(err) if err.kind() != std::io::ErrorKind::NotFound => Err(message(err)),
            _ => Ok(()),
        }
    } else {
        fs::create_dir_all(root).map_err(message)?;
        fs::write(path, []).map_err(message)
    }
}

/// Dedicated child, independent of both the directory scan queue and the warm index worker.
/// The CLI takes a cross-process lock per model and checks the cache again after acquiring it.
#[tauri::command]
pub(super) async fn prepare_local_model(
    app: AppHandle,
    model: String,
    directory: Option<std::path::PathBuf>,
) -> Result<serde_json::Value, String> {
    let args = match (model.as_str(), directory) {
        ("e5", Some(path)) => vec![
            "model-prepare".into(), "--for-index".into(), "--model-dir".into(), path.into(),
        ],
        ("e5" | "vision" | "speech" | "status", None) => vec!["model-install".into(), model.into()],
        _ => return Err("未知的本地模型".into()),
    };
    let (_sender, receiver) = oneshot::channel();
    run_worker(
        &worker(&app)?,
        args,
        None,
        Some(WorkerOptions {
            manifests: None,
            progress: Some(&app),
            background: true,
            parser: false,
        }),
        receiver,
    )
    .await
}
