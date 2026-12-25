//! E5 token windows and masked mean pooling. No workspace or storage dependencies.
use super::{E5_DIMENSIONS, normalize};
use crate::compute::ModelSession;
use anyhow::{Result, ensure};
use ort::value::Tensor;
use tokenizers::Tokenizer;

const WINDOW: usize = 480;
const STRIDE: usize = 416;
const LOOKAHEAD: usize = 128;
const PAD: i64 = 1; // XLM-R <pad>
const TOKEN_LIMIT: usize = 8192;
const ATTENTION_LIMIT: usize = 2 * 1024 * 1024;

#[derive(Default, Clone, Copy, Debug, serde::Serialize, serde::Deserialize)]
pub(crate) struct Stats {
    pub calls: usize,
    pub windows: usize,
    pub tokens: usize,
    pub padded: usize,
    pub max_rows: usize,
}
impl Stats {
    pub fn merge(&mut self, other: Self) {
        self.calls += other.calls;
        self.windows += other.windows;
        self.tokens += other.tokens;
        self.padded += other.padded;
        self.max_rows = self.max_rows.max(other.max_rows);
    }
}
struct Window {
    item: usize,
    ids: Vec<i64>,
}

fn tokens(tokenizer: &Tokenizer, text: &str) -> Result<Vec<u32>> {
    let encoding = tokenizer
        .encode(text, false)
        .map_err(|e| anyhow::anyhow!("tokenize: {e}"))?;
    Ok(encoding.get_ids().to_vec())
}

pub(super) struct Encoder {
    pub session: ModelSession,
    pub(super) tokenizer: std::sync::Arc<Tokenizer>,
    prefixes: [Vec<u32>; 2],
    type_ids: bool,
    pub stats: Stats,
}

impl Encoder {
    pub fn new(session: ModelSession, mut tokenizer: Tokenizer) -> Result<Self> {
        tokenizer
            .with_truncation(None)
            .map_err(|e| anyhow::anyhow!("tokenizer: {e}"))?;
        tokenizer.with_padding(None);
        for (name, id) in [("<s>", 0), ("<pad>", 1), ("</s>", 2)] {
            ensure!(
                tokenizer.token_to_id(name) == Some(id),
                "unexpected pinned tokenizer special tokens"
            );
        }
        let prefixes = [
            tokens(&tokenizer, "passage: ")?,
            tokens(&tokenizer, "query: ")?,
        ];
        let type_ids = session
            .inner
            .inputs
            .iter()
            .any(|i| i.name == "token_type_ids");
        Ok(Self {
            session,
            tokenizer: std::sync::Arc::new(tokenizer),
            prefixes,
            type_ids,
            stats: Stats::default(),
        })
    }

    pub(super) fn sibling(&self) -> Result<Self> {
        Ok(Self {
            session: self.session.cpu_sibling()?,
            tokenizer: self.tokenizer.clone(),
            prefixes: self.prefixes.clone(),
            type_ids: self.type_ids,
            stats: Stats::default(),
        })
    }

    pub fn encode(
        &mut self,
        texts: &[&str],
        query: bool,
        rows: Option<usize>,
    ) -> Result<Vec<Vec<f32>>> {
        let mut sums = vec![vec![0.; E5_DIMENSIONS]; texts.len()];
        let mut pending = Vec::with_capacity(LOOKAHEAD.min(texts.len()));
        for (item, text) in texts.iter().enumerate() {
            let encoding = self
                .tokenizer
                .encode(*text, false)
                .map_err(|e| anyhow::anyhow!("tokenize: {e}"))?;
            let ids = encoding.get_ids();
            for start in (0..ids.len().max(1)).step_by(STRIDE) {
                let end = (start + WINDOW).min(ids.len());
                let prefix = &self.prefixes[query as usize];
                let mut values = Vec::with_capacity(2 + prefix.len() + end - start);
                values.push(0);
                values.extend(
                    prefix
                        .iter()
                        .chain(&ids[start..end])
                        .copied()
                        .map(i64::from),
                );
                values.push(2);
                ensure!(
                    values.len() <= 512,
                    "embedding window exceeds model context"
                );
                pending.push(Window { item, ids: values });
                if pending.len() == LOOKAHEAD {
                    self.flush(&mut pending, &mut sums, rows)?;
                }
                if end == ids.len() {
                    break;
                }
            }
        }
        self.flush(&mut pending, &mut sums, rows)?;
        for sum in &mut sums {
            normalize(sum)?;
        }
        Ok(sums)
    }

