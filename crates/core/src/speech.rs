//! Local timestamped transcription. FFmpeg and Whisper are isolated child processes.
use std::{
    fs,
    path::{Path, PathBuf},
    process::{Command, Stdio},
    time::Duration,
};

use anyhow::{Context, Result, ensure};
use serde_json::Value;

use crate::{
    ingestion::Progress,
    media::{self, Cue, Format},
    model::{ScanReport, VisualLocation, file_sha256, hash},
    speech_cache::Checkpoints,
    workspace::{Citation, evidence},
};

pub const MODEL: &str = "ggml-base-q5_1.bin";
pub const MODEL_BYTES: u64 = 59_707_625;
pub const MODEL_SHA256: &str = "422f1ae452ade6f30a004d7e5c6a43195e4433bc370bf23fac9cc591f01a8898";
pub const CACHE: &str = "whisper-base-q5-v1";
const WINDOW_MS: u64 = 180_000;
const MAX_DURATION_MS: u64 = 6 * 60 * 60 * 1000;

pub fn verify_pinned_model(path: &Path) -> Result<bool> {
    Ok(fs::metadata(path)?.len() == MODEL_BYTES && file_sha256(path)? == MODEL_SHA256)
}

pub struct Speech {
    cli: PathBuf,
    model: PathBuf,
    identity: String,
    checkpoint_profile: String,
    language: String,
}

impl Speech {
    pub fn configured() -> Result<Option<Self>> {
        // Re-read on every scan, including jobs served by an already warm desktop worker.
        if std::env::var_os("KB_DESKTOP_WORK").is_some()
            && crate::embedding::desktop_model_root().is_some_and(|p| p.join("speech.disabled").is_file())
        {
            return Ok(None);
        }
        Self::installed()
    }

    pub fn installed() -> Result<Option<Self>> {
        let explicit = std::env::var_os("KB_WHISPER_CLI")
            .zip(std::env::var_os("KB_WHISPER_MODEL"))
            .map(|(exe, model)| (PathBuf::from(exe), PathBuf::from(model), false));
        let filename = format!("whisper-cli{}", std::env::consts::EXE_SUFFIX);
        let beside = std::env::current_exe()?.parent().map(|p| p.join("speech"));
        let cache = crate::embedding::desktop_model_root().map(|p| p.join(CACHE));
        let bundled = [beside, cache].into_iter().flatten().find_map(|root| {
            let cli = root.join(&filename);
            let model = root.join(MODEL);
            (cli.is_file() && model.is_file()).then_some((cli, model, true))
        });
        let Some((cli, model, pinned)) = explicit.or(bundled) else {
            ensure!(
                std::env::var_os("KB_WHISPER_CLI").is_none()
                    && std::env::var_os("KB_WHISPER_MODEL").is_none(),
                "configure both KB_WHISPER_CLI and KB_WHISPER_MODEL"
            );
            return Ok(None);
        };
        ensure!(
            cli.is_absolute() && cli.is_file() && model.is_absolute() && model.is_file(),
            "invalid speech engine or model path"
        );
        let hash = file_sha256(&model)?;
        if pinned {
            ensure!(
                fs::metadata(&model)?.len() == MODEL_BYTES && hash == MODEL_SHA256,
                "speech model checksum mismatch"
            );
        }
        let language = std::env::var("KB_WHISPER_LANGUAGE").unwrap_or_else(|_| "auto".into());
        ensure!(
            language.len() <= 12
                && !language.is_empty()
                && language
                    .bytes()
                    .all(|b| b.is_ascii_lowercase() || b == b'-'),
            "invalid KB_WHISPER_LANGUAGE"
        );
        let checkpoint_profile =
            format!("whisper-window-v1:{hash}:{language}:{}", file_sha256(&cli)?);
        Ok(Some(Self {
            cli,
            model,
            identity: format!("whisper-{}-{}-v1", &hash[..16], language),
            checkpoint_profile,
            language,
        }))
    }

    pub fn identity(&self) -> &str {
        &self.identity
    }

    pub(crate) fn transcribe(
        &self,
        path: &Path,
        format: Format,
        cache: Option<&Checkpoints>,
        report: &mut ScanReport,
        progress: &mut Progress,
    ) -> Result<Vec<Cue>> {
        let Some(duration) = duration(path, format)? else {
            return Ok(Vec::new());
        };
        ensure!(
            duration <= MAX_DURATION_MS,
            "speech indexing supports recordings up to six hours"
        );
        let mut result = Vec::new();
        let recording = Checkpoints::recording(path)?;
        let windows = duration.div_ceil(WINDOW_MS) as usize;
        for (index, start) in (0..duration).step_by(WINDOW_MS as usize).enumerate() {
            progress.update("transcribe", path, index, Some(windows));
            let length = WINDOW_MS.min(duration - start);
            let wave = wave(path, format, start, length)?;
            let pcm = hash(&wave);
            if let Some(cache) = cache
                && let Some(cues) =
                    cache.get(&recording, start, length, &self.checkpoint_profile, &pcm)?
            {
                report.speech_windows_reused += 1;
                result.extend(cues);
                continue;
            }
            // Ignore digital silence without passing it through a language model.
            let audible = wave
                .windows(4)
                .position(|bytes| bytes == b"data")
                .is_some_and(|offset| {
                    wave[offset.saturating_add(8)..]
                        .chunks_exact(2)
                        .filter(|v| i16::from_le_bytes([v[0], v[1]]).unsigned_abs() > 128)
                        .take(256)
                        .count()
                        == 256
                });
            let cues = if audible {
                let cues = self.recognize_window(&wave, start, length)?;
                report.speech_windows_inferred += 1;
                cues
            } else {
                report.speech_windows_silent += 1;
                Vec::new()
            };
            if let Some(cache) = cache {
                cache.put(
                    &recording,
                    start,
                    length,
                    &self.checkpoint_profile,
                    &pcm,
                    &cues,
                )?;
            }
            result.extend(cues);
        }
        if let Some(cache) = cache {
            cache.trim(&recording, duration)?;
        }
        progress.update("transcribe", path, windows, Some(windows));
        Ok(result)
    }

