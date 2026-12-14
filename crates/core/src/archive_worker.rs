//! Private pipe protocol. Only model state and the current query survive between
//! requests. Each search reopens immutable leaves and revalidates its originals.
use crate::{RetrievalMode, SearchOptions, archive, embedding, engines, model, search_partitions};
use anyhow::{Context, Result, ensure};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    io::{BufRead, Read, Write},
    path::Path,
};

fn dot(a: &[f32], b: &[f32]) -> f32 {
    a.iter().zip(b).map(|(x, y)| x * y).sum()
}

/// Cluster a bounded, hash-ordered sample of the existing Lance vectors. No re-embedding.
pub async fn profile(path: &Path, id: &str) -> Result<Vec<Vec<f32>>> {
    let dim = match id {
        embedding::E5_ID => embedding::E5_DIMENSIONS,
        model::MODEL => model::DIMENSIONS,
        _ => anyhow::bail!("unknown archive embedding model"),
    };
    let samples = engines::previous_vectors(path, id, dim)
        .await?
        .into_values()
        .take(1024)
        .collect::<Vec<_>>();
    let mut centers = Vec::<Vec<f32>>::new();
    if let Some(first) = samples.first() {
        centers.push(first.clone());
    }
    while centers.len() < 4 && centers.len() < samples.len() {
        let closest = |v: &[f32]| centers.iter().map(|c| dot(v, c)).fold(-1.0, f32::max);
        let far = samples
            .iter()
            .min_by(|a, b| closest(a).total_cmp(&closest(b)))
            .unwrap();
        if closest(far) > 0.99999 {
            break;
        }
        centers.push(far.clone());
    }
    for _ in 0..4 {
        let mut sums = vec![vec![0.0; dim]; centers.len()];
        for v in &samples {
            let (best, _) = centers
                .iter()
                .enumerate()
                .map(|(i, c)| (i, dot(v, c)))
                .max_by(|a, b| a.1.total_cmp(&b.1))
                .unwrap();
            for (s, x) in sums[best].iter_mut().zip(v) {
                *s += x;
            }
        }
        for (c, s) in centers.iter_mut().zip(sums) {
            let norm = dot(&s, &s).sqrt();
            if norm > 1e-6 {
                *c = s.into_iter().map(|x| x / norm).collect();
            }
        }
    }
    Ok(centers)
}

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    Encode {
        model: String,
        local_model: Option<embedding::LocalModel>,
        question: String,
    },
    Search {
        question: String,
        mode: String,
        count: usize,
        limit: usize,
    },
}

pub async fn serve() -> Result<()> {
    let (root, width) = archive::batch_root()?.context("isolated worker directory required")?;
    let mut provider = None;
    let mut snapshot = model::Snapshot::empty();
    let mut encoded: Option<(String, Vec<f32>)> = None;
    loop {
        // Do not hold the input lock while the archive verifier pulls object bytes.
        let mut line = Vec::new();
        if std::io::stdin()
            .lock()
            .take(65537)
            .read_until(b'\n', &mut line)?
            == 0
        {
            return Ok(());
        }
        ensure!(
            line.len() <= 65536 && line.ends_with(b"\n"),
            "invalid request length"
        );
        let result: Value = match serde_json::from_slice::<Request>(&line)? {
            Request::Encode {
                model,
                local_model,
                question,
            } => {
                ensure!(
                    !question.trim().is_empty() && question.len() <= 4096,
                    "invalid query"
                );
                if provider.is_none() {
                    snapshot.model = model;
                    snapshot.local_model = local_model;
                    provider = Some(embedding::Provider::open(&snapshot)?);
                } else {
                    ensure!(
                        snapshot.model == model && snapshot.local_model == local_model,
                        "model changed"
                    );
                }
                let vector = provider.as_mut().unwrap().embed(&question, true)?;
                let reply = json!({"vector":vector});
                encoded = Some((question, vector));
                reply
            }
            Request::Search {
                question,
                mode,
                count,
                limit,
            } => {
                ensure!(
                    (1..=width).contains(&count) && (1..=20).contains(&limit),
                    "invalid worker bounds"
                );
                let retrieval_mode = mode.parse::<RetrievalMode>()?;
                let prepared = match retrieval_mode {
                    RetrievalMode::Lexical => None,
                    RetrievalMode::Hybrid | RetrievalMode::Vector => {
                        let (q, vector) = encoded.as_ref().context("encode request required")?;
                        ensure!(q == &question, "query changed");
                        Some((snapshot.model.as_str(), vector.as_slice()))
                    }
                    _ => anyhow::bail!("unsupported cloud search mode"),
                };
                let leaves = (0..count).map(|n| root.join(format!("leaf-{n}"))).collect();
                let options = SearchOptions {
                    retrieval_mode,
                    top_k: limit,
                    limit,
                    hops: 0,
                    ..Default::default()
                };
                serde_json::to_value(
                    search_partitions(&root, leaves, false, &question, options, prepared).await?,
                )?
            }
        };
        let mut out = std::io::stdout().lock();
        serde_json::to_writer(&mut out, &result)?;
        writeln!(out)?;
        out.flush()?;
    }
}
