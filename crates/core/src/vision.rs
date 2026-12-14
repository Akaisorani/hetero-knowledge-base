//! SigLIP 2 text-to-image retrieval over authorized, versioned visual objects.
use std::{
    collections::BTreeSet,
    fs,
    path::{Path, PathBuf},
    time::Duration,
};

use anyhow::{Context, Result, ensure};
use ort::{session::Session, value::Tensor};
use rusqlite::{Connection, OpenFlags, OptionalExtension, params};
use serde::Serialize;
use tokenizers::Tokenizer;

use crate::{
    Evidence, large_source, media,
    model::{Object, VisualLocation, file_sha256},
    store::Workspace,
};

pub const MODEL: &str = "siglip2-base-patch16-224@ba1f3b0-int8-v1";
pub const ASSETS: [(&str, &str, u64); 3] = [
    (
        "onnx/vision_model_quantized.onnx",
        "5f2b401c1a4fc095702a5d45348e17ad46c4f87064085365b43c6e8eaa5c0070",
        94_553_333,
    ),
    (
        "onnx/text_model_quantized.onnx",
        "3a0603d3a00c05a80a6ded4743c16aaac7b1e62cdcc7e362e7ce418659b96400",
        283_438_275,
    ),
    (
        "tokenizer.json",
        "cb9140fae3ac5122c972d37adf83e1248471a38147ad76f8215c8872c6fd8322",
        34_363_039,
    ),
];
const DIMS: usize = 768;
const NAFLEX_PATCH_BUDGET: usize = 576;
const NAFLEX_INT8_MODEL: &str = "siglip2-base-patch16-naflex@2e7cf45c-int8-p576";
const NAFLEX_INT8_ASSETS: [(&str, &str, u64); 5] = [
    (
        "onnx/vision_model_int8.onnx",
        "de06bfaf5bad8f3190d130a8d85ae1445384ae90c943b9384dc39a0e75d8a946",
        210_854,
    ),
    (
        "onnx/vision_model_int8.onnx_data",
        "18666916a9cac8c335308b74f32545760ce64f0ed06a9187b71070a07af34be0",
        143_459_328,
    ),
    (
        "onnx/text_model_int8.onnx",
        "e44087163914b7c4ea536fdb457983c04586de53d990f934056245f769fc1316",
        216_401,
    ),
    (
        "onnx/text_model_int8.onnx_data",
        "07a9bd04bab8bff9c7962b40a929742267ea898c68eb0b5ac91af1974816333e",
        319_779_840,
    ),
    (
        "tokenizer.json",
        "58a1696e79c9d97937389ed116f552a15c84811d7b8023918b86f4bc5775b1b0",
        34_356_304,
    ),
];
#[derive(Clone, Copy, Default, PartialEq, Eq)]
pub enum Profile {
    #[default]
    Fixed,
    NaFlexInt8,
}

impl Profile {
    fn model(self) -> &'static str {
        match self {
            Self::Fixed => MODEL,
            Self::NaFlexInt8 => NAFLEX_INT8_MODEL,
        }
    }
    fn store(self) -> &'static str {
        match self {
            Self::Fixed => "siglip2-vision-v1.sqlite3",
            Self::NaFlexInt8 => "siglip2-naflex-int8-p576.sqlite3",
        }
    }
    fn vision(self) -> &'static str {
        match self {
            Self::Fixed => asset_name(ASSETS[0].0),
            Self::NaFlexInt8 => "onnx/vision_model_int8.onnx",
        }
    }
    fn text(self) -> &'static str {
        match self {
            Self::Fixed => asset_name(ASSETS[1].0),
            Self::NaFlexInt8 => "onnx/text_model_int8.onnx",
        }
    }

    pub fn verify_assets(self, dir: &Path) -> Result<()> {
        let assets: &[(&str, &str, u64)] = match self {
            Self::Fixed => &ASSETS,
            Self::NaFlexInt8 => &NAFLEX_INT8_ASSETS,
        };
        verify_files(dir, assets, self == Self::Fixed)
    }
}

pub fn verify_assets(dir: &Path) -> Result<()> {
    Profile::Fixed.verify_assets(dir)
}

fn verify_files(dir: &Path, assets: &[(&str, &str, u64)], flat: bool) -> Result<()> {
    for &(name, hash, size) in assets {
        let path = dir.join(if flat { asset_name(name) } else { name });
        ensure!(
            fs::metadata(&path)
                .with_context(|| format!("missing vision model {name}"))?
                .len()
                == size,
            "incorrect vision artifact size: {name}"
        );
        ensure!(
            file_sha256(&path)? == hash,
            "vision artifact SHA256 mismatch: {name}"
        );
    }
    Ok(())
}

