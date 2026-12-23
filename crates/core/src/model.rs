use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

pub const MODEL: &str = "test-hash-v1";
pub const DIMENSIONS: usize = 64;

pub fn hash(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

/// Stream large artifacts through ring's accelerated SHA-256 implementation.
pub(crate) fn file_sha256(path: &std::path::Path) -> std::io::Result<String> {
    reader_sha256(std::fs::File::open(path)?)
}

pub(crate) fn reader_sha256(mut file:impl std::io::Read)->std::io::Result<String>{
    use std::fmt::Write;
    let mut digest = ring::digest::Context::new(&ring::digest::SHA256);
    let mut buffer = [0u8; 65536];
    loop {
        let count = file.read(&mut buffer)?;
        if count == 0 {
            break;
        }
        digest.update(&buffer[..count]);
    }
    let mut hex = String::with_capacity(64);
    for byte in digest.finish().as_ref() {
        write!(&mut hex, "{byte:02x}").expect("writing into String");
    }
    Ok(hex)
}

/// Domain-separated application IDs, never storage row IDs.
pub fn id(domain: &str, parts: &[&str]) -> String {
    let mut digest = Sha256::new();
    for part in std::iter::once(domain).chain(parts.iter().copied()) {
        digest.update((part.len() as u64).to_le_bytes());
        digest.update(part.as_bytes());
    }
    format!("{domain}-{:x}", digest.finalize())
}

pub fn new_id(domain: &str) -> String {
    format!("{domain}-{}", uuid::Uuid::new_v4())
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct SourceRef {
    pub source_id: String,
    pub file_id: String,
    pub path: String,
    pub start_line: usize,
    pub end_line: usize,
    pub start_offset: usize,
    pub end_offset: usize,
    #[serde(default = "offset_basis")]
    pub offset_basis: String,
    pub file_hash: String,
    /// Filesystem modification time observed at scan, independent of content version.
    #[serde(default)]
    pub file_modified_utc: Option<String>,
    pub version: i64,
    pub message_id: Option<String>,
    #[serde(default)]
    pub page: Option<usize>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub visual: Option<VisualLocation>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum VisualLocation {
    Image { width: u32, height: u32, tile: Option<[u32; 4]> },
    VideoFrame {
        width: u32, height: u32, timestamp_ms: u64,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        shot: Option<[u64; 2]>,
    },
    VideoSubtitle { start_ms: u64, end_ms: u64, stream: u32 },
    ExternalSubtitle { start_ms: u64, end_ms: u64, name: String, sha256: String },
    Transcript { start_ms: u64, end_ms: u64, audio_only: bool, model: String },
}

impl VisualLocation {
    pub fn label(&self) -> String {
        match self {
            Self::Image { tile: Some([x,y,w,h]), .. } => format!("图像区域 / Image tile x={x} y={y} {w}×{h}"),
            Self::Image { width,height, .. } => format!("图像 / Image {width}×{height}"),
            Self::VideoFrame { timestamp_ms, shot: Some([start,end]), .. } =>
                format!("镜头 / Shot {start}–{end} ms · 视频帧 @ {timestamp_ms} ms"),
            Self::VideoFrame { timestamp_ms, .. } => format!("视频帧 / Video frame @ {timestamp_ms} ms"),
            Self::VideoSubtitle { start_ms, end_ms, .. } =>
                format!("视频字幕 / Subtitle {start_ms}–{end_ms} ms"),
            Self::ExternalSubtitle { start_ms, end_ms, name, .. } =>
                format!("外置字幕 / External subtitle {name} · {start_ms}–{end_ms} ms"),
            Self::Transcript { start_ms, end_ms, .. } =>
                format!("本地语音转写 / Local transcript {start_ms}–{end_ms} ms"),
        }
    }

    pub(crate) fn timestamp(&self) -> Option<u64> {
        match self {
            Self::Image { .. } => None,
            Self::VideoFrame { timestamp_ms, .. } => Some(*timestamp_ms),
            Self::VideoSubtitle { start_ms, end_ms, .. }
            | Self::ExternalSubtitle { start_ms, end_ms, .. }
            | Self::Transcript { start_ms, end_ms, .. } =>
                Some(start_ms.saturating_add(end_ms.saturating_sub(*start_ms)/2)),
        }
    }

    pub fn audio_only(&self) -> bool {
        matches!(self, Self::Transcript {audio_only:true,..})
    }

    pub(crate) fn companion(&self) -> Option<(&str,&str)> {
        match self {
            Self::ExternalSubtitle {name,sha256,..} => Some((name,sha256)),
            _ => None,
        }
    }
}

pub fn offset_basis() -> String {
    "decoded-utf8".into()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Message {
    pub conversation_id: String,
    pub conversation_title: String,
    pub role: String,
    pub created_at: Option<String>,
    #[serde(flatten, default)]
    pub details: MessageDetails,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct MessageDetails {
    pub raw_conversation_id: Option<String>,
    pub logical_conversation_id: Option<String>,
    pub logical_message_id: Option<String>,
    pub provider: Option<String>,
    pub tenant_id: Option<String>,
    pub account_id: Option<String>,
    pub conversation_kind: Option<String>,
    pub author_id: Option<String>,
    pub display_name: Option<String>,
    pub created_at_utc: Option<String>,
    pub edited_at_utc: Option<String>,
    pub revision: Option<i64>,
    pub thread_root_id: Option<String>,
    pub reply_to_id: Option<String>,
    #[serde(default)]
    pub attachments: Vec<Attachment>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Attachment {
    pub attachment_id: String,
    pub export_relative_path: String,
    pub display_name: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Object {
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub summary_title: String,
    pub id: String,
    pub kind: String,
    pub title: String,
    pub text: String,
    pub source: SourceRef,
    pub symbol: Option<String>,
    pub message: Option<Message>,
}

impl Object {
    pub fn searchable(&self) -> bool {
        matches!(self.kind.as_str(), "chunk" | "message") && !self.text.trim().is_empty()
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FileRecord {
    pub id: String,
    pub source_id: String,
    pub relative_path: String,
    pub path: String,
    pub hash: String,
    pub version: i64,
    pub encoding: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub parser_profile: Option<String>,
    pub objects: Vec<Object>,
    /// Latest applied revision/digest for exported events, including withdrawn IDs.
    #[serde(default, skip_serializing_if = "std::collections::BTreeMap::is_empty")]
    pub im_revisions: std::collections::BTreeMap<String, (i64, String)>,
    #[serde(default, skip_serializing_if = "std::collections::BTreeMap::is_empty")]
    pub im_heads: std::collections::BTreeMap<String, EventHead>,
    #[serde(default, skip_serializing_if = "std::collections::BTreeSet::is_empty")]
    pub im_conversations: std::collections::BTreeSet<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct Edge {
    pub from: String,
    pub to: String,
    pub relation: String,
    pub evidence: String,
    pub method: String,
    pub confidence: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Snapshot {
    pub model: String,
    #[serde(default, skip_serializing_if = "std::collections::BTreeMap::is_empty")]
    pub im_scopes: std::collections::BTreeMap<String, std::collections::BTreeSet<String>>,
    #[serde(default, skip_serializing_if = "std::collections::BTreeMap::is_empty")]
    pub im_history:
        std::collections::BTreeMap<String, std::collections::BTreeMap<String, EventHead>>,
    #[serde(default)]
    pub local_model: Option<crate::embedding::LocalModel>,
    pub files: Vec<FileRecord>,
    pub edges: Vec<Edge>,
}

impl Snapshot {
    pub fn empty() -> Self {
        Self {
            model: MODEL.into(),
            im_scopes: Default::default(),
            im_history: Default::default(),
            local_model: None,
            files: vec![],
            edges: vec![],
        }
    }
    pub fn objects(&self) -> impl Iterator<Item = &Object> {
        self.files.iter().flat_map(|f| &f.objects)
    }
    pub fn dimensions(&self) -> usize {
        self.local_model
            .as_ref()
            .map(|model| model.dimensions)
            .unwrap_or(DIMENSIONS)
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct EventHead {
    pub revision: i64,
    pub digest: String,
    pub withdrawn: bool,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct ScanReport {
    #[serde(default)]
    pub speech_windows_inferred: usize,
    #[serde(default)]
    pub speech_windows_reused: usize,
    #[serde(default)]
    pub speech_windows_silent: usize,
    pub discovered: usize,
    #[serde(default)]
    pub read_files: usize,
    #[serde(default)]
    pub read_bytes: u64,
    pub indexed: usize,
    #[serde(default)]
    pub visual_files: usize,
    pub unchanged: usize,
    pub added: usize,
    pub updated: usize,
    #[serde(default)]
    pub metadata_updated: usize,
    pub moved: usize,
    pub deleted: usize,
    pub excluded: usize,
    pub unsupported: usize,
    pub filtered: usize,
    pub oversized: usize,
    pub invalid_text: usize,
    #[serde(default)]
    pub pdf_files: usize,
    #[serde(default)]
    pub pdf_pages: usize,
    #[serde(default)]
    pub pdf_empty_pages: usize,
    #[serde(default)]
    pub pdf_failed: usize,
    #[serde(default)]
    pub office_files: usize,
    #[serde(default)]
    pub office_failed: usize,
    #[serde(default)]
    pub failed_paths: usize,
    #[serde(default)]
    pub failures: Vec<ScanFailure>,
    pub warnings: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ScanFailure {
    pub path: std::path::PathBuf,
    pub reason: String,
}

/// A replaceable provider contract. This implementation is explicitly a test
/// feature hasher, not a learned embedding model or a semantic quality claim.
pub trait EmbeddingProvider {
    fn model_id(&self) -> &'static str;
    fn embed(&self, text: &str) -> Vec<f32>;
}

pub struct TestEmbedding;
impl EmbeddingProvider for TestEmbedding {
    fn model_id(&self) -> &'static str {
        MODEL
    }
    fn embed(&self, text: &str) -> Vec<f32> {
        let mut vector = vec![0.0; DIMENSIONS];
        let lower = text.to_lowercase();
        for token in lower
            .split(|c: char| !c.is_alphanumeric() && c != '_')
            .filter(|t| !t.is_empty())
        {
            let chars = token.chars().collect::<Vec<_>>();
            let mut features = vec![token.to_owned()];
            if chars.len() > 2 {
                features.extend(chars.windows(3).map(|w| w.iter().collect::<String>()));
            }
            for feature in features {
                let feature_hash = feature.bytes().fold(0xcbf29ce484222325_u64, |value, byte| {
                    (value ^ u64::from(byte)).wrapping_mul(0x100000001b3)
                });
                let slot = feature_hash as usize % DIMENSIONS;
                vector[slot] += if feature_hash & 0x100 == 0 { 1.0 } else { -1.0 };
            }
        }
        let norm = vector.iter().map(|x| x * x).sum::<f32>().sqrt();
        if norm > 0.0 {
            vector.iter_mut().for_each(|x| *x /= norm);
        } else {
            vector[0] = 1.0;
        }
        vector
    }
}
