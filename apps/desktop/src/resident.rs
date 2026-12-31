//! Desktop-local JSONL pipe. No workspace, source or response is cached here.
use super::{message, scheduler};
use serde_json::Value;
use std::{
    ffi::OsString,
    path::Path,
    process::Stdio,
    time::{Duration, Instant},
};
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    process::{Child, ChildStdout, Command},
    sync::{Mutex, oneshot},
};

use super::{background_scan, process_worker};
use std::{
    os::windows::io::OwnedHandle,
    sync::atomic::{AtomicBool, Ordering::SeqCst},
};
use tauri::AppHandle;

struct Worker {
    child: Child,
    pipe: BufReader<ChildStdout>,
    idle: Instant,
    job: Option<OwnedHandle>,
    mode: &'static str,
    large: bool,
    manifests: Option<String>,
}
struct Pool {
    slot: Mutex<Option<Worker>>,
    ready: AtomicBool,
    expiring: AtomicBool,
}
static READ: Pool = Pool::new();
static INDEX: Pool = Pool::new();

pub fn warm() -> bool {
    READ.ready.load(SeqCst)
}
pub fn index_warm() -> bool {
    INDEX.ready.load(SeqCst)
}

fn spawn(
    executable: &Path,
    app: Option<&AppHandle>,
    large: bool,
    manifests: Option<&str>,
) -> Result<Worker, String> {
    let mut command = Command::new(executable);
    if let Some(paths) = manifests {
        command.env("KB_ENGINE_MANIFESTS", paths);
    }
    let index = app.is_some();
    super::compute::configure(
        &mut command,
        if index { "ingest" } else { "__desktop-read" },
    );
    if index {
        process_worker::configure_background(&mut command, false);
        command.env("KB_SCAN_PROGRESS", "1");
    }
    let mut child = command
        .arg(if index {
            "__desktop-index"
        } else {
            "__desktop-read"
        })
        .current_dir(executable.parent().ok_or("缺少本地引擎目录")?)
        .creation_flags(if index { 0x08004000 } else { 0x08000000 })
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(if index { Stdio::piped() } else { Stdio::null() })
        .kill_on_drop(true)
        .spawn()
        .map_err(message)?;
    let job = if let Some(app) = app.cloned() {
        let job = background_scan::own_process(&child, false).map_err(message)?;
        let stderr = child.stderr.take().ok_or("无法读取索引进度")?;
        tokio::spawn(async move {
            let _ = process_worker::read_worker_errors(stderr, Some(&app), large).await;
        });
        Some(job)
    } else {
        None
    };
    let pipe = BufReader::new(child.stdout.take().ok_or("无法打开工作进程输出")?);
    Ok(Worker {
        child,
        pipe,
        idle: Instant::now(),
        job,
        mode: scheduler::name(),
        large,
        manifests: manifests.map(str::to_owned),
    })
}

#[tauri::command]
pub async fn release_reader() -> Result<(), String> {
    let mut read = READ
        .slot
        .try_lock()
        .map_err(|_| "检索进行中，请稍后再释放。")?;
    let mut index = INDEX
        .slot
        .try_lock()
        .map_err(|_| "索引进行中，请稍后再释放。")?;
    for (pool, slot) in [(&READ, &mut read), (&INDEX, &mut index)] {
        pool.ready.store(false, SeqCst);
        if let Some(mut worker) = slot.take()
            && matches!(worker.child.try_wait(), Ok(None))
        {
            worker.child.kill().await.map_err(message)?;
        }
    }
    Ok(())
}

impl Pool {
    const fn new() -> Self {
        Self {
            slot: Mutex::const_new(None),
            ready: AtomicBool::new(false),
            expiring: AtomicBool::new(false),
        }
    }
    async fn expire(&'static self) {
        loop {
            tokio::time::sleep(Duration::from_secs(2)).await;
            let mut slot = self.slot.lock().await;
            if slot
                .as_ref()
                .is_none_or(|w| w.idle.elapsed() >= idle_limit() || scheduler::memory_pressure())
            {
                slot.take();
                self.expiring.store(false, SeqCst);
                self.ready.store(false, SeqCst);
                return;
            }
        }
    }