pub fn asset_name(remote: &str) -> &str {
    remote.rsplit('/').next().unwrap_or(remote)
}

fn session(dir: &Path, asset: &str) -> Result<Session> {
    let runtime = std::env::current_exe()?
        .parent()
        .context("missing executable directory")?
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
    Ok(Session::builder()?
        .with_intra_threads(4)?
        .with_inter_threads(1)?
        .commit_from_file(dir.join(asset))?)
}

fn encode_image(session: &mut Session, object: &Object, profile: Profile) -> Result<Vec<f32>> {
    let visual = object
        .source
        .visual
        .as_ref()
        .context("missing visual locator")?;
    let path = Path::new(&object.source.path);
    if profile != Profile::Fixed {
        return encode_naflex_image(session, path, visual);
    }
    let rgb = media::rgb(path, visual, 224, 224)?;
    let plane = 224 * 224;
    let mut values = vec![0f32; 3 * plane];
    for (i, pixel) in rgb.chunks_exact(3).enumerate() {
        for channel in 0..3 {
            values[channel * plane + i] = f32::from(pixel[channel]) / 127.5 - 1.0;
        }
    }
    let result =
        session.run(ort::inputs!["pixel_values" => Tensor::from_array(([1,3,224,224],values))?])?;
    vector(&result, "pooler_output")
}

fn encode_naflex_image(
    session: &mut Session,
    path: &Path,
    location: &VisualLocation,
) -> Result<Vec<f32>> {
    const PATCH: usize = 16;
    const PATCH_VALUES: usize = 3 * PATCH * PATCH;
    let (width, height) = match location {
        VisualLocation::Image { width, height, .. }
        | VisualLocation::VideoFrame { width, height, .. } => (*width, *height),
        _ => anyhow::bail!("NaFlex requires an image or video frame"),
    };
    ensure!(width > 0 && height > 0, "invalid NaFlex image size");
    let (columns, rows) = patch_grid(width, height);
    let stride = columns * PATCH * 3;
    let pixels = media::rgb(path, location, columns * PATCH, rows * PATCH)?;
    let mut patches = Vec::with_capacity(NAFLEX_PATCH_BUDGET * PATCH_VALUES);
    // Flatten each patch in row/column/channel order, followed by zero padding.
    for y in 0..rows {
        for x in 0..columns {
            for row in 0..PATCH {
                let start = (y * PATCH + row) * stride + x * PATCH * 3;
                patches.extend(
                    pixels[start..start + PATCH * 3]
                        .iter()
                        .map(|pixel| f32::from(*pixel) / 127.5 - 1.0),
                );
            }
        }
    }
    let mut mask = vec![1i64; rows * columns];
    mask.resize(NAFLEX_PATCH_BUDGET, 0);
    patches.resize(NAFLEX_PATCH_BUDGET * PATCH_VALUES, 0.0);
    let output = session
        .run(ort::inputs![
            "pixel_values" => Tensor::from_array(([1,NAFLEX_PATCH_BUDGET,PATCH_VALUES],patches))?,
            "pixel_attention_mask" => Tensor::from_array(([1,NAFLEX_PATCH_BUDGET],mask))?,
            "spatial_shapes" => Tensor::from_array(([1,2],vec![rows as i64,columns as i64]))?,
        ])
        .context(
            "NaFlex INT8 requires CPU 8-bit MatMulNBits support (tested with ONNX Runtime 1.31.0)",
        )?;
    vector(&output, "embeddings")
}

fn patch_grid(width: u32, height: u32) -> (usize, usize) {
    let grid = |scale: f64| {
        (
            (f64::from(width) * scale / 16.0).ceil().max(1.0) as usize,
            (f64::from(height) * scale / 16.0).ceil().max(1.0) as usize,
        )
    };
    let (mut low, mut high) = (0.0, 100.0);
    while high - low >= 1e-5 {
        let mid = (low + high) / 2.0;
        let (columns, rows) = grid(mid);
        if columns * rows <= NAFLEX_PATCH_BUDGET {
            low = mid
        } else {
            high = mid
        }
    }
    grid(low)
}

