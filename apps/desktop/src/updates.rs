//! Store packages always update through Store. The standalone sidecar verifies
//! signed metadata and bytes. No renderer-controlled paths or URLs are executed.
use crate::{agent_setup, app_data, message, run_worker, worker};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{fs::OpenOptions, os::windows::fs::OpenOptionsExt, process::Command, sync::Mutex};
use tauri::{AppHandle, WebviewWindow};
use tokio::sync::oneshot;
use windows::{
    Services::Store::{StoreContext, StorePackageUpdateState},
    Win32::{Foundation::HWND, UI::Shell::IInitializeWithWindow},
    core::Interface,
};

const VERSION: &str = env!("CARGO_PKG_VERSION");
static READY: Mutex<Option<(String, String)>> = Mutex::new(None);
static OPERATION: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

async fn store(window: WebviewWindow, install: bool) -> Result<Value, String> {
    let hwnd = window.hwnd().map_err(message)?.0 as isize;
    let (tx, rx) = oneshot::channel();
    window
        .run_on_main_thread(move || {
            let start = || -> windows::core::Result<_> {
                let context = StoreContext::GetDefault()?;
                unsafe {
                    context
                        .cast::<IInitializeWithWindow>()?
                        .Initialize(HWND(hwnd as _))?
                };
                let query = context.GetAppAndOptionalStorePackageUpdatesAsync()?;
                Ok((context, query))
            };
            let _ = tx.send(start());
        })
        .map_err(message)?;
    let (context, query) = rx.await.map_err(message)?.map_err(message)?;
    // Only the agile operation crosses threads. Consume its result on the UI thread.
    let available = query
        .clone()
        .await
        .map_err(message)?
        .Size()
        .map_err(message)?
        > 0;
    if install && available {
        let (tx, rx) = oneshot::channel();
        window
            .run_on_main_thread(move || {
                let _ = tx.send(query.GetResults().and_then(|list| {
                    context.RequestDownloadAndInstallStorePackageUpdatesAsync(&list)
                }));
            })
            .map_err(message)?;
        let task = rx.await.map_err(message)?.map_err(message)?;
        let state = task
            .await
            .map_err(message)?
            .OverallState()
            .map_err(message)?;
        if state != StorePackageUpdateState::Completed {
            return Err("store".into());
        }
    }
    Ok(json!({"source":"store","newer":available && !install,"current":VERSION}))
}

fn launch(app: &AppHandle) -> Result<(), String> {
    let (file, hash) = READY.lock().map_err(message)?.take().ok_or("check")?;
    let path = app_data(app)?.join("updates").join(file);
    // Keep an open handle that denies writes and replacement through process creation.
    let mut input = OpenOptions::new()
        .read(true)
        .share_mode(1)
        .open(&path)
        .map_err(message)?;
    let mut digest = Sha256::new();
    std::io::copy(&mut input, &mut digest).map_err(message)?;
    if format!("{:x}", digest.finalize()) != hash {
        return Err("checksum".into());
    }
    Command::new(path)
        .args(["/P", "/UPDATE", "/R"])
        .spawn()
        .map_err(message)?;
    app.exit(0);
    Ok(())
}

#[tauri::command]
pub async fn software_update(
    app: AppHandle,
    window: WebviewWindow,
    action: String,
    source: String,
    expected: Option<String>,
) -> Result<Value, String> {
    let _lock = OPERATION.try_lock().map_err(message)?;
    let packaged = agent_setup::has_package_identity();
    if action == "channel" {
        return Ok(json!({"store":packaged,"current":VERSION}));
    }
    if packaged {
        if action == "open" {
            Command::new("explorer.exe")
                .arg("ms-windows-store://pdp/?ProductId=9NRRD306XKD9")
                .spawn()
                .map_err(message)?;
            return Ok(Value::Null);
        }
        if !matches!(action.as_str(), "check" | "install") {
            return Err("store".into());
        }
        return store(window, action == "install").await;
    }
    if action == "install" {
        return tauri::async_runtime::spawn_blocking(move || launch(&app))
            .await
            .map_err(message)?
            .map(|_| Value::Null);
    }
    if !matches!(source.as_str(), "sas207" | "github" | "auto") {
        return Err("source".into());
    }
    let exe = worker(&app)?.with_file_name("link").join("kb-link.exe");
    let mut args = vec![
        "update".into(),
        "--json".into(),
        "--source".into(),
        source.into(),
    ];
    match action.as_str() {
        "check" => args.push("--check".into()),
        "download" => {
            let v = expected.as_deref().ok_or("version")?;
            if v.len() > 24
                || v.split('.').count() != 3
                || !v.split('.').all(|s| s.parse::<u32>().is_ok())
            {
                return Err("version".into());
            }
            args.extend(["--expect".into(), v.into()]);
        }
        _ => return Err("action".into()),
    }
    *READY.lock().map_err(message)? = None;
    let (_guard, rx) = oneshot::channel();
    let result = run_worker(&exe, args, None, None, rx).await?;
    if result["current"] != VERSION {
        return Err("version".into());
    }
    if action == "download" {
        let v = expected.ok_or("version")?;
        let file = format!("heterokb-windows-x64-{v}-online-setup.exe");
        if result["newer"] != true || result["version"] != v || result["file"] != file {
            return Err("check".into());
        }
        let hash = result["sha256"].as_str().ok_or("checksum")?;
        *READY.lock().map_err(message)? = Some((file, hash.into()));
    }
    Ok(result)
}