    // None means no request was submitted (or a read may be retried).
    // Once a write has been sent, a broken pipe must never replay it.
    async fn request(
        &'static self,
        executable: &Path,
        args: &[OsString],
        app: Option<&AppHandle>,
        manifests: Option<&str>,
        cancel: &mut oneshot::Receiver<()>,
    ) -> Option<Result<Value, String>> {
        if scheduler::memory_pressure() {
            return None;
        }
        let words = args
            .iter()
            .map(|s| s.to_str())
            .collect::<Option<Vec<_>>>()?;
        let mut payload = serde_json::to_vec(&words).ok()?;
        payload.push(b'\n');
        if payload.len() > 65536 {
            return None;
        }
        let large = words.first() == Some(&"large-source");
        let mut slot = if app.is_some() {
            self.slot.try_lock().ok()?
        } else {
            self.slot.lock().await
        };
        self.ready.store(false, SeqCst);
        // Keep the worker outside its slot while awaiting the reply so dropping
        // this future cannot hand a partial response to the next caller.
        let mut worker = match slot.take() {
            Some(w)
                if w.large == large
                    && w.manifests.as_deref() == manifests
                    && w.mode == scheduler::name() =>
            {
                let mut w = w;
                if alive(&mut w) {
                    w
                } else {
                    spawn(executable, app, large, manifests).ok()?
                }
            }
            _ => spawn(executable, app, large, manifests).ok()?,
        };
        let response = tokio::select! {
            result=exchange(&mut worker.child,&mut worker.pipe,&payload)=>result,
            error=scheduler::govern(worker.job.as_ref(),false)=>return Some(Err(error)),
            _=cancel=>{
                // The caller may immediately acquire the source's scan.lock.
                // kill_on_drop alone does not wait for the OS to release it.
                if let Err(error) = worker.child.kill().await
                    && alive(&mut worker)
                {
                    return Some(Err(message(error)));
                }
                return Some(Err("任务已取消。".into()));
            },
        };
        let mut value = match response {
            Ok(v) => v,
            Err(error) if app.is_some() || manifests.is_some() => return Some(Err(error)),
            Err(_) => return None,
        };
        let result = if let Some(error) = value["error"].as_str() {
            Err(error.to_owned())
        } else if let Some(body) = value.get_mut("ok") {
            Ok(body.take())
        } else {
            return Some(Err("无效的工作进程响应".into()));
        };
        worker.idle = Instant::now();
        *slot = Some(worker);
        self.ready.store(true, SeqCst);
        if !self.expiring.swap(true, SeqCst) {
            tokio::spawn(self.expire());
        }
        Some(result)
    }
}
fn alive(w: &mut Worker) -> bool {
    matches!(w.child.try_wait(), Ok(None))
}

pub async fn index(
    executable: &Path,
    args: &[OsString],
    app: &AppHandle,
    cancel: &mut oneshot::Receiver<()>,
) -> Option<Result<Value, String>> {
    match args.first()?.to_str()? {
        "ingest" | "vision-index" => {}
        "large-source" if args.get(1).is_some_and(|a| a == "scan") => {}
        "model-prepare" if args.iter().any(|a| a == "--for-index")
            && !args.iter().any(|a| a == "--model-dir") => {}
        _ => return None,
    }
    INDEX
        .request(executable, args, Some(app), None, cancel)
        .await
}
fn idle_limit() -> Duration {
    Duration::from_secs(match scheduler::name() {
        "eco" => 10,
        "performance" => 180,
        _ => 60,
    })
}

pub(super) async fn exchange(
    child: &mut Child,
    pipe: &mut BufReader<ChildStdout>,
    payload: &[u8],
) -> Result<Value, String> {
    child
        .stdin
        .as_mut()
        .ok_or("工作进程通道不可用")?
        .write_all(payload)
        .await
        .map_err(message)?;
    read_reply(pipe).await
}

pub(super) async fn read_reply(pipe: &mut BufReader<ChildStdout>) -> Result<Value, String> {
    let mut line = Vec::new();
    pipe.take(16 * 1024 * 1024)
        .read_until(b'\n', &mut line)
        .await
        .map_err(message)?;
    if line.last() != Some(&b'\n') {
        return Err("工作进程退出或结果过大".into());
    }
    serde_json::from_slice(&line).map_err(message)
}

pub async fn search(
    executable: &Path,
    args: Vec<OsString>,
    mut cancel: oneshot::Receiver<()>,
) -> Result<Value, String> {
    let activity = scheduler::Activity::begin(false);
    if let Some(result) = READ
        .request(executable, &args, None, None, &mut cancel)
        .await
    {
        return result;
    }
    drop(activity);
    super::run_worker(executable, args, None, None, cancel).await
}

// A manifest change creates a new worker. Every query reopens the catalog,
// credentials and workspace. Never replay a submitted model call on pipe errors.
pub async fn query(
    executable: &Path,
    args: &[OsString],
    paths: &[std::path::PathBuf],
    cancel: &mut oneshot::Receiver<()>,
) -> Option<Result<Value, String>> {
    let manifests = serde_json::to_string(paths).ok()?;
    READ.request(executable, args, None, Some(&manifests), cancel)
        .await
}