fn encode_query(dir: &Path, query: &str, profile: Profile) -> Result<Vec<f32>> {
    let mut tokenizer = Tokenizer::from_file(dir.join("tokenizer.json"))
        .map_err(|error| anyhow::anyhow!("invalid vision tokenizer: {error}"))?;
    tokenizer.with_padding(None);
    let encoded = tokenizer
        .encode(query.to_lowercase(), false)
        .map_err(|error| anyhow::anyhow!("tokenize visual query: {error}"))?;
    let mut tokens = encoded
        .get_ids()
        .iter()
        .take(63)
        .map(|id| i64::from(*id))
        .collect::<Vec<_>>();
    tokens.push(1);
    let mut mask = vec![1i64; tokens.len()];
    tokens.resize(64, 0);
    mask.resize(64, 0);
    let mut session = session(dir, profile.text())?;
    let mut inputs = ort::inputs!["input_ids" => Tensor::from_array(([1,64],tokens))?];
    if session
        .inputs
        .iter()
        .any(|input| input.name == "attention_mask")
    {
        inputs.push((
            "attention_mask".into(),
            Tensor::from_array(([1, 64], mask))?.into(),
        ));
    }
    let name = match profile {
        Profile::NaFlexInt8 => "embeddings",
        Profile::Fixed => "pooler_output",
    };
    let output = session.run(inputs).with_context(|| match profile {
        Profile::Fixed => "encode SigLIP visual query",
        Profile::NaFlexInt8 => {
            "encode NaFlex INT8 query with a compatible ONNX Runtime (tested with 1.31.0)"
        }
    })?;
    vector(&output, name)
}

fn vector(output: &ort::session::SessionOutputs<'_>, name: &str) -> Result<Vec<f32>> {
    let (shape, data) = output
        .get(name)
        .with_context(|| format!("missing SigLIP output {name}"))?
        .try_extract_tensor::<f32>()?;
    ensure!(
        shape.as_ref() == [1, DIMS as i64],
        "invalid SigLIP output shape"
    );
    let norm = data.iter().map(|v| v * v).sum::<f32>().sqrt();
    ensure!(norm.is_finite() && norm > 0.0, "invalid visual vector");
    Ok(data.iter().map(|v| v / norm).collect())
}

fn open(ws: &Workspace, write: bool, profile: Profile) -> Result<Option<Connection>> {
    let path = ws.root.join(profile.store());
    if path.try_exists()? {
        ensure!(
            !crate::ingestion::is_link(&fs::symlink_metadata(&path)?),
            "vision index must be local"
        );
    } else if !write {
        return Ok(None);
    }
    let db = if write {
        Connection::open(path)?
    } else {
        Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY)?
    };
    db.busy_timeout(Duration::from_secs(5))?;
    if write {
        db.pragma_update(None, "journal_mode", "WAL")?;
        db.execute_batch("CREATE TABLE IF NOT EXISTS vectors(
            id TEXT PRIMARY KEY, source TEXT NOT NULL, version INTEGER NOT NULL,
            digest TEXT NOT NULL, vec BLOB NOT NULL); CREATE INDEX IF NOT EXISTS vectors_scope ON vectors(source)")?;
    }
    Ok(Some(db))
}

fn targets(parent: &Workspace, scope: Option<&str>) -> Result<Vec<(PathBuf, Option<String>)>> {
    let mut targets = large_source::published_origins(parent, scope)?
        .into_iter()
        .map(|(leaf, _)| (leaf, None))
        .collect::<Vec<_>>();
    if parent.active()?.is_some()
        && scope.is_none_or(|id| parent.roots().is_ok_and(|r| r.contains_key(id)))
    {
        targets.insert(0, (parent.root.clone(), scope.map(str::to_owned)));
    }
    Ok(targets)
}

pub(crate) fn has_index(parent: &Workspace, scope: Option<&str>, profile: Profile) -> Result<bool> {
    for (path, _) in targets(parent, scope)? {
        if path.join(profile.store()).is_file() {
            return Ok(true);
        }
    }
    Ok(false)
}

#[derive(Default, Serialize)]
pub struct IndexReport {
    pub indexed: usize,
    pub reused: usize,
    pub failed: usize,
    pub errors: Vec<String>,
}

