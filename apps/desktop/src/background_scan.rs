use std::{
    io,
    os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle},
    path::PathBuf,
    ptr,
    sync::Mutex,
};

use tauri::{AppHandle, State};
use tokio::{process::Child, sync::oneshot};
use windows_sys::Win32::System::JobObjects::*;

#[derive(Default)]
pub struct BackgroundScan(Mutex<Option<Batch>>);

struct Batch {
    ticket: String,
    cancel: Option<oneshot::Sender<()>>,
}

// A late cancellation must never affect the next partition, even for the same source.
#[tauri::command]
pub fn cancel_large_scan(worker: State<'_, BackgroundScan>, ticket: String) -> Result<bool, String> {
    let mut active = worker.0.lock().map_err(super::message)?;
    let Some(batch) = active.as_mut().filter(|batch| batch.ticket == ticket) else {
        return Ok(false);
    };
    if let Some(cancel) = batch.cancel.take() {
        let _ = cancel.send(());
    }
    Ok(true)
}

#[tauri::command]
pub async fn scan_large_source(
    app: AppHandle,
    worker: State<'_, BackgroundScan>,
    workspace: PathBuf,
    source_id: String,
    refresh: bool,
    ticket: String,
) -> Result<serde_json::Value, String> {
    let executable = super::worker(&app)?;
    let (sender, receiver) = oneshot::channel();
    {
        let mut running = worker.0.lock().map_err(super::message)?;
        if running.is_some() {
            return Err("已有分批扫描正在运行。".into());
        }
        *running = Some(Batch { ticket, cancel: Some(sender) });
    }
    let mut args = vec![
        "large-source".into(),
        "scan".into(),
        workspace.into(),
        source_id.into(),
        // Yield at the durable checkpoint so another folder can take its turn.
        "--steps".into(),
        "1".into(),
    ];
    if refresh {
        args.push("--refresh".into());
    }
    let result = super::run_worker(
        &executable,
        args,
        None,
        Some(super::WorkerOptions {
            manifests: None,
            progress: Some(&app),
            background: true,
            parser: false,
        }),
        receiver,
    )
    .await;
    let batch = worker.0.lock().map_err(super::message)?.take();
    if result.is_err() && batch.is_some_and(|job| job.cancel.is_none()) {
        return Ok(serde_json::json!({"interrupted":true}));
    }
    result
}

pub(super) fn own_process(child: &Child, parser: bool) -> io::Result<OwnedHandle> {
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
    if parser {
        // This worker is still waiting for stdin. Apply the limits to the entire
        // job before handing it any user paths, including its model planner.
        limits.BasicLimitInformation.LimitFlags |=
            JOB_OBJECT_LIMIT_JOB_MEMORY | JOB_OBJECT_LIMIT_ACTIVE_PROCESS;
        limits.JobMemoryLimit = 512 * 1024 * 1024;
        limits.BasicLimitInformation.ActiveProcessLimit = 4;
    }
    super::scheduler::initialize(&job, parser)?;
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

pub(super) fn peak_job_bytes(job: &OwnedHandle) -> Option<usize> {
    use windows_sys::Win32::System::JobObjects::QueryInformationJobObject;
    let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
    let ok = unsafe {
        QueryInformationJobObject(
            job.as_raw_handle(),
            JobObjectExtendedLimitInformation,
            (&mut limits as *mut JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),
            std::mem::size_of_val(&limits) as u32,
            ptr::null_mut(),
        )
    };
    (ok != 0).then_some(limits.PeakJobMemoryUsed)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::process::Stdio;
    use tokio::io::AsyncWriteExt;
    use windows_sys::Win32::System::JobObjects::QueryInformationJobObject;

    #[tokio::test]
    async fn parser_job_limits() {
        // Wait for assignment before attempting a commit. VirtualAlloc never touches the pages.
        let mut child = tokio::process::Command::new("python.exe")
            .creation_flags(0x08000000) // CREATE_NO_WINDOW, including when the test runner has no console
            .args(["-I", "-B", "-c", "import ctypes,sys; sys.stdin.read(); alloc=ctypes.windll.kernel32.VirtualAlloc; alloc.restype=ctypes.c_void_p; print(bool(alloc(None,600*1024*1024,0x3000,4)))"])
            .stdin(Stdio::piped()).stdout(Stdio::piped()).kill_on_drop(true).spawn().unwrap();
        let job = own_process(&child, true).unwrap();
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        let mut cpu = JOBOBJECT_CPU_RATE_CONTROL_INFORMATION::default();
        unsafe {
            assert_ne!(
                QueryInformationJobObject(
                    job.as_raw_handle(),
                    JobObjectExtendedLimitInformation,
                    (&mut limits as *mut JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),
                    std::mem::size_of_val(&limits) as u32,
                    ptr::null_mut()
                ),
                0
            );
            assert_ne!(
                QueryInformationJobObject(
                    job.as_raw_handle(),
                    JobObjectCpuRateControlInformation,
                    (&mut cpu as *mut JOBOBJECT_CPU_RATE_CONTROL_INFORMATION).cast(),
                    std::mem::size_of_val(&cpu) as u32,
                    ptr::null_mut()
                ),
                0
            );
            assert!(matches!(cpu.Anonymous.CpuRate, 600 | 1500 | 2500));
        }
        assert_eq!(
            cpu.ControlFlags,
            JOB_OBJECT_CPU_RATE_CONTROL_ENABLE | JOB_OBJECT_CPU_RATE_CONTROL_HARD_CAP
        );
        assert_eq!(limits.JobMemoryLimit, 512 * 1024 * 1024);
        assert_eq!(limits.BasicLimitInformation.ActiveProcessLimit, 4);
        child.stdin.take().unwrap().shutdown().await.unwrap();
        let output = child.wait_with_output().await.unwrap();
        assert!(output.status.success());
        assert_eq!(String::from_utf8_lossy(&output.stdout).trim(), "False");
    }
}
