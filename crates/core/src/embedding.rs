//! Pinned local E5 inference. Only explicit ingest-ssh jobs use a remote worker.
pub mod assets;
mod batch;
pub(crate) mod pool;
pub mod remote;
use std::{
    fs,
    path::{Path, PathBuf},
};

use crate::compute::ModelSession as Session;
use anyhow::{Context, Result, ensure};
use batch::Encoder;
use serde::{Deserialize, Serialize};
use tokenizers::Tokenizer;

use crate::{
    ingestion::canonical,
    model::{DIMENSIONS, EmbeddingProvider, MODEL, Snapshot, TestEmbedding},
};

pub const E5_ID: &str = "multilingual-e5-small@614241f6-fp32-mean-l2-window480-v1";
pub const E5_DIMENSIONS: usize = 384;
pub const MODEL_HASH: &str = "ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665";
pub const TOKENIZER_HASH: &str = "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39";
pub const E5_ASSETS: [(&str, &str, u64); 2] = [
    ("model.onnx", MODEL_HASH, 470_268_510),
    ("tokenizer.json", TOKENIZER_HASH, 17_082_730),
];

pub fn desktop_model_root() -> Option<PathBuf> {
    if cfg!(windows) {
        std::env::var_os("LOCALAPPDATA")
            .map(PathBuf::from)
            .filter(|path| path.is_absolute())
            .map(|path| path.join("com.heterokb.desktop/models"))
    } else {
        None
    }
}