pub fn index(
    data: &Path,
    model: &Path,
    scope: Option<&str>,
    profile: Profile,
) -> Result<IndexReport> {
    profile.verify_assets(model)?;
    let parent = Workspace::open(data, None, false)?;
    let _parent_lease = parent.reader()?;
    let mut report = IndexReport::default();
    let mut encoder = None;
    for (target, scope) in targets(&parent, scope)? {
        let ws = Workspace::open(&target, None, false)?;
        let _lease = ws.reader()?;
        let Some(generation) = ws.active()? else {
            continue;
        };
        let roots = ws.roots()?;
        let catalog = ws.catalog()?;
        let mut objects = catalog.prepare(
            "SELECT object_json FROM knowledge_objects
            WHERE generation=?1 AND json_type(object_json,'$.source.visual')='object'
              AND json_extract(object_json,'$.source.visual.type') IN ('image','video_frame')
            ORDER BY json_extract(object_json,'$.source.file_id'),object_id",
        )?;
        let mut rows = objects.query([generation])?;
        let Some(mut db) = open(&ws, true, profile)? else {
            continue;
        };
        let tx = db.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
        tx.execute_batch("CREATE TEMP TABLE seen(id TEXT PRIMARY KEY)")?;
        let mut pending: Vec<Object> = Vec::new();
        while let Some(row) = rows.next()? {
            let object: Object = serde_json::from_str(row.get_ref(0)?.as_str()?)?;
            let source = &object.source;
            if profile != Profile::Fixed
                && matches!(
                    source.visual,
                    Some(VisualLocation::Image { tile: Some(_), .. })
                )
            {
                continue;
            }
            if roots
                .get(&source.source_id)
                .filter(|_| scope.as_ref().is_none_or(|id| id == &source.source_id))
                .is_none()
            {
                continue;
            }
            tx.execute("INSERT INTO seen VALUES (?1)", [&object.id])?;
            let exists = tx
                .query_row(
                    "SELECT 1 FROM vectors WHERE id=?1 AND version=?2 AND digest=?3",
                    params![object.id, source.version, source.file_hash],
                    |r| r.get::<_, i64>(0),
                )
                .optional()?
                .is_some();
            if exists {
                report.reused += 1;
                continue;
            }
            if encoder.is_none() {
                encoder = Some(session(model, profile.vision())?);
            }
            if let Some(last) = pending
                .first()
                .filter(|last| last.source.file_id != source.file_id)
            {
                index_file(
                    &tx,
                    &ws,
                    &roots[&last.source.source_id],
                    encoder.as_mut().expect("encoder ready"),
                    &pending,
                    &mut report,
                    profile,
                )?;
                pending.clear();
            }
            pending.push(object);
        }
        if let Some(last) = pending.first() {
            index_file(
                &tx,
                &ws,
                &roots[&last.source.source_id],
                encoder.as_mut().expect("encoder ready"),
                &pending,
                &mut report,
                profile,
            )?;
        }
        tx.execute("DELETE FROM vectors WHERE (?1 IS NULL OR source=?1) AND id NOT IN (SELECT id FROM seen)",[scope.as_deref()])?;
        ensure!(
            ws.active()? == Some(generation),
            "index changed; retry the vision build"
        );
        tx.commit()?;
    }
    Ok(report)
}

fn index_file(
    tx: &rusqlite::Transaction<'_>,
    ws: &Workspace,
    root: &Path,
    encoder: &mut Session,
    objects: &[Object],
    report: &mut IndexReport,
    profile: Profile,
) -> Result<()> {
    let source = &objects[0].source;
    let result = (|| -> Result<_> {
        ws.verify_source(source, root)?;
        let encoded = objects
            .iter()
            .map(|object| encode_image(encoder, object, profile))
            .collect::<Vec<_>>();
        ws.verify_source(source, root)?;
        Ok(encoded)
    })();
    let mut failure = |message: &str, count: usize| {
        report.failed += count;
        if report.errors.len() < 12 {
            report.errors.push(format!("{}: {message}", source.path));
        }
    };
    match result {
        Ok(encoded) => {
            for (object, vector) in objects.iter().zip(encoded) {
                match vector {
                    Ok(vector) => {
                        let bytes = vector
                            .into_iter()
                            .flat_map(f32::to_le_bytes)
                            .collect::<Vec<_>>();
                        tx.execute(
                            "INSERT OR REPLACE INTO vectors VALUES (?1,?2,?3,?4,?5)",
                            params![
                                object.id,
                                source.source_id,
                                source.version,
                                source.file_hash,
                                bytes
                            ],
                        )?;
                        report.indexed += 1;
                    }
                    Err(error) => failure(&format!("{error:#}"), 1),
                }
            }
        }
        Err(error) => failure(&format!("{error:#}"), objects.len()),
    }
    Ok(())
}

#[derive(Serialize)]
pub struct ResultSet {
    pub generation: Option<i64>,
    pub embedding_model: &'static str,
    pub evidence: Vec<Evidence>,
}

