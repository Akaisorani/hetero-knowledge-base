//! Pinned, CPU-only E5 inference. No network client or automatic downloads.
use std::{
    fs,
    path::{Path, PathBuf},
};

use anyhow::{Context, Result, ensure};
use ort::{session::Session, value::Tensor};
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
            crate::model::file_sha256(&path)? == expected,
            "model artifact SHA256 mismatch: {name}"
        );
    }
    Ok(())
}

pub struct Provider {
    local: Option<LocalProvider>,
}
struct LocalProvider {
    session: Session,
    tokenizer: Tokenizer,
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
        let directory = model.resolved_directory()?;
        // Always use the staged DLL beside the executable, never the working directory.
        let runtime = std::env::current_exe()?
            .parent()
            .context("executable directory missing")?
            .join(if cfg!(target_os = "linux") {
                "libonnxruntime.so"
            } else {
                "onnxruntime.dll"
            });
        ensure!(
            runtime.is_file(),
            "ONNX Runtime library missing beside the application"
        );
        ort::init_from(runtime.to_string_lossy())
            .with_name("knowledge-local-cpu")
            .with_telemetry(false)
            .commit()?;
        let session = Session::builder()?
            .with_intra_threads(4)?
            .with_inter_threads(1)?
            .commit_from_file(directory.join("model.onnx"))?;
        let mut tokenizer = Tokenizer::from_file(directory.join("tokenizer.json"))
            .map_err(|e| anyhow::anyhow!("load local tokenizer: {e}"))?;
        tokenizer
            .with_truncation(None)
            .map_err(|e| anyhow::anyhow!("tokenizer: {e}"))?;
        tokenizer.with_padding(None);
        ensure!(
            tokenizer.token_to_id("<s>") == Some(0) && tokenizer.token_to_id("</s>") == Some(2),
            "unexpected pinned tokenizer special tokens"
        );
        Ok(Self {
            local: Some(LocalProvider { session, tokenizer }),
        })
    }
    pub fn dimensions(&self) -> usize {
        if self.local.is_some() {
            E5_DIMENSIONS
        } else {
            DIMENSIONS
        }
    }
    pub fn embed(&mut self, text: &str, query: bool) -> Result<Vec<f32>> {
        let Some(local) = &mut self.local else {
            return Ok(TestEmbedding.embed(text));
        };
        let prefix = if query { "query: " } else { "passage: " };
        let prefix_ids = local
            .tokenizer
            .encode(prefix, false)
            .map_err(|e| anyhow::anyhow!("tokenize prefix: {e}"))?;
        let encoded = local
            .tokenizer
            .encode(text, false)
            .map_err(|e| anyhow::anyhow!("tokenize: {e}"))?;
        let tokens = encoded.get_ids();
        let mut result = vec![0_f32; E5_DIMENSIONS];
        let mut windows = 0;
        // Every overlapping token window receives the E5 retrieval prefix. Long
        // messages are represented completely instead of silently truncated.
        for start in (0..tokens.len().max(1)).step_by(416) {
            let end = (start + 480).min(tokens.len());
            let mut ids = vec![0_i64]; // pinned XLM-R <s>
            ids.extend(prefix_ids.get_ids().iter().map(|v| i64::from(*v)));
            ids.extend(tokens[start..end].iter().map(|v| i64::from(*v)));
            ids.push(2); // pinned XLM-R </s>
            let length = ids.len();
            ensure!(length <= 512, "embedding window exceeds model context");
            let mask = vec![1_i64; length];
            let mut inputs = ort::inputs![
                "input_ids" => Tensor::from_array(([1, length], ids))?,
                "attention_mask" => Tensor::from_array(([1, length], mask))?
            ];
            if local
                .session
                .inputs
                .iter()
                .any(|input| input.name == "token_type_ids")
            {
                inputs.push((
                    "token_type_ids".into(),
                    Tensor::from_array(([1, length], vec![0_i64; length]))?.into(),
                ));
            }
            let outputs = local.session.run(inputs)?;
            let (shape, data) = outputs[0].try_extract_tensor::<f32>()?;
            ensure!(
                shape.as_ref() == [1, length as i64, E5_DIMENSIONS as i64],
                "unexpected model output shape"
            );
            let mut pooled = vec![0_f32; E5_DIMENSIONS];
            for token in data.chunks_exact(E5_DIMENSIONS) {
                for (sum, value) in pooled.iter_mut().zip(token) {
                    *sum += *value / length as f32;
                }
            }
            normalize(&mut pooled)?;
            for (sum, value) in result.iter_mut().zip(pooled) {
                *sum += value;
            }
            windows += 1;
            if end == tokens.len() {
                break;
            }
        }
        ensure!(windows > 0, "no embedding windows");
        normalize(&mut result)?;
        Ok(result)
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