pub fn desktop_model_candidates() -> impl Iterator<Item = PathBuf> {
    let root = desktop_model_root();
    let bundled = cfg!(windows)
        .then(|| std::env::current_exe().ok())
        .flatten()
        .and_then(|exe| exe.parent().map(|dir| dir.join("model")));
    [
        root.as_ref().map(|p| p.join("e5-614241f6")),
        bundled,
        root.map(|p| p.join("legacy-e5-614241f6")),
    ]
    .into_iter()
    .flatten()
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct LocalModel {
    pub id: String,
    pub dimensions: usize,
    pub directory: String,
    pub model_sha256: String,
    pub tokenizer_sha256: String,
}

impl LocalModel {
    pub fn from_directory(directory: &Path) -> Result<Self> {
        let directory = canonical(directory)
            .context("local E5 model missing; run scripts/setup-local-model.ps1")?;
        let model = Self {
            id: E5_ID.into(),
            dimensions: E5_DIMENSIONS,
            directory: directory.to_str().context("non-Unicode model path")?.into(),
            model_sha256: MODEL_HASH.into(),
            tokenizer_sha256: TOKENIZER_HASH.into(),
        };
        verify_assets(Path::new(&model.directory))?;
        Ok(model)
    }
    pub fn same_identity(&self, other: &Self) -> bool {
        self.id == other.id
            && self.dimensions == other.dimensions
            && self.model_sha256 == other.model_sha256
            && self.tokenizer_sha256 == other.tokenizer_sha256
    }
    pub fn resolved_directory(&self) -> Result<PathBuf> {
        ensure!(
            self.id == E5_ID
                && self.dimensions == E5_DIMENSIONS
                && self.model_sha256 == MODEL_HASH
                && self.tokenizer_sha256 == TOKENIZER_HASH,
            "unsupported model identity/profile; reembed with the pinned local model"
        );
        let recorded = PathBuf::from(&self.directory);
        let failure = match verify_assets(&recorded) {
            Ok(()) => return Ok(recorded),
            Err(error) => error,
        };
        desktop_model_candidates()
            .find(|dir| dir != &recorded && verify_assets(dir).is_ok())
            .ok_or_else(|| failure.context("没有找到可用的本地 E5 模型"))
    }
    pub fn verify(&self) -> Result<()> {
        self.resolved_directory().map(|_| ())
    }
}

pub fn verify_assets(directory: &Path) -> Result<()> {
    for (name, expected, size) in E5_ASSETS {
        let path = directory.join(name);
        ensure!(
            fs::metadata(&path)?.len() == size,
            "incorrect model artifact size: {name}"
        );
        ensure!(
            assets::matches(&path, expected)?,
            "model artifact SHA256 mismatch: {name}"
        );
    }
    Ok(())
}

type LocalSession = std::sync::Arc<std::sync::Mutex<Encoder>>;
type CachedModel = std::sync::Mutex<Option<(LocalModel, LocalSession)>>;
static WARM: std::sync::OnceLock<CachedModel> = std::sync::OnceLock::new();

/// Enabled only in short-lived desktop workers. No cached data, leases or results.
pub fn enable_model_reuse() {
    assets::enable();
    crate::vision::enable_model_reuse();
    WARM.get_or_init(Default::default);
}

pub struct Provider {
    local: Option<LocalSession>,
}

impl Provider {
    pub fn open(snapshot: &Snapshot) -> Result<Self> {
        let Some(model) = &snapshot.local_model else {
            ensure!(snapshot.model == MODEL, "unknown embedding model");
            return Ok(Self { local: None });
        };
        ensure!(
            snapshot.model == model.id,
            "snapshot embedding identity mismatch"
        );
        if let Some(slot) = WARM.get()
            && let Ok(guard) = slot.lock()
            && let Some((previous, local)) = guard.as_ref()
            && previous == model
        {
            return Ok(Self {
                local: Some(local.clone()),
            });
        }
        let directory = model.resolved_directory()?;
        let session = Session::open(directory.join("model.onnx"), "e5")?;
        let tokenizer = Tokenizer::from_file(directory.join("tokenizer.json"))
            .map_err(|e| anyhow::anyhow!("load local tokenizer: {e}"))?;
        let local = std::sync::Arc::new(std::sync::Mutex::new(Encoder::new(session, tokenizer)?));
        if let Some(slot) = WARM.get()
            && let Ok(mut guard) = slot.lock()
        {
            *guard = Some((model.clone(), local.clone()));
        }
        Ok(Self { local: Some(local) })
    }
    pub fn dimensions(&self) -> usize {
        if self.local.is_some() {
            E5_DIMENSIONS
        } else {
            DIMENSIONS
        }
    }
    pub fn embed(&mut self, text: &str, query: bool) -> Result<Vec<f32>> {
        self.encode(&[text], query)?
            .pop()
            .context("empty embedding result")
    }
    pub(crate) fn for_model(model: &LocalModel) -> Result<Self> {
        Self::open(&Snapshot { model:model.id.clone(),local_model:Some(model.clone()),files:vec![],edges:vec![],
            im_scopes:Default::default(),im_history:Default::default() })
    }
    pub fn memory_passages(model: &LocalModel, texts: &[&str]) -> Result<Vec<Vec<f32>>> {
        ensure!(texts.len()<=80,"memory embedding batch too large");
        Self::for_model(model)?.passages(texts)
    }
    pub(crate) fn passages(&mut self, texts: &[&str]) -> Result<Vec<Vec<f32>>> {
        self.encode(texts, false)
    }
    fn encode(&self, texts: &[&str], query: bool) -> Result<Vec<Vec<f32>>> {
        let Some(local) = &self.local else {
            return Ok(texts.iter().map(|s| TestEmbedding.embed(s)).collect());
        };
        let mut encoder = local
            .lock()
            .map_err(|_| anyhow::anyhow!("model session unavailable"))?;
        let limit = std::env::var("KB_E5_BATCH_SIZE")
            .ok()
            .and_then(|v| v.parse::<usize>().ok())
            .filter(|v| (1..=64).contains(v));
        encoder.encode(texts, query, limit)
    }
    pub(crate) fn take_stats(&self) -> batch::Stats {
        self.local
            .as_ref()
            .and_then(|s| s.lock().ok().map(|mut e| std::mem::take(&mut e.stats)))
            .unwrap_or_default()
    }
    pub(crate) fn backend(&self) -> String {
        self.local
            .as_ref()
            .and_then(|s| s.lock().ok().map(|e| e.session.label()))
            .unwrap_or_else(|| "test".into())
    }
}
fn normalize(vector: &mut [f32]) -> Result<()> {
    ensure!(
        vector.iter().all(|v| v.is_finite()),
        "nonfinite model output"
    );
    let norm = vector.iter().map(|v| v * v).sum::<f32>().sqrt();
    ensure!(norm.is_finite() && norm > 0.0, "invalid embedding norm");
    vector.iter_mut().for_each(|v| *v /= norm);
    Ok(())
}
