//! File boundaries determine verification. Tensor batches determine accelerator load.
use super::*;
use std::collections::{BTreeMap, BTreeSet};

pub(super) fn size(profile: Profile, report: &IndexReport) -> usize {
    if profile != Profile::Fixed || report.batch_retries > 0 {
        return 1;
    }
    std::env::var("KB_VISION_BATCH_SIZE")
        .ok()
        .and_then(|n| n.parse().ok())
        .filter(|n| (1..=16).contains(n))
        // The pinned int8 model computes activation scales across the batch.
        // Never vary production embeddings with unrelated files.
        .unwrap_or(1)
}

fn append(values: &mut Vec<f32>, object: &Object) -> Result<()> {
    let source = &object.source;
    let rgb = media::rgb(
        Path::new(&source.path),
        source.visual.as_ref().context("missing visual locator")?,
        224,
        224,
    )?;
    let plane = 224 * 224;
    ensure!(rgb.len() == 3 * plane, "invalid frame size");
    let start = values.len();
    values.resize(start + 3 * plane, 0.);
    for (i, pixel) in rgb.chunks_exact(3).enumerate() {
        for channel in 0..3 {
            values[start + channel * plane + i] = f32::from(pixel[channel]) / 127.5 - 1.;
        }
    }
    Ok(())
}

pub(super) fn fixed(session: &mut Session, n: usize, values: Vec<f32>) -> Result<Vec<Vec<f32>>> {
    session.run_with_policy(
        ort::inputs!["pixel_values"=>Tensor::from_array(([n,3,224,224],values))?],
        |out| {
            let (shape, data) = out
                .get("pooler_output")
                .context("missing visual output")?
                .try_extract_tensor::<f32>()?;
            ensure!(
                shape.as_ref() == [n as i64, DIMS as i64],
                "invalid visual batch"
            );
            data.chunks_exact(DIMS).map(normalize).collect()
        },
        n == 1,
    )
}

fn failure(report: &mut IndexReport, object: &Object, err: anyhow::Error) {
    report.failed += 1;
    if report.errors.len() < 12 {
        report
            .errors
            .push(format!("{}: {err:#}", object.source.path));
    }
}

pub(super) fn index(
    tx: &rusqlite::Transaction<'_>,
    ws: &Workspace,
    roots: &BTreeMap<String, PathBuf>,
    encoder: &mut Session,
    objects: &[Object],
    report: &mut IndexReport,
    profile: Profile,
) -> Result<()> {
    let verify = |object: &Object| {
        let src = &object.source;
        ws.verify_source(src, roots.get(&src.source_id).context("unknown source")?)
    };
    let mut done = Vec::with_capacity(objects.len());
    let mut trusted = BTreeSet::new();
    let mut start = 0;
    while start < objects.len() {
        let end = (start + size(profile, report)).min(objects.len());
        let mut inputs = Vec::new();
        let mut values = Vec::with_capacity((end - start) * 224 * 224 * 3);
        for object in &objects[start..end] {
            let src = &object.source;
            if !trusted.contains(&src.file_id) {
                if let Err(err) = verify(object) {
                    failure(report, object, err);
                    continue;
                }
                trusted.insert(src.file_id.clone());
            }
            if profile == Profile::Fixed {
                match append(&mut values, object) {
                    Ok(()) => inputs.push(object),
                    Err(err) => failure(report, object, err),
                }
            } else {
                let result = encode_naflex_image(
                    encoder,
                    Path::new(&src.path),
                    src.visual.as_ref().context("missing visual locator")?,
                );
                done.push((object, result));
                report.batches += 1;
                report.max_batch = 1;
            }
        }
        if !inputs.is_empty() {
            let n = inputs.len();
            match fixed(encoder, n, values) {
                Ok(vectors) => {
                    report.batches += 1;
                    report.max_batch = report.max_batch.max(n);
                    done.extend(inputs.into_iter().zip(vectors.into_iter().map(Ok)));
                }
                Err(_) if n > 1 => {
                    // Some exports/drivers support only batch=1. Keep the GPU
                    // session intact until a scalar attempt also fails.
                    report.batch_retries += 1;
                    for object in inputs {
                        let mut values = Vec::new();
                        let result = append(&mut values, object)
                            .and_then(|_| fixed(encoder, 1, values))
                            .map(|mut vs| vs.remove(0));
                        done.push((object, result));
                        report.batches += 1;
                    }
                    report.max_batch = report.max_batch.max(1);
                }
                Err(err) => failure(report, inputs[0], err),
            }
        }
        start = end;
    }
    report.backend = encoder.label();
    trusted.clear();
    for (object, result) in done {
        let src = &object.source;
        if !trusted.contains(&src.file_id) {
            if let Err(err) = verify(object) {
                failure(report, object, err);
                continue;
            }
            trusted.insert(src.file_id.clone());
        }
        match result {
            Ok(vector) => {
                let bytes = vector
                    .into_iter()
                    .flat_map(f32::to_le_bytes)
                    .collect::<Vec<_>>();
                tx.execute(
                    "INSERT OR REPLACE INTO vectors VALUES (?1,?2,?3,?4,?5)",
                    params![object.id, src.source_id, src.version, src.file_hash, bytes],
                )?;
                report.indexed += 1;
            }
            Err(err) => failure(report, object, err),
        }
    }
    Ok(())
}
