//! Local, version-checked slide evidence. Never follow package links or trust the
//! original after preview verification without hashing the bytes again.
use crate::{compute::ModelSession, model::hash, workspace::Citation};
use anyhow::{Context, Result, ensure};
use image::imageops::FilterType;
use ort::value::Tensor;
use std::{
    fs,
    io::{Cursor, Read},
    path::PathBuf,
};

struct Recognizer {
    encoder: ModelSession,
    decoder: ModelSession,
    tokens: tokenizers::Tokenizer,
}
impl Recognizer {
    fn open() -> Result<Self> {
        let dir = std::env::var_os("KB_FORMULA_MODEL")
            .map(PathBuf::from)
            .unwrap_or(std::env::current_exe()?.with_file_name("formula"));
        let check = |name: &str, expected: &str| -> Result<PathBuf> {
            let p = dir.join(name);
            ensure!(
                fs::metadata(&p)?.len() < 90_000_000 && hash(&fs::read(&p)?) == expected,
                "unexpected formula model"
            );
            Ok(p)
        };
        let enc = check(
            "encoder_model.onnx",
            "bd8d5c322792e9ec45793af5569e9748f82a3d728a9e00213dbfc56c1486f37d",
        )?;
        let dec = check(
            "decoder_model.onnx",
            "fd0f92d7a012f3dae41e1ac79421aea0ea888b5a66cb3f9a004e424f82f3daed",
        )?;
        let tok = check(
            "tokenizer.json",
            "3e2ab757277d22639bec28c9d7972e352d3d1dba223051fa674002dc5ab64df3",
        )?;
        Ok(Self {
            encoder: ModelSession::open(enc, "math")?,
            decoder: ModelSession::open(dec, "math")?,
            tokens: tokenizers::Tokenizer::from_file(tok).map_err(|e| anyhow::anyhow!("{e}"))?,
        })
    }
    fn read(&mut self, img: &image::DynamicImage) -> Result<String> {
        let rgb = img.resize_exact(384, 384, FilterType::CatmullRom).to_rgb8();
        let mut pixels = vec![0f32; 3 * 384 * 384];
        for (i, p) in rgb.pixels().enumerate() {
            for ch in 0..3 {
                pixels[ch * 384 * 384 + i] = p[ch] as f32 / 127.5 - 1.;
            }
        }
        let hidden = self.encoder.run(
            ort::inputs!["pixel_values"=>Tensor::from_array(([1,3,384,384],pixels))?],
            |o| Ok(o[0].try_extract_tensor::<f32>()?.1.to_vec()),
        )?;
        let h = Tensor::from_array(([1, 578, 384], hidden))?;
        let mut ids = vec![2i64];
        let start = std::time::Instant::now();
        while ids.len() < 145 && start.elapsed().as_secs() < 5 {
            let next = self.decoder.run(
                ort::inputs!["input_ids"=>Tensor::from_array(([1,ids.len()],ids.clone()))?,
                "encoder_hidden_states"=>&h],
                |o| {
                    let data = o[0].try_extract_tensor::<f32>()?.1;
                    let last = data
                        .chunks_exact(1200)
                        .next_back()
                        .context("missing logits")?;
                    Ok(last
                        .iter()
                        .enumerate()
                        .max_by(|a, b| a.1.total_cmp(b.1))
                        .unwrap()
                        .0 as i64)
                },
            )?;
            if next == 2 {
                let tokens = ids[1..].iter().map(|x| *x as u32).collect::<Vec<_>>();
                let s = self
                    .tokens
                    .decode(&tokens, true)
                    .map_err(|e| anyhow::anyhow!("{e}"))?;
                ensure!(
                    s.len() > 5
                        && s.contains(['=', '<', '>', '^', '_', '+', '-'])
                        && s.contains('\\'),
                    "not math"
                );
                return Ok(s);
            }
            ids.push(next);
        }
        anyhow::bail!("formula token budget exceeded")
    }
}

pub struct Picture {
    pub bytes: Vec<u8>,
    pub mime: &'static str,
    pub formula: Option<String>,
}
pub fn pictures(proof: &Citation) -> Result<Vec<Picture>> {
    let src = proof.source.as_ref().context("missing source")?;
    ensure!(
        proof.status == "current" && src.offset_basis.starts_with("office-pptx-slide-"),
        "expected verified local slide"
    );
    extract(src, &mut None, 2)
}
fn extract(
    src: &crate::model::SourceRef,
    model: &mut Option<Option<Recognizer>>,
    limit: usize,
) -> Result<Vec<Picture>> {
    let mut bytes = Vec::new();
    fs::File::open(&src.path)?
        .take(crate::ingestion::MAX_DOCUMENT_BYTES + 1)
        .read_to_end(&mut bytes)?;
    ensure!(hash(&bytes) == src.file_hash, "source changed");
    let mut out = Vec::new();

    let mut count = 0;
    let mut total = 0;
    for data in crate::office::slide_images(&bytes, src.page.context("missing page")?)? {
        #[cfg(windows)]
        let data = if data.starts_with(&[0xd7, 0xcd, 0xc6, 0x9a]) {
            let Some(png) = wmf::render(&data) else {
                continue;
            };
            png
        } else {
            data
        };
        let mime = match image::guess_format(&data) {
            Ok(image::ImageFormat::Png) => "image/png",
            Ok(image::ImageFormat::Jpeg) => "image/jpeg",
            _ => continue,
        };
        let Ok((w, h)) = image::ImageReader::new(Cursor::new(&data))
            .with_guessed_format()?
            .into_dimensions()
        else {
            continue;
        };
        if w as u64 * h as u64 > 12_000_000 || w > 12000 || h > 12000 {
            continue;
        }
        total += data.len();
        if total > 5_000_000 {
            break;
        }
        let mut formula = None;
        if count < limit
            && w >= 120
            && h >= 18
            && w >= h * 2
            && let Ok(img) = decode(&data)
        {
            let gray = img.thumbnail(160, 100).to_luma8();
            if gray.as_raw().iter().filter(|v| **v > 220).count() * 10 > gray.as_raw().len() * 6 {
                count += 1;
                if let Some(reader) = model.get_or_insert_with(|| Recognizer::open().ok()) {
                    formula = reader.read(&img).ok();
                }
            }
        }
        out.push(Picture {
            bytes: data,
            mime,
            formula,
        });
    }
    Ok(out)
}

fn decode(data: &[u8]) -> Result<image::DynamicImage> {
    let img = image::load_from_memory(data)?;
    if !img.color().has_alpha() {
        return Ok(img);
    }
    let mut rgba = img.into_rgba8();
    for px in rgba.pixels_mut() {
        let alpha = px[3] as u16;
        for c in 0..3 {
            px[c] = (255 - ((255 - px[c] as u16) * alpha / 255)) as u8;
        }
        px[3] = 255;
    }
    Ok(image::DynamicImage::ImageRgba8(rgba))
}

mod index;
#[cfg(windows)]
mod wmf;
pub(crate) use index::augment;
pub use index::{maintain, transcripts};
