use super::{WorkerOptions, app_data, message, run_worker, worker};
use serde_json::{Value, json};
use std::{
    os::windows::process::CommandExt,
    path::PathBuf,
    process::Command,
    sync::atomic::{AtomicBool, Ordering::Relaxed},
};
use tauri::AppHandle;
use tokio::sync::oneshot;

static BOOST: AtomicBool = AtomicBool::new(true);
static QUIET: AtomicBool = AtomicBool::new(false);

#[repr(C)]
struct LastInput {
    size: u32,
    tick: u32,
}
#[repr(C)]
#[derive(Default)]
struct Power {
    ac: u8,
    flags: u8,
    percent: u8,
    saver: u8,
    left: u32,
    full: u32,
}
#[link(name = "user32")]
unsafe extern "system" {
    fn GetLastInputInfo(i: *mut LastInput) -> i32;
}
#[link(name = "kernel32")]
unsafe extern "system" {
    fn GetTickCount() -> u32;
    fn GetSystemPowerStatus(p: *mut Power) -> i32;
}
#[link(name = "shell32")]
unsafe extern "system" {
    fn SHQueryUserNotificationState(state: *mut i32) -> i32;
}

fn state(
    ac: u8,
    saver: bool,
    presenting: bool,
    away: u32,
    manual: bool,
    boost: bool,
) -> (bool, bool) {
    let quiet = manual || ac == 0 || saver || presenting;
    (quiet, !quiet && ac == 1 && boost && away >= 300_000)
}
pub fn load_state() -> (bool, bool) {
    let mut power = Power {
        ac: 255,
        ..Default::default()
    };
    let mut input = LastInput { size: 8, tick: 0 };
    let mut notification = 0;
    unsafe {
        if GetSystemPowerStatus(&mut power) == 0 {
            power.ac = 255;
        }
        let away = if GetLastInputInfo(&mut input) != 0 {
            GetTickCount().wrapping_sub(input.tick)
        } else {
            0
        };
        let presenting =
            SHQueryUserNotificationState(&mut notification) == 0 && matches!(notification, 3 | 4);
        state(
            power.ac,
            power.saver == 1,
            presenting,
            away,
            QUIET.load(Relaxed),
            BOOST.load(Relaxed),
        )
    }
}
#[tauri::command]
pub fn activity_options(boost: Option<bool>, quiet: Option<bool>) -> Value {
    if let Some(v) = boost {
        BOOST.store(v, Relaxed);
    }
    if let Some(v) = quiet {
        QUIET.store(v, Relaxed);
    }
    let (low, away) = load_state();
    json!({"low":low,"away":away})
}

#[tauri::command]
pub async fn library_action(app: AppHandle, request: Value) -> Result<Value, String> {
    let input = serde_json::to_string(&request).map_err(message)?;
    if input.len() > 65536 {
        return Err("请求过大".into());
    }
    let (_tx, rx) = oneshot::channel();
    let priority = request["action"] == "priority";
    run_worker(
        &worker(&app)?,
        vec!["__library-action".into()],
        Some(input),
        priority.then_some(WorkerOptions {
            manifests: None,
            progress: Some(&app),
            background: true,
            parser: false,
        }),
        rx,
    )
    .await
}