pub fn search(
    data: &Path,
    model: &Path,
    query: &str,
    scope: Option<&str>,
    limit: usize,
    profile: Profile,
) -> Result<ResultSet> {
    search_kind(data, model, query, scope, limit, profile, None)
}

pub(crate) fn search_kind(
    data: &Path,
    model: &Path,
    query: &str,
    scope: Option<&str>,
    limit: usize,
    profile: Profile,
    kind: Option<&str>,
) -> Result<ResultSet> {
    ensure!(
        !query.trim().is_empty() && query.len() <= 4096 && (1..=30).contains(&limit),
        "invalid visual query or result limit"
    );
    profile.verify_assets(model)?;
    let parent = Workspace::open(data, None, false)?;
    let _parent_lease = parent.reader()?;
    let targets = targets(&parent, scope)?;
    let query = encode_query(model, query, profile)?;
    let mut best = Vec::new();
    for (target, scope) in targets {
        let ws = Workspace::open(&target, None, false)?;
        let Some(db) = open(&ws, false, profile)? else {
            continue;
        };
        let authorized = ws.roots()?;
        let mut stmt;
        let mut rows;
        if let Some(kind) = kind {
            let _catalog = ws.catalog()?;
            let Some(generation) = ws.active()? else {
                continue;
            };
            let path = ws.root.join("catalog.db");
            db.execute(
                "ATTACH DATABASE ?1 AS source_catalog",
                [path.as_os_str().to_string_lossy().as_ref()],
            )?;
            stmt = db.prepare("SELECT v.id,v.source,v.version,v.digest,v.vec FROM vectors v
                JOIN source_catalog.knowledge_objects o ON o.object_id=v.id AND o.generation=?2
                WHERE (?1 IS NULL OR v.source=?1) AND json_extract(o.object_json,'$.source.visual.type')=?3")?;
            rows = stmt.query(params![scope.as_deref(), generation, kind])?;
        } else {
            stmt = db.prepare(
                "SELECT id,source,version,digest,vec FROM vectors WHERE ?1 IS NULL OR source=?1",
            )?;
            rows = stmt.query([scope.as_deref()])?;
        }
        while let Some(row) = rows.next()? {
            if !authorized.contains_key(row.get_ref(1)?.as_str()?) {
                continue;
            }
            let bytes = row.get_ref(4)?.as_blob()?;
            if bytes.len() != DIMS * 4 {
                continue;
            }
            let score = query
                .iter()
                .zip(bytes.chunks_exact(4))
                .map(|(a, b)| a * f32::from_le_bytes(b.try_into().expect("four bytes")))
                .sum::<f32>();
            if score.is_finite() {
                best.push((
                    score,
                    row.get::<_, String>(0)?,
                    row.get::<_, i64>(2)?,
                    row.get::<_, String>(3)?,
                ));
            }
            if best.len() >= limit * 24 {
                best.sort_by(|a, b| b.0.total_cmp(&a.0).then_with(|| a.1.cmp(&b.1)));
                best.truncate(limit * 12);
            }
        }
    }
    best.sort_by(|a, b| b.0.total_cmp(&a.0).then_with(|| a.1.cmp(&b.1)));
    let mut files = BTreeSet::new();
    let mut evidence = Vec::new();
    for (score, id, version, digest) in best {
        let citation = crate::workspace::evidence(data, &id, Some(version))?;
        let Some(source) = citation
            .source
            .filter(|s| s.visual.is_some() && s.file_hash == digest)
        else {
            continue;
        };
        let moment = if kind.is_some() {
            None
        } else {
            source
                .visual
                .as_ref()
                .and_then(crate::model::VisualLocation::timestamp)
        };
        if citation.status != "current" || !files.insert((source.file_id.clone(), moment)) {
            continue;
        }
        let excerpt = citation
            .text
            .unwrap_or_default()
            .chars()
            .take(500)
            .collect::<String>();
        evidence.push(Evidence {
            root_id: id.clone(),
            root_version: version,
            object_id: id.clone(),
            kind: "chunk".into(),
            score,
            relation: "VISUAL_MATCH".into(),
            relation_evidence_id: id,
            relation_evidence_version: version,
            method: profile.model().into(),
            confidence: 0.0,
            depth: 0,
            source,
            excerpt_start_byte: Some(0),
            excerpt_end_byte: Some(excerpt.len()),
            excerpt,
            path: vec![],
            preparation: None,
            message: None,
        });
        if evidence.len() >= limit {
            break;
        }
    }
    Ok(ResultSet {
        generation: parent.active()?,
        embedding_model: profile.model(),
        evidence,
    })
}
