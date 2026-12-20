//! Supplemental local index. Indexing never publishes machine guesses as document text.
//! Only the ordinary search renderer can return a hit, after source and version checks.
use super::*;
use crate::{engines::Hit, model::Object, store::Workspace, vision};
use rusqlite::{OptionalExtension, params};
use std::path::Path;

fn directory() -> Option<PathBuf> {
    if let Some(d) = std::env::var_os("KB_VISION_MODEL_DIR") {
        return Some(d.into());
    }
    let bundle = std::env::current_exe().ok()?.with_file_name("vision-model");
    if bundle.is_dir() {
        return Some(bundle);
    }
    Some(
        crate::embedding::desktop_model_root()
            .unwrap_or_else(|| PathBuf::from(".local/models"))
            .join("siglip2-ba1f3b0"),
    )
}
fn bytes(v: &[f32]) -> Vec<u8> {
    v.iter().flat_map(|x| x.to_le_bytes()).collect()
}
fn dot(v: &[f32], blob: &[u8]) -> f32 {
    if blob.len() != v.len() * 4 {
        return 0.;
    }
    v.iter()
        .zip(blob.chunks_exact(4))
        .map(|(a, b)| a * f32::from_le_bytes(b.try_into().unwrap()))
        .sum()
}
const SCHEMA: &str = "CREATE TABLE IF NOT EXISTS slide_index(
 generation INTEGER,source TEXT,id TEXT,profile TEXT,transcript TEXT,semantic BLOB,visual BLOB,
 PRIMARY KEY(generation,source,id)) WITHOUT ROWID";