#[tauri::command]
pub async fn open_original(
    app: AppHandle,
    workspace: PathBuf,
    object_id: String,
    version: i64,
) -> Result<String, String> {
    let (_tx, rx) = oneshot::channel();
    let value = run_worker(
        &worker(&app)?,
        vec![
            "evidence".into(),
            "--data-dir".into(),
            workspace.into(),
            "--object-id".into(),
            object_id.into(),
            "--file-version".into(),
            version.to_string().into(),
        ],
        None,
        None,
        rx,
    )
    .await?;
    if value["status"] != "current" {
        return Err("引用已变化，请重新检索。".into());
    }
    let src = &value["source"];
    let path = PathBuf::from(src["path"].as_str().ok_or("原件不可用")?);
    if !path.is_absolute() || !path.is_file() || path.starts_with(app_data(&app)?.join("catalogs"))
    {
        return Err("仅支持已核验的本机原件。".into());
    }
    let ext = path
        .extension()
        .unwrap_or_default()
        .to_string_lossy()
        .to_lowercase();
    let code = matches!(
        ext.as_str(),
        "rs" | "js"
            | "ts"
            | "java"
            | "cpp"
            | "c"
            | "h"
            | "hpp"
            | "cc"
            | "py"
            | "sql"
            | "md"
            | "tex"
            | "json"
            | "jsonl"
            | "txt"
    );
    let local = std::env::var_os("LOCALAPPDATA").map(PathBuf::from);
    let programs = std::env::var_os("ProgramFiles").map(PathBuf::from);
    if code {
        let editor = local
            .as_ref()
            .map(|d| d.join("Programs/Microsoft VS Code/Code.exe"))
            .into_iter()
            .chain(
                programs
                    .as_ref()
                    .map(|d| d.join("Microsoft VS Code/Code.exe")),
            )
            .find(|p| p.is_file());
        if let Some(editor) = editor {
            Command::new(editor)
                .arg("--goto")
                .arg(format!(
                    "{}:{}",
                    path.display(),
                    src["start_line"].as_u64().unwrap_or(1)
                ))
                .spawn()
                .map_err(message)?;
        } else {
            Command::new(system("notepad.exe")?)
                .arg(path)
                .spawn()
                .map_err(message)?;
        }
        return Ok("已打开文本原件".into());
    }
    if ext == "pdf"
        && let Some(reader) = local
            .as_ref()
            .map(|d| d.join("SumatraPDF/SumatraPDF.exe"))
            .into_iter()
            .chain(
                programs
                    .as_ref()
                    .map(|d| d.join("SumatraPDF/SumatraPDF.exe")),
            )
            .find(|p| p.is_file())
    {
        Command::new(reader)
            .arg("-page")
            .arg(src["page"].as_u64().unwrap_or(1).to_string())
            .arg(path)
            .spawn()
            .map_err(message)?;
        return Ok("已按页码打开 PDF".into());
    }
    if matches!(
        ext.as_str(),
        "mp4"
            | "mp3"
            | "wav"
            | "mkv"
            | "m4a"
            | "mov"
            | "webm"
            | "flac"
            | "ogg"
            | "opus"
            | "aac"
            | "m4v"
    ) && let Some(vlc) = programs
        .as_ref()
        .map(|p| p.join("VideoLAN/VLC/vlc.exe"))
        .filter(|p| p.is_file())
    {
        let ms = src["visual"]["start_ms"]
            .as_u64()
            .or_else(|| src["visual"]["timestamp_ms"].as_u64())
            .unwrap_or(0);
        Command::new(vlc)
            .arg(format!("--start-time={}", ms as f64 / 1000.))
            .arg(path)
            .spawn()
            .map_err(message)?;
        return Ok("已打开媒体原件".into());
    }
    if !matches!(
        ext.as_str(),
        "pdf"
            | "docx"
            | "xlsx"
            | "pptx"
            | "png"
            | "jpeg"
            | "jpg"
            | "webp"
            | "mp4"
            | "mp3"
            | "wav"
            | "mkv"
            | "m4a"
            | "mov"
            | "webm"
            | "flac"
            | "ogg"
            | "opus"
            | "aac"
            | "m4v"
    ) {
        super::locate_file(path)?;
        return Ok("已在资源管理器中定位".into());
    }
    let windir = std::env::var_os("SystemRoot").ok_or("系统目录不可用")?;
    Command::new(PathBuf::from(windir).join("explorer.exe"))
        .arg(path)
        .spawn()
        .map_err(message)?;
    Ok("已使用默认应用打开原件".into())
}
fn system(name: &str) -> Result<PathBuf, String> {
    Ok(
        PathBuf::from(std::env::var_os("SystemRoot").ok_or("系统目录不可用")?)
            .join("System32")
            .join(name),
    )
}
const MENU: &str = r"HKCU\Software\Classes\*\shell\HeteroKB.Inspect";
#[tauri::command]
pub fn explorer_menu(enable: Option<bool>) -> Result<bool, String> {
    let run = |args: &[&str]| -> Result<bool, String> {
        Ok(Command::new(system("reg.exe")?)
            .args(args)
            .creation_flags(0x08000000)
            .output()
            .map_err(message)?
            .status
            .success())
    };
    let key = format!("{MENU}\\command");
    if let Some(on) = enable {
        let ok = if on {
            let command = format!(
                "\"{}\" --inspect-file \"%1\"",
                std::env::current_exe().map_err(message)?.display()
            );
            run(&["add", &key, "/ve", "/d", &command, "/f"])?
                && run(&[
                    "add",
                    MENU,
                    "/ve",
                    "/d",
                    "在 Hetero KB 中查看索引状态",
                    "/f",
                ])?
        } else {
            run(&["delete", MENU, "/f"])?
        };
        if !ok {
            return Err("无法更新资源管理器菜单。".into());
        }
    }
    run(&["query", &key])
}
#[tauri::command]
pub fn explorer_target() -> Option<PathBuf> {
    let mut args = std::env::args_os().skip(1);
    if args.next()? != "--inspect-file" {
        return None;
    }
    let path = PathBuf::from(args.next()?);
    (path.is_absolute() && path.is_file()).then_some(path)
}

#[test]
fn battery_presentations_and_manual_quiet_win_over_boost() {
    assert_eq!(state(1, false, false, 301000, false, true), (false, true));
    for (ac, save, meeting, manual) in [
        (0, false, false, false),
        (1, true, false, false),
        (1, false, true, false),
        (1, false, false, true),
    ] {
        assert_eq!(
            state(ac, save, meeting, 301000, manual, true),
            (true, false)
        );
    }
    assert_eq!(state(1, false, false, 500, false, true), (false, false));
}