    fn recognize_window(&self, wave: &[u8], start: u64, length: u64) -> Result<Vec<Cue>> {
        let temp = tempfile::tempdir()?;
        let audio = temp.path().join("input.wav");
        fs::write(&audio, wave)?;
        let prefix = temp.path().join("transcript");
        let output = prefix.with_extension("srt");
        let mut cmd = Command::new(&self.cli);
        cmd.args([
            "-ng",
            "-np",
            "-t",
            "4",
            "-l",
            &self.language,
            "-osrt",
            "-of",
        ])
        .arg(&prefix)
        .arg("-m")
        .arg(&self.model)
        .arg("-f")
        .arg(&audio)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x08000000);
        }
        let mut child = cmd.spawn().context("start whisper-cli")?;
        media::wait_output(&mut child, &output, 512 * 1024, Duration::from_secs(360))
            .context("local speech recognition did not finish")?;
        Ok(media::parse_cues(&fs::read_to_string(output)?)
            .into_iter()
            .filter_map(|cue| {
                let end = (start + cue.end).min(start + length);
                let begin = start + cue.start;
                (begin < end).then_some(Cue {
                    start: begin,
                    end,
                    text: cue.text,
                })
            })
            .collect())
    }
}

fn duration(path: &Path, format: Format) -> Result<Option<u64>> {
    let mut cmd = media::tool("ffprobe", "KB_FFPROBE_PATH")?;
    media::input(&mut cmd, format);
    cmd.args([
        "-select_streams",
        "a:0",
        "-show_entries",
        "stream=duration:format=duration",
        "-of",
        "json",
        "-i",
    ])
    .arg(path);
    let json: Value = serde_json::from_slice(&media::run_bounded(
        &mut cmd,
        32 * 1024,
        Duration::from_secs(15),
    )?)?;
    if json["streams"].as_array().is_none_or(Vec::is_empty)
    {
        return Ok(None);
    }
    let seconds = [&json["streams"][0]["duration"], &json["format"]["duration"]]
        .into_iter()
        .filter_map(|v| v.as_str()?.parse::<f64>().ok())
        .find(|v| v.is_finite() && *v > 0.0)
        .context("audio duration unavailable")?;
    Ok(Some((seconds * 1000.0).ceil() as u64))
}

fn wave(path: &Path, format: Format, start: u64, length: u64) -> Result<Vec<u8>> {
    let mut cmd = media::tool("ffmpeg", "KB_FFMPEG_PATH")?;
    media::input(&mut cmd, format);
    cmd.args([
        "-threads",
        "1",
        "-ss",
        &format!("{:.3}", start as f64 / 1000.0),
        "-i",
    ])
    .arg(path)
    .args([
        "-t",
        &format!("{:.3}", length as f64 / 1000.0),
        "-map",
        "0:a:0",
        "-vn",
        "-sn",
        "-dn",
        "-map_metadata",
        "-1",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        "-f",
        "wav",
        "pipe:1",
    ]);
    let mut data = media::run_bounded(&mut cmd, length * 32 + 4096, Duration::from_secs(90))?;
    // FFmpeg writes unknown RIFF lengths on a pipe. Set both lengths for local playback and Whisper.
    let marker = data
        .windows(4)
        .position(|bytes| bytes == b"data")
        .context("waveform is missing PCM data")?;
    let len = u32::try_from(data.len())?;
    ensure!(
        data.starts_with(b"RIFF") && marker >= 12 && len as usize >= marker + 8,
        "invalid PCM envelope"
    );
    data[4..8].copy_from_slice(&(len - 8).to_le_bytes());
    data[marker + 4..marker + 8].copy_from_slice(&(len - marker as u32 - 8).to_le_bytes());
    Ok(data)
}

pub fn preview(data: &Path, id: &str, version: i64) -> Result<(Citation, Vec<u8>)> {
    let first = evidence(data, id, Some(version))?;
    ensure!(
        first.status == "current",
        "audio citation is {}",
        first.status
    );
    let source = first.source.as_ref().context("missing audio location")?;
    let Some(VisualLocation::Transcript {
        start_ms, end_ms, ..
    }) = &source.visual
    else {
        anyhow::bail!("citation does not reference a speech segment");
    };
    let path = Path::new(&source.path);
    let bytes = wave(
        path,
        media::format(path).context("unknown media format")?,
        *start_ms,
        end_ms.saturating_sub(*start_ms).min(30_000),
    )?;
    let current = evidence(data, id, Some(version))?;
    ensure!(
        current.status == "current" && current.source == first.source,
        "audio citation changed during readback"
    );
    Ok((current, bytes))
}