/// Process one bounded batch. No SQLite writer lock during inference.
pub fn maintain(data: &Path, root: &Path) -> Result<Option<(usize, usize, usize)>> {
    let ws = Workspace::open(data, None, false)?;
    let _lease = ws.reader()?;
    let root = crate::ingestion::canonical(root)?;
    let part = crate::large_source::list(data)?
        .into_iter()
        .find(|s| s.enabled && s.root == root);
    let paths = if let Some(s) = part {
        crate::large_source::leaves(&ws, Some(&s.id))?
    } else {
        vec![data.to_owned()]
    };
    let dir = directory().filter(|p| p.join("vision_model_quantized.onnx").is_file());
    let ocr = crate::office::Ocr::configured()?;
    let formula = std::env::var_os("KB_FORMULA_MODEL")
        .map(PathBuf::from)
        .unwrap_or(std::env::current_exe()?.with_file_name("formula"))
        .join("encoder_model.onnx")
        .is_file();
    if dir.is_none() && ocr.is_none() && !formula {
        return Ok(None);
    }
    let profile = format!(
        "v3:{}:{formula}:{:?}",
        dir.is_some(),
        ocr.as_ref().map(|o| o.profile())
    );
    for path in paths {
        let leaf = Workspace::open(&path, None, false)?;
        let Some(g) = leaf.active()? else { continue };
        let Some((source, _)) = leaf.roots()?.into_iter().find(|(_, r)| r == &root) else {
            continue;
        };
        let mut conn = leaf.catalog()?;
        conn.execute_batch(SCHEMA)?;
        conn.execute("DELETE FROM slide_index WHERE generation<?1", [g])?;
        let rows=conn.prepare("SELECT object_json FROM knowledge_objects o WHERE generation=?1 AND source_id=?2
          AND object_id GLOB 'pptx-chunk-*' AND instr(object_json,'嵌入图片')>0
          AND NOT EXISTS (SELECT 1 FROM slide_index WHERE generation=?1 AND source=?2 AND id=o.object_id AND profile=?3)
          ORDER BY object_id LIMIT 12")?.query_map(params![g,source,profile],|r|r.get::<_,String>(0))?.collect::<rusqlite::Result<Vec<_>>>()?;
        if rows.is_empty() {
            continue;
        }
        let mut encoder = dir.as_ref().map(|d| vision::slide_encoder(d)).transpose()?;
        let mut reader = None;
        let mut batch = vec![];
        let mut count = 0;
        let mut recognized = 0;
        let start = std::time::Instant::now();
        for row in rows {
            let o: Object = serde_json::from_str(&row)?;
            let mut vectors = Vec::new();
            let mut text = String::new();
            if o.source.offset_basis.starts_with("office-pptx-slide-")
                && o.source.source_id == source
                && leaf.verify_source(&o.source, &root).is_ok()
                && let Ok(pics) = extract(&o.source, &mut reader, 8)
            {
                for (i, p) in pics.into_iter().enumerate() {
                    if let Some(s) = p.formula {
                        text.push_str(&format!("\n图片 {} 公式 equation: {s}", i + 1));
                        recognized += 1;
                    } else if let Some(ocr) = &ocr
                        && let Ok(s) = ocr.image(&p.bytes)
                    {
                        text.push_str(&format!(
                            "\n图片 {} OCR: {}",
                            i + 1,
                            s.chars().take(512).collect::<String>()
                        ));
                    }
                    if let Some(enc) = &mut encoder
                        && let Ok(img) = decode(&p.bytes)
                        && img.width().max(img.height()) >= 96
                    {
                        vectors.extend(bytes(&vision::slide_image(enc, &img)?));
                        count += 1;
                    }
                }
            }
            batch.push((o, text, vectors));
            if start.elapsed().as_secs() >= 18 {
                break;
            }
        }
        let (_, model, _) = leaf.search_header(g)?;
        let texts = batch
            .iter()
            .filter(|(_, s, _)| !s.is_empty())
            .map(|(o, s, _)| format!("{}\n{s}\n{}", crate::headings::extract(&o.text), o.text))
            .collect::<Vec<_>>();
        let mut semantic = if let Some(m) = model
            && !texts.is_empty()
        {
            crate::embedding::Provider::memory_passages(
                &m,
                &texts.iter().map(String::as_str).collect::<Vec<_>>(),
            )?
        } else {
            vec![]
        }
        .into_iter();
        ensure!(
            leaf.active()? == Some(g) && leaf.roots()?.get(&source) == Some(&root),
            "slide index source changed"
        );
        let tx = conn.transaction()?;
        for (o, text, visual) in &batch {
            let sem = if text.is_empty() {
                vec![]
            } else {
                semantic.next().unwrap_or_default()
            };
            tx.execute(
                "INSERT OR REPLACE INTO slide_index VALUES(?1,?2,?3,?4,?5,?6,?7)",
                params![g, source, o.id, profile, text, bytes(&sem), visual],
            )?;
        }
        tx.commit()?;
        return Ok(Some((batch.len(), count, recognized)));
    }
    Ok(None)
}

pub(crate) fn augment(
    view: &crate::SearchView,
    scope: Option<&str>,
    q: &str,
    e5: &[f32],
    cached: &mut Option<(String, Vec<f32>)>,
    hits: &mut Vec<Hit>,
    depth: usize,
) -> Result<()> {
    let db = view.workspace.catalog()?;
    if !db.table_exists(None, "slide_index")? {
        return Ok(());
    }
    let mut stmt=db.prepare("SELECT id,semantic,visual FROM slide_index WHERE generation=?1 AND (?2 IS NULL OR source=?2) AND (length(semantic)>0 OR length(visual)>0)")?;
    let mut rows = stmt.query(params![view.generation, scope])?;
    let mut extra = Vec::new();
    let mut images = Vec::new();
    // The word 视图 (database view) does not indicate a picture.
    let lower = q.to_lowercase().replace("视图", "");
    let visual = [
        "图",
        "绘",
        "照片",
        "形状",
        "公式",
        "chart",
        "plot",
        "figure",
        "diagram",
        "image",
        "photo",
        "equation",
        "graph",
        "screenshot",
    ]
    .iter()
    .any(|s| lower.contains(s));
    let math = [
        "公式",
        "概率",
        "求和",
        "表达式",
        "方程",
        "约束",
        "代价",
        "函数",
        "equation",
        "formula",
        "\\sum",
        "\\frac",
        "∑",
        "=",
        "^",
        "∫",
        "求导",
        "梯度",
        "数学",
        "最小化",
        "最大化",
    ]
    .iter()
    .any(|t| lower.contains(t));
    if !visual && !math && std::env::var_os("KB_OCR_TESSERACT").is_none() {
        return Ok(());
    }
    while let Some(row) = rows.next()? {
        let sem = row.get_ref(1)?.as_blob()?;
        let img = row.get_ref(2)?.as_blob()?;
        let id = row.get::<_, String>(0)?;
        if !sem.is_empty() {
            extra.push(Hit {
                id: id.clone(),
                score: dot(e5, sem) - if math { 0.012 } else { 0.085 },
            })
        }
        if visual && !img.is_empty() {
            if cached.as_ref().is_none_or(|(k, _)| k != q) {
                *cached = Some((
                    q.to_owned(),
                    directory()
                        .and_then(|p| vision::slide_query(&p, q).ok())
                        .unwrap_or_default(),
                ));
            }
            if let Some((_, v)) = cached
                && !v.is_empty()
            {
                let score = img
                    .chunks_exact(v.len() * 4)
                    .map(|b| dot(v, b))
                    .fold(0f32, f32::max);
                images.push(Hit { id, score });
            }
        }
        for list in [&mut extra, &mut images] {
            if list.len() > depth * 3 {
                list.sort_by(|a, b| b.score.total_cmp(&a.score));
                list.truncate(depth);
            }
        }
    }
    // Cosines from unrelated encoders are not commensurate. Reserve a small
    // visual shortlist near rank 9, keeping the strongest direct hits.
    images.sort_by(|a, b| b.score.total_cmp(&a.score));
    let pivot = hits
        .get(8)
        .or(hits.last())
        .map(|h| h.score)
        .unwrap_or_default();
    // A weak match on a shard with one unrelated picture is not a
    // reason to displace a direct textual result.
    let floor = images.get(3).map(|h| h.score).unwrap_or(0.0);
    // Break ties when every slide has the same caption. Do not let a
    // formula transcript suppress the closest diagram on a visual query.
    let tied = hits
        .first()
        .is_some_and(|h| (h.score - pivot).abs() < 0.003);
    if !math && tied {
        for h in &mut extra {
            h.score = h.score.min(pivot);
        }
    }
    for (i, mut h) in images.into_iter().take(2).enumerate() {
        if h.score > 0. && h.score >= floor + 0.008 {
            let bonus = if tied && !math { 0.012 } else { 0.002 };
            h.score = pivot + bonus - 0.004 * i as f32;
            extra.push(h)
        }
    }
    for h in extra {
        if let Some(old) = hits.iter_mut().find(|r| r.id == h.id) {
            old.score = old.score.max(h.score)
        } else {
            hits.push(h)
        }
    }
    hits.sort_by(|a, b| b.score.total_cmp(&a.score));
    hits.truncate(depth);
    Ok(())
}

/// IDs must have been verified by workspace::evidence before this lookup.
/// Supplemental text stays separate from the quotation and original object.
pub fn transcripts(
    data: &Path,
    proofs: &[crate::workspace::Citation],
) -> Result<std::collections::BTreeMap<String, String>> {
    let mut out = std::collections::BTreeMap::new();
    let wanted = proofs
        .iter()
        .filter(|p| {
            p.status == "current"
                && p.object_id.starts_with("pptx-chunk-")
                && p.text.as_ref().is_some_and(|s| s.contains("嵌入图片"))
        })
        .collect::<Vec<_>>();
    if wanted.is_empty() {
        return Ok(out);
    }
    let ws = Workspace::open(data, None, false)?;
    let _lease = ws.reader()?;
    let mut groups = std::collections::BTreeMap::<PathBuf, Vec<_>>::new();
    for p in wanted {
        let Some(src) = &p.source else { continue };
        let path = match crate::large_source::evidence_origin(&ws, &p.object_id)? {
            Some((leaf, source)) if source == src.source_id => leaf,
            Some(_) => continue,
            None => data.to_owned(),
        };
        groups.entry(path).or_default().push(p);
    }
    for (path, group) in groups {
        let leaf = Workspace::open(&path, None, false)?;
        let Some(g) = leaf.active()? else { continue };
        let db = leaf.catalog()?;
        if !db.table_exists(None, "slide_index")? {
            continue;
        }
        let mut query=db.prepare("SELECT i.transcript,o.object_json FROM slide_index i JOIN knowledge_objects o ON i.generation=o.generation AND i.id=o.object_id AND i.source=o.source_id WHERE i.generation=?1 AND i.id=?2")?;
        for p in group {
            if let Some((text, json)) = query
                .query_row(params![g, p.object_id], |r| {
                    Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?))
                })
                .optional()?
            {
                let mut o: Object = serde_json::from_str(&json)?;
                if path != data {
                    o.source.source_id = p.source.as_ref().unwrap().source_id.clone();
                }
                if p.source.as_ref() == Some(&o.source)
                    && p.text.as_deref() == Some(o.text.as_str())
                {
                    out.insert(p.object_id.clone(), text);
                }
            }
        }
    }
    Ok(out)
}
