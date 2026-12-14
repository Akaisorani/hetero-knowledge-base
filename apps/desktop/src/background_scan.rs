use std::{
    io,
    os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle},
    path::PathBuf,
    ptr,
    sync::Mutex,
};

use tauri::{AppHandle, State};
use tokio::{process::Child, sync::oneshot};
use windows_sys::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectExtendedLimitInformation,
    SetInformationJobObject,
};

#[derive(Default)]
pub struct BackgroundScan(Mutex<bool>);

#[tauri::command]
pub async fn scan_large_source(
    app: AppHandle,
    worker: State<'_, BackgroundScan>,
    workspace: PathBuf,
    source_id: String,
    refresh: bool,
) -> Result<serde_json::Value, String> {
    let executable = super::worker(&app)?;
    {
        let mut running = worker.0.lock().map_err(super::message)?;
        if *running {
            return Err("已有分批扫描正在运行。".into());
        }
        *running = true;
    }
    let mut args = vec![
        "large-source".into(),
        "scan".into(),
        workspace.into(),
        source_id.into(),
    ];
    if refresh {
        args.push("--refresh".into());
    }
    let (_sender, receiver) = oneshot::channel();
    let result = super::run_worker(
        &executable,
        args,
        None,
        Some(super::WorkerOptions {
            manifests: None,
            progress: Some(&app),
            background: true,
        }),
        receiver,
    )
    .await;
    *worker.0.lock().map_err(super::message)? = false;
    result
}

pub(super) fn own_process(child: &Child) -> io::Result<OwnedHandle> {
    let process = child
        .raw_handle()
        .ok_or_else(|| io::Error::other("scan worker process unavailable"))?;
    let handle = unsafe { CreateJobObjectW(ptr::null(), ptr::null()) };
    if handle.is_null() {
        return Err(io::Error::last_os_error());
    }
    // The handle is private to the desktop process. Windows stops all members
    // when the desktop exits, even if its Rust futures cannot finish unwinding.
    let job = unsafe { OwnedHandle::from_raw_handle(handle) };
    let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if unsafe {
        SetInformationJobObject(
            job.as_raw_handle(),
            JobObjectExtendedLimitInformation,
            (&limits as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),
            std::mem::size_of_val(&limits) as u32,
        )
    } == 0
        || unsafe { AssignProcessToJobObject(job.as_raw_handle(), process) } == 0
    {
        return Err(io::Error::last_os_error());
    }
    Ok(job)
}