    fn flush(
        &mut self,
        pending: &mut Vec<Window>,
        sums: &mut [Vec<f32>],
        rows: Option<usize>,
    ) -> Result<()> {
        // Group similar lengths, but restore input and long-window order before summing.
        let mut order = (0..pending.len()).collect::<Vec<_>>();
        if rows != Some(1) {
            order.sort_unstable_by_key(|&i| std::cmp::Reverse(pending[i].ids.len()));
        }
        let mut vectors = vec![Vec::new(); order.len()];
        let mut remaining = &order[..];
        while let Some(&first) = remaining.first() {
            let width = pending[first].ids.len();
            let target = rows.unwrap_or_else(|| default_rows(self.session.is_gpu(), width));
            let limit = capacity(target, width).min(remaining.len());
            // Avoid padding a group of very short messages to one outlier.
            let count = remaining[..limit]
                .iter()
                .take_while(|&&i| pending[i].ids.len() * 2 >= width)
                .count();
            let (group, rest) = remaining.split_at(count);
            let pooled = self.infer(pending, group, width)?;
            for (&slot, v) in group.iter().zip(pooled) {
                vectors[slot] = v;
            }
            remaining = rest;
        }
        for (window, vector) in pending.drain(..).zip(vectors) {
            for (sum, v) in sums[window.item].iter_mut().zip(vector) {
                *sum += v;
            }
        }
        Ok(())
    }

    fn infer(
        &mut self,
        windows: &[Window],
        group: &[usize],
        width: usize,
    ) -> Result<Vec<Vec<f32>>> {
        let rows = group.len();
        let mut ids = vec![PAD; rows * width];
        let mut mask = vec![0_i64; rows * width];
        let mut used = 0;
        for (row, &i) in group.iter().enumerate() {
            let input = &windows[i].ids;
            let range = row * width..row * width + input.len();
            ids[range.clone()].copy_from_slice(input);
            mask[range].fill(1);
            used += input.len();
        }
        let shape = [rows, width];
        let mut inputs = ort::inputs![
            "input_ids"=>Tensor::from_array((shape,ids))?,
            "attention_mask"=>Tensor::from_array((shape,mask))?
        ];
        if self.type_ids {
            inputs.push((
                "token_type_ids".into(),
                Tensor::from_array((shape, vec![0_i64; rows * width]))?.into(),
            ));
        }
        let result = self.session.run(inputs, |outputs| {
            let (shape, data) = outputs[0].try_extract_tensor::<f32>()?;
            ensure!(
                shape.as_ref() == [rows as i64, width as i64, E5_DIMENSIONS as i64],
                "unexpected model output shape"
            );
            data.chunks_exact(width * E5_DIMENSIONS)
                .zip(group)
                .map(|(row, &i)| {
                    let len = windows[i].ids.len();
                    let mut pooled = vec![0.; E5_DIMENSIONS];
                    for token in row.chunks_exact(E5_DIMENSIONS).take(len) {
                        for (sum, value) in pooled.iter_mut().zip(token) {
                            *sum += *value / len as f32;
                        }
                    }
                    normalize(&mut pooled)?;
                    Ok(pooled)
                })
                .collect()
        })?;
        self.stats.calls += 1;
        self.stats.windows += rows;
        self.stats.max_rows = self.stats.max_rows.max(rows);
        self.stats.tokens += used;
        self.stats.padded += rows * width - used;
        Ok(result)
    }
}

fn capacity(rows: usize, width: usize) -> usize {
    rows.clamp(1, 64)
        .min(TOKEN_LIMIT / width)
        .min(ATTENTION_LIMIT / (width * width))
}

fn default_rows(gpu: bool, width: usize) -> usize {
    if !gpu {
        return if width <= 64 { 32 } else { 1 };
    }
    if std::env::var("KB_DESKTOP_WORK").as_deref() == Ok("eco") {
        return 8;
    }
    if width <= 128 { 64 } else { 32 }
}
