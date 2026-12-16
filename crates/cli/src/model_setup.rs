use std::{
    fs::{self, File, OpenOptions},
    io::Write,
    path::PathBuf,
    time::Duration,
};

use anyhow::{Context, Result, ensure};
use kb_core::embedding::{self, LocalModel};
use reqwest::{Client, StatusCode, header};

const REPOSITORY: &str = "https://huggingface.co/intfloat/multilingual-e5-small/resolve/614241f622f53c4eeff9890bdc4f31cfecc418b3";
const RANGE_BYTES: u64 = 8 * 1024 * 1024;

pub async fn run(args: &[std::ffi::OsString]) -> Result<()> {
println!("{}", dispatch(args).await?);
Ok(())
}
pub(super) async fn dispatch(args:&[std::ffi::OsString])->Result<serde_json::Value>{
    let mut workspace = None;
    let mut configured = None;
    let mut new = false;
    let mut args = args.iter();
    while let Some(flag) = args.next() {
        match flag.to_str() {
            Some("--data-dir") => {
                workspace = Some(PathBuf::from(args.next().context("missing workspace")?))
            }
            Some("--model-dir") => {
                configured = Some(PathBuf::from(
                    args.next().context("missing model directory")?,
                ))
            }
            Some("--for-index") => new = true,
            _ => anyhow::bail!(
                "usage: kb model-prepare [--data-dir PATH] [--model-dir PATH] [--for-index]"
            ),
        }
    }
    let directory = prepare(workspace, configured, new).await?;
    Ok(serde_json::json!({"directory": directory}))
}

pub(crate) async fn prepare(
    workspace: Option<PathBuf>,
    configured: Option<PathBuf>,
    new: bool,
) -> Result<Option<PathBuf>> {
    let model = tokio::task::spawn_blocking(move || -> Result<_> {
        let active = workspace
            .as_deref()
            .map(kb_core::active_local_model)
            .transpose()?
            .flatten();
        let recorded = active.as_ref().and_then(|m| m.as_ref());
        if !new && recorded.is_none() || new && configured.is_none() && matches!(active, Some(None))
        {
            return Ok((false, None));
        }
        if let Some(directory) = configured {
            match LocalModel::from_directory(&directory) {
                Ok(model) => return Ok((false, Some(PathBuf::from(model.directory)))),
                Err(error) if recorded.is_none() && directory.exists() => return Err(error),
                Err(_) => (),
            }
        }
        if let Some(model) = recorded
            && let Ok(directory) = model.resolved_directory()
        {
            return Ok((false, Some(directory)));
        }
        Ok((true, installed_model()))
    })
    .await??;
    let directory = match model {
        (true, None) => Some(
            download()
                .await
                .context("下载本地 E5 模型失败，可以检查网络后重试")?,
        ),
        (_, directory) => directory,
    };
    Ok(directory)
}

fn installed_model() -> Option<PathBuf> {
    embedding::desktop_model_candidates().find(|dir| embedding::verify_assets(dir).is_ok())
}

async fn download() -> Result<PathBuf> {
    let root = embedding::desktop_model_root().context("缺少本地模型缓存目录")?;
    let cache = root.join("e5-614241f6");
    let partial = root.join("e5-614241f6-download");
    let lock_root = root.clone();
    let _writer = tokio::task::spawn_blocking(move || -> Result<File> {
        fs::create_dir_all(&lock_root)?;
        let file = OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(false)
            .open(lock_root.join("e5-download.lock"))?;
        file.lock()?;
        Ok(file)
    })
    .await??;
    if let Some(directory) = installed_model() {
        return Ok(directory);
    }
    fs::create_dir_all(&partial)?;
    let client = Client::builder()
        .connect_timeout(Duration::from_secs(20))
        .timeout(Duration::from_secs(180))
        .build()?;
    let origin = if let Ok(origin) = std::env::var("HETEROKB_E5_TEST_ORIGIN") {
        let url = reqwest::Url::parse(&origin)?;
        ensure!(
            url.scheme() == "http" && url.host_str() == Some("127.0.0.1"),
            "model test origin must be loopback"
        );
        origin
    } else {
        REPOSITORY.into()
    };
    for (name, _, size) in embedding::E5_ASSETS {
        let relative = if name == "model.onnx" {
            "onnx/model.onnx"
        } else {
            name
        };
        download_artifact(&client, &origin, relative, &partial.join(name), size).await?;
    }
    if let Err(error) = embedding::verify_assets(&partial) {
        for (name, _, _) in embedding::E5_ASSETS {
            fs::remove_file(partial.join(name))?;
        }
        return Err(error.context("模型文件校验失败"));
    }
    fs::create_dir_all(&cache)?;
    for (name, _, _) in embedding::E5_ASSETS {
        fs::rename(partial.join(name), cache.join(name))?;
    }
    Ok(cache)
}

pub(crate) async fn download_artifact(
    client: &Client,
    origin: &str,
    relative: &str,
    path: &std::path::Path,
    size: u64,
) -> Result<()> {
    let name = relative;
    let mut file = OpenOptions::new().create(true).append(true).open(path)?;
    let mut start = file.metadata()?.len();
    if start > size {
        file.set_len(0)?;
        start = 0;
    }
    while start < size {
        let end = (start + RANGE_BYTES).min(size) - 1;
        let url = format!("{origin}/{relative}?download=true&heterokb-range={start}-{end}");
        let mut response = client
            .get(url)
            .header(header::RANGE, format!("bytes={start}-{end}"))
            .send()
            .await?
            .error_for_status()?;
        let expected = format!("bytes {start}-{end}/{size}");
        ensure!(
            response.status() == StatusCode::PARTIAL_CONTENT
                && response
                    .headers()
                    .get(header::CONTENT_RANGE)
                    .and_then(|v| v.to_str().ok())
                    == Some(&expected),
            "model server sent an unexpected byte range for {name}"
        );
        let mut bytes = Vec::with_capacity((end - start + 1) as usize);
        while let Some(chunk) = response.chunk().await? {
            ensure!(
                bytes.len() + chunk.len() <= (end - start + 1) as usize,
                "model response exceeded its declared byte range"
            );
            bytes.extend_from_slice(&chunk);
        }
        ensure!(
            bytes.len() as u64 == end - start + 1,
            "incomplete model response"
        );
        file.write_all(&bytes)?;
        start = end + 1;
    }
    file.sync_all()?;
    Ok(())
}
