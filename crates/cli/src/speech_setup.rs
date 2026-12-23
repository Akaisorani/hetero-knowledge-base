use std::{
    fs,
    io::{Cursor, Write},
    path::PathBuf,
    time::Duration,
};

use anyhow::{Context, Result, ensure};
use kb_core::speech;

const RUNTIME: &str =
    "https://github.com/ggml-org/whisper.cpp/releases/download/v1.8.3/whisper-bin-x64.zip";
const RUNTIME_BYTES: usize = 3_968_674;
const RUNTIME_SHA: &str = "d824b1e37599f882b396e73f1ee0bfd5d0529f700314c48311dcbd00b803321d";
const MODEL_REPO: &str =
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1";

pub async fn prepare() -> Result<()> {
    if let Some(speech) = speech::Speech::installed()? {
        println!(
            "{}",
            serde_json::json!({"model":speech.identity(),"reused":true})
        );
        return Ok(());
    }
    ensure!(
        cfg!(all(windows, target_arch = "x86_64")),
        "configure KB_WHISPER_CLI and KB_WHISPER_MODEL for this platform"
    );
    let root = kb_core::embedding::desktop_model_root().context("missing model cache")?;
    let mut transfer = crate::model_setup::Download::new(
        "speech", speech::MODEL_BYTES + RUNTIME_BYTES as u64,
    );
    let lock_path = root.clone();
    let _lock = tokio::task::spawn_blocking(move || -> Result<_> {
        fs::create_dir_all(&lock_path)?;
        let writer = fs::OpenOptions::new()
            .create(true)
            .truncate(false)
            .write(true)
            .open(lock_path.join("whisper-download.lock"))?;
        writer.lock()?;
        Ok(writer)
    })
    .await??;
    if let Some(speech) = speech::Speech::installed()? {
        transfer.ready();
        println!(
            "{}",
            serde_json::json!({"model":speech.identity(),"reused":true})
        );
        return Ok(());
    }
    let cache = root.join(speech::CACHE);
    fs::create_dir_all(&cache)?;
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(160))
        .connect_timeout(Duration::from_secs(20))
        .build()?;
    let model: PathBuf = cache.join(speech::MODEL);
    crate::model_setup::download_artifact(
        &client,
        MODEL_REPO,
        speech::MODEL,
        &model,
        speech::MODEL_BYTES,
        &mut transfer,
    )
    .await?;
    if !speech::verify_pinned_model(&model)? {
        fs::remove_file(&model)?;
        anyhow::bail!("speech model checksum mismatch");
    }
    let mut response = client.get(RUNTIME).send().await?.error_for_status()?;
    let mut bytes = Vec::with_capacity(RUNTIME_BYTES);
    while let Some(block) = response.chunk().await? {
        ensure!(
            bytes.len() + block.len() <= RUNTIME_BYTES,
            "speech runtime download too large"
        );
        bytes.extend_from_slice(&block);
        transfer.received(bytes.len() as u64);
    }
    transfer.verifying();
    ensure!(
        bytes.len() == RUNTIME_BYTES && kb_core::model::hash(&bytes) == RUNTIME_SHA,
        "speech runtime checksum mismatch"
    );
    let mut zip = zip::ZipArchive::new(Cursor::new(bytes))?;
    // Publish the executable last. Its presence signals all dependencies are ready.
    for file in [
        "ggml-base.dll",
        "ggml-cpu.dll",
        "ggml.dll",
        "whisper.dll",
        "whisper-cli.exe",
    ] {
        let mut entry = zip.by_name(&format!("Release/{file}"))?;
        ensure!(
            entry.size() <= 2 * 1024 * 1024,
            "invalid speech runtime entry size"
        );
        let mut temporary = tempfile::NamedTempFile::new_in(&cache)?;
        std::io::copy(&mut entry, &mut temporary)?;
        temporary.flush()?;
        temporary.persist(cache.join(file))?;
    }
    let installed = speech::Speech::installed()?.context("speech installation incomplete")?;
    transfer.ready();
    println!(
        "{}",
        serde_json::json!({"model":installed.identity(),"reused":false})
    );
    Ok(())
}
