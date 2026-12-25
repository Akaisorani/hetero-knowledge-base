//! One-shot child processes and scheduling shared with the model workers.
use super::{background_scan, compute, message, resident, scheduler};
use std::{
    ffi::OsString,
    path::{Path, PathBuf},
    process::Stdio,
};
use tauri::{AppHandle, Emitter};
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    process::Command,
    sync::oneshot,
};

pub(super) struct WorkerOptions<'a> {
    pub manifests: Option<&'a [PathBuf]>,
    pub progress: Option<&'a AppHandle>,
    pub background: bool,
    pub parser: bool,
}

pub(super) async fn run_worker(
    executable: &Path,
    args: Vec<OsString>,
    input: Option<String>,
    options: Option<WorkerOptions<'_>>,
    mut cancel: oneshot::Receiver<()>,
) -> Result<serde_json::Value, String> {
    let mut command = Command::new(executable);
    let provider = super::model_provider::configure(&mut command, executable, &args).await?;
    compute::configure(
        &mut command,
        args.first().and_then(|v| v.to_str()).unwrap_or(""),
    );
    let progress = options.as_ref().and_then(|options| options.progress);
    let background = options.as_ref().is_some_and(|options| options.background);
    let parser = options.as_ref().is_some_and(|options| options.parser);
    // Update checks and downloads don't use the library. Counting their network
    // wait as a foreground query would throttle indexing for the whole transfer.
    let _activity = args
        .first()
        .is_none_or(|arg| arg != "update")
        .then(|| scheduler::Activity::begin(background));
    let large = args.first().is_some_and(|arg| arg == "large-source");
    let interactive = matches!(args.first().and_then(|v| v.to_str()), Some("ask"))
        || (args.first().is_some_and(|arg| arg == "sql")
            && args[1..]
                .chunks_exact(2)
                .any(|pair| pair[0] == "--mode" && pair[1] == "analyzed"));
    if interactive
        && !provider
        && !background
        && input.is_none()
        && let Some(paths) = options.as_ref().and_then(|o| o.manifests)
        && let Some(result) = resident::query(executable, &args, paths, &mut cancel).await
    {
        return result;
    }
    if background {
        if !parser
            && !provider
            && input.is_none()
            && options
                .as_ref()
                .and_then(|o| o.manifests)
                .is_none_or(|v| v.is_empty())
            && let Some(app) = progress
            && let Some(result) = resident::index(executable, &args, app, &mut cancel).await
        {
            return result;
        }
        configure_background(&mut command, parser);
    }
    if let Some(paths) = options.and_then(|options| options.manifests) {
        command.env(
            "KB_ENGINE_MANIFESTS",
            serde_json::to_string(paths).map_err(message)?,
        );
    }
    if progress.is_some() {
        command.env("KB_SCAN_PROGRESS", "1");
    }
    let mut child = command
        .args(args)
        .current_dir(executable.parent().ok_or("缺少查询组件目录")?)
        .creation_flags(if background { 0x08004000 } else { 0x08000000 }) // CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS for scans
        .stdin(if input.is_some() {
            Stdio::piped()
        } else {
            Stdio::null()
        })
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .kill_on_drop(true)
        .spawn()
        .map_err(message)?;
    let _job = background
        .then(|| background_scan::own_process(&child, parser))
        .transpose()
        .map_err(message)?;
    let stdin = child.stdin.take();
    let mut stdout = child
        .stdout
        .take()
        .ok_or("无法读取任务输出")?
        .take(if parser { 65537 } else { u64::MAX });
    let stderr = child.stderr.take().ok_or("无法读取任务错误信息")?;
    let write_input = async move {
        if let Some(input) = input {
            let mut stdin =
                stdin.ok_or_else(|| std::io::Error::other("无法打开本地查询进程的输入"))?;
            stdin.write_all(input.as_bytes()).await?;
        }
        Ok::<_, std::io::Error>(())
    };
    let mut output = Vec::new();
    let (status, _, _, errors) = tokio::select! {
        result = async {
            let read_output = async {
                stdout.read_to_end(&mut output).await?;
                if parser && output.len() > 65536 {
                    return Err(std::io::Error::other("解析器返回数据过大"));
                }
                Ok(())
            };
            let errors = read_worker_errors(stderr.take(if parser { 65536 } else { u64::MAX }), progress, large);
            tokio::try_join!(child.wait(), write_input, read_output, errors)
        } => result.map_err(message)?,
        error = scheduler::govern(_job.as_ref(), parser) => return Err(error),
        _ = cancel => {
            if child.try_wait().map_err(message)?.is_none() {
                child.kill().await.map_err(message)?;
            }
            return Err("查询已取消。".into());
        }
    };
    if !status.success() {
        let text = String::from_utf8_lossy(&errors);
        let text = text.trim();
        let start = text.char_indices().rev().nth(5999).map_or(0, |(i, _)| i);
        return Err(text[start..].to_owned());
    }
    let mut result: serde_json::Value = serde_json::from_slice(&output).map_err(message)?;
    if parser
        && let Some(resources) = result["resources"].as_object_mut()
        && let Some(peak) = _job.as_ref().and_then(background_scan::peak_job_bytes)
    {
        resources.insert("peak_job_bytes".into(), peak.into());
    }
    Ok(result)
}

pub(super) async fn read_worker_errors(
    stderr: impl tokio::io::AsyncRead + Unpin,
    progress: Option<&AppHandle>,
    background: bool,
) -> std::io::Result<Vec<u8>> {
    let mut stderr = BufReader::new(stderr);
    let mut errors = Vec::new();
    let mut line = Vec::new();
    while stderr.read_until(b'\n', &mut line).await? != 0 {
        if let Some(app) = progress
            && let Some(json) = line.strip_prefix(b"KB_SCAN_PROGRESS ")
        {
            if let Ok(update) = serde_json::from_slice::<serde_json::Value>(json) {
                let _ = app.emit(
                    if background {
                        "large-scan-progress"
                    } else {
                        "scan-progress"
                    },
                    update,
                );
            }
        } else if let Some(app) = progress
            && let Some(json) = line.strip_prefix(b"KB_MODEL_PROGRESS ")
        {
            if let Ok(update) = serde_json::from_slice::<serde_json::Value>(json) {
                let _ = app.emit("model-progress", update);
            }
        } else if let Some(app) = progress
            && let Some(json) = line.strip_prefix(b"KB_LARGE_SCAN_STATUS ")
        {
            if let Ok(update) = serde_json::from_slice::<serde_json::Value>(json) {
                let _ = app.emit("large-scan-status", update);
            }
        } else {
            errors.extend_from_slice(&line);
            if errors.len() > 64 * 1024 {
                errors.drain(..errors.len() - 32 * 1024);
            }
        }
        line.clear();
    }
    Ok(errors)
}

pub(super) fn configure_background(command: &mut Command, parser: bool) {
    command.env("KB_DESKTOP_WORK", scheduler::name());
    let threads = match (parser, scheduler::name()) {
        (true, _) | (_, "eco") => "1",
        (_, "balanced") => "2",
        _ => "4",
    };
    for key in [
        "OPENBLAS_NUM_THREADS",
        "OMP_NUM_THREADS",
        "MKL_NUM_THREADS",
        "TOKIO_WORKER_THREADS",
        "RAYON_NUM_THREADS",
    ] {
        command.env(key, threads);
    }
}
