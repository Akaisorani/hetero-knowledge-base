use std::{
    ffi::OsString,
    fs::{self, OpenOptions},
    path::{Path, PathBuf},
    time::Duration,
};

use anyhow::{Context, Result, ensure};
use kb_core::vision;

const REPO: &str = "https://huggingface.co/onnx-community/siglip2-base-patch16-224-ONNX/resolve/ba1f3b0843f24bc5417d38e19c37b287d719b2f4";
const CACHE: &str = "siglip2-ba1f3b0";

pub(super) async fn prepare(path: Option<PathBuf>, install: bool) -> Result<PathBuf> {
    if let Some(path) = path.or_else(|| std::env::var_os("KB_VISION_MODEL_DIR").map(PathBuf::from))
    {
        return Ok(path);
    }
    if let Some(bundle) = std::env::current_exe()?
        .parent()
        .map(|path| path.join("vision-model"))
        && vision::ASSETS
            .iter()
            .all(|(name, _, _)| bundle.join(vision::asset_name(name)).is_file())
    {
        return Ok(bundle);
    }
    let root =
        kb_core::embedding::desktop_model_root().unwrap_or_else(|| PathBuf::from(".local/models"));
    let cache = root.join(CACHE);
    if !install || vision::verify_assets(&cache).is_ok() {
        return Ok(cache);
    }
    let mut transfer = crate::model_setup::Download::new(
        "vision", vision::ASSETS.iter().map(|asset| asset.2).sum(),
    );
    let _lock = tokio::task::spawn_blocking(move || {
        fs::create_dir_all(&root)?;
        let lock = OpenOptions::new()
            .create(true)
            .truncate(false)
            .write(true)
            .open(root.join("siglip2-download.lock"))?;
        lock.lock()?;
        Ok::<_, std::io::Error>(lock)
    })
    .await??;
    if vision::verify_assets(&cache).is_ok() {
        transfer.ready();
        return Ok(cache);
    }
    fs::create_dir_all(&cache)?;
    let client = reqwest::Client::builder()
        .connect_timeout(Duration::from_secs(20))
        .timeout(Duration::from_secs(120))
        .build()?;
    for (name, _, size) in vision::ASSETS {
        crate::model_setup::download_artifact(
            &client,
            REPO,
            name,
            &cache.join(vision::asset_name(name)),
            size,
            &mut transfer,
        )
        .await?;
    }
    transfer.verifying();
    if let Err(error) = vision::verify_assets(&cache) {
        for (name, _, _) in vision::ASSETS {
            fs::remove_file(cache.join(vision::asset_name(name)))?;
        }
        return Err(error);
    }
    transfer.ready();
    Ok(cache)
}

pub async fn run(command: &str, args: &[OsString]) -> Result<()> {
    println!("{}", dispatch(command, args).await?);
    Ok(())
}
pub(super) async fn dispatch(command: &str, args: &[OsString]) -> Result<serde_json::Value> {
    let mut data = Path::new(".local/knowledge");
    let mut model = None;
    let mut source = None;
    let mut query = None;
    let mut limit = 10;
    let mut profile = vision::Profile::Fixed;
    ensure!(args.len().is_multiple_of(2), "expected option and value");
    for pair in args.chunks_exact(2) {
        let value = &pair[1];
        match pair[0].to_str() {
            Some("--data-dir") => data = Path::new(value),
            Some("--model-dir") => model = Some(PathBuf::from(value)),
            Some("--source-id") => source = Some(value.to_str().context("invalid source ID")?),
            Some("--profile") => {
                profile = match value.to_str() {
                    Some("fixed") => vision::Profile::Fixed,
                    Some("naflex-int8") => vision::Profile::NaFlexInt8,
                    _ => anyhow::bail!("vision profile must be fixed or naflex-int8"),
                }
            }
            Some("--query") if command == "vision-search" => query = value.to_str(),
            Some("--top-k") if command == "vision-search" => {
                limit = value.to_str().context("invalid limit")?.parse()?
            }
            _ => anyhow::bail!("unknown vision option"),
        }
    }
    let model = if profile != vision::Profile::Fixed {
        model.context("NaFlex requires --model-dir pointing to the pinned export")?
    } else {
        prepare(model, command == "vision-index").await?
    };
    if command == "vision-index" {
        let report = vision::index(data, &model, source, profile)?;
        kb_core::cross_graph::refresh(data)?;
        Ok(serde_json::to_value(report)?)
    } else {
        Ok(serde_json::to_value(vision::search(
            data,
            &model,
            query.context("expected --query")?,
            source,
            limit,
            profile,
        )?)?)
    }
}
