//! Bounded local extraction and versioned visual evidence.
use std::{
    ffi::OsStr,
    fmt::Write as _,
    fs,
    io::Read as _,
    path::{Path, PathBuf},
    process::{Command, Stdio},
    time::{Duration, Instant},
};

use anyhow::{Context, Result, ensure};
use image::{DynamicImage, GenericImageView, ImageDecoder, ImageReader, imageops::FilterType};
use serde_json::Value;

use crate::{
    ingestion::{canonical, is_link},
    model::VisualLocation,
    office::Ocr,
    workspace::{Citation, evidence},
};

const PIXELS: u64 = 64 * 1024 * 1024;
const JPEG_BYTES: u64 = 1536 * 1024;
pub(crate) const VIDEO_INDEX_REVISION: &str = "visual-v3";
const SUBTITLE_BYTES: u64 = 3 * 1024 * 1024;

#[derive(serde::Serialize, serde::Deserialize)]
pub(crate) struct Cue {
    pub start: u64,
    pub end: u64,
    pub text: String,
}

pub(crate) struct Sidecar {
    name: String,
    sha256: String,
    text: String,
}

pub(crate) fn sidecars(path: &Path, root: &Path) -> Result<Vec<Sidecar>> {
    if !matches!(format(path), Some(Format::Video(_))) {
        return Ok(Vec::new());
    }
    let mut tracks = Vec::new();
    for extension in ["srt", "vtt"] {
        let candidate = path.with_extension(extension);
        let meta = match fs::symlink_metadata(&candidate) {
            Ok(meta) => meta,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => continue,
            Err(error) => return Err(error.into()),
        };
        if !meta.is_file() || is_link(&meta) || !canonical(&candidate)?.starts_with(root) {
            continue;
        }
        ensure!(meta.len() <= SUBTITLE_BYTES, "subtitle file exceeds 3 MiB");
        let mut bytes = Vec::new();
        fs::File::open(&candidate)?
            .take(SUBTITLE_BYTES + 1)
            .read_to_end(&mut bytes)?;
        ensure!(
            bytes.len() as u64 <= SUBTITLE_BYTES
                && canonical(&candidate)?.starts_with(root)
                && !is_link(&fs::symlink_metadata(&candidate)?),
            "subtitle changed while reading"
        );
        let (text, _) = crate::ingestion::decode(&bytes)?;
        let name = candidate
            .file_name()
            .and_then(OsStr::to_str)
            .context("invalid subtitle filename")?
            .to_owned();
        tracks.push(Sidecar {
            name,
            sha256: crate::model::hash(&bytes),
            text,
        });
    }
    Ok(tracks)
}

pub(crate) fn sidecar_tag(tracks: &[Sidecar]) -> String {
    tracks
        .iter()
        .map(|track| format!("{}:{};", track.name, track.sha256))
        .collect()
}

pub(crate) fn verify_companion(
    path: &Path,
    root: &Path,
    locator: Option<&VisualLocation>,
) -> Result<()> {
    let Some((name, hash)) = locator.and_then(VisualLocation::companion) else {
        return Ok(());
    };
    let name_path = Path::new(name);
    ensure!(
        name_path.file_name() == Some(name_path.as_os_str())
            && matches!(
                name_path.extension().and_then(OsStr::to_str),
                Some("srt" | "vtt")
            ),
        "invalid subtitle evidence locator"
    );
    let companion = path.with_file_name(name);
    ensure!(
        hash_file(&companion, root, SUBTITLE_BYTES)?.0 == hash,
        "external subtitle changed"
    );
    Ok(())
}

#[derive(Clone, Copy)]
pub(crate) enum Format {
    Image(&'static str),
    Video(&'static str),
    Audio(&'static str),
}

impl Format {
    pub fn limit(self) -> u64 {
        match self {
            Self::Image(_) => 64 * 1024 * 1024,
            Self::Video(_) | Self::Audio(_) => 16 * 1024 * 1024 * 1024,
        }
    }
}

pub(crate) fn format(path: &Path) -> Option<Format> {
    Some(
        match path.extension()?.to_str()?.to_ascii_lowercase().as_str() {
            "png" => Format::Image("png_pipe"),
            "jpg" | "jpeg" => Format::Image("jpeg_pipe"),
            "webp" => Format::Image("webp_pipe"),
            "mp4" | "m4v" | "mov" => Format::Video("mov"),
            "webm" | "mkv" => Format::Video("matroska"),
            "wav" => Format::Audio("wav"),
            "mp3" => Format::Audio("mp3"),
            "m4a" => Format::Audio("mov"),
            "aac" => Format::Audio("aac"),
            "flac" => Format::Audio("flac"),
            "ogg" | "opus" => Format::Audio("ogg"),
            _ => return None,
        },
    )
}

pub(crate) fn hash_file(path: &Path, root: &Path, limit: u64) -> Result<(String, fs::Metadata)> {
    fn inspect(path: &Path, root: &Path, limit: u64) -> Result<fs::Metadata> {
        let meta = fs::symlink_metadata(path)?;
        ensure!(
            meta.is_file() && !is_link(&meta) && canonical(path)?.starts_with(root),
            "media outside authorized source"
        );
        ensure!(meta.len() <= limit, "media exceeds file size budget");
        Ok(meta)
    }
    let before = inspect(path, root, limit)?;
    let mut reader = fs::File::open(path)?.take(before.len() + 1);
    let mut hash = ring::digest::Context::new(&ring::digest::SHA256);
    let mut buffer = [0; 64 * 1024];
    let mut read = 0u64;
    loop {
        let len = reader.read(&mut buffer)?;
        if len == 0 {
            break;
        }
        crate::work_budget::charge(len,0);
        read += len as u64;
        hash.update(&buffer[..len]);
    }
    let mut digest = String::with_capacity(64);
    for byte in hash.finish().as_ref() {
        write!(&mut digest, "{byte:02x}")?;
    }
    let after = inspect(path, root, limit)?;
    ensure!(
        read == before.len()
            && before.len() == after.len()
            && before.modified()? == after.modified()?,
        "media changed while reading"
    );
    Ok((digest, after))
}

pub(crate) fn tool(name: &str, key: &str) -> Result<Command> {
    let file = format!("{name}{}", std::env::consts::EXE_SUFFIX);
    let executable = if let Some(path) = std::env::var_os(key) {
        let path = PathBuf::from(path);
        ensure!(
            path.is_absolute() && path.is_file(),
            "{key} must name a local executable"
        );
        Some(path)
    } else {
        let path = std::env::var_os("PATH").unwrap_or_default();
        std::env::current_exe()
            .ok()
            .and_then(|p| p.parent().map(|p| p.to_owned()))
            .into_iter()
            .chain(std::env::split_paths(&path))
            .filter(|dir| dir.is_absolute())
            .map(|dir| dir.join(&file))
            .find(|path| path.is_file())
    };
    let mut command =
        Command::new(executable.with_context(|| format!("install FFmpeg or configure {key}"))?);
    command.stdin(Stdio::null()).stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000);
    }
    Ok(command)
}

fn run(mut command: Command, limit: u64) -> Result<Vec<u8>> {
    run_bounded(&mut command, limit, Duration::from_secs(15))
}

pub(crate) fn run_bounded(command: &mut Command, limit: u64, wait: Duration) -> Result<Vec<u8>> {
    let tmp = tempfile::NamedTempFile::new()?;
    command.stdout(Stdio::from(tmp.reopen()?));
    wait_output(&mut command.spawn()?, tmp.path(), limit, wait)?;
    Ok(fs::read(tmp.path())?)
}

pub(crate) fn wait_output(
    child: &mut std::process::Child,
    path: &Path,
    limit: u64,
    wait: Duration,
) -> Result<()> {
    let deadline = Instant::now() + wait;
    let status = loop {
        if let Some(status) = child.try_wait()? {
            break status;
        }
        if Instant::now() >= deadline || fs::metadata(path).is_ok_and(|meta| meta.len() > limit) {
            let _ = child.kill();
            let _ = child.wait();
            anyhow::bail!("media decoder exceeded its time or output budget");
        }
        std::thread::sleep(Duration::from_millis(15));
    };
    ensure!(status.success(), "media decoder failed ({status})");
    ensure!(
        fs::metadata(path)?.len() <= limit,
        "media output exceeds budget"
    );
    Ok(())
}

pub(crate) fn input(command: &mut Command, format: Format) {
    let demuxer = match format {
        Format::Image(name) | Format::Video(name) | Format::Audio(name) => name,
    };
    command.args([
        "-v",
        "error",
        "-max_alloc",
        "268435456",
        "-protocol_whitelist",
        "file,pipe",
        "-f",
        demuxer,
    ]);
    if demuxer == "mov" {
        command.args(["-enable_drefs", "0"]);
    }
}

fn builtin_image(format: Format) -> bool {
    matches!(format, Format::Image("png_pipe" | "jpeg_pipe"))
}

fn image_decoder(path: &Path) -> Result<impl ImageDecoder> {
    let decoder = ImageReader::open(path)?.with_guessed_format()?.into_decoder()
        .context("无法解码 PNG / JPEG，请检查文件格式和完整性")?;
    let (width, height) = decoder.dimensions();
    ensure!(width > 0 && height > 0 && u64::from(width) * u64::from(height) <= PIXELS,
        "图片超过 6400 万像素或尺寸无效");
    ensure!(decoder.total_bytes() <= 256 * 1024 * 1024, "解码后的图片超过 256 MiB");
    Ok(decoder)
}

fn probe_stream(path: &Path, format: Format) -> Result<Value> {
    let mut probe = tool("ffprobe", "KB_FFPROBE_PATH")?;
    input(&mut probe, format);
    probe
        .args([
            "-select_streams",
            "V:0",
            "-show_entries",
            "stream=width,height,duration:format=duration",
            "-of",
            "json",
            "-i",
        ])
        .arg(path);
    Ok(serde_json::from_slice(&run(probe, 32 * 1024)?)?)
}

fn locations(path: &Path, format: Format) -> Result<Vec<VisualLocation>> {
    if matches!(format, Format::Audio(_)) {
        return Ok(vec![]);
    }
    if builtin_image(format) {
        let (width, height) = image_decoder(path)?.dimensions();
        return Ok(image_locations(width, height));
    }
    let value = probe_stream(path, format)?;
    let stream = &value["streams"][0];
    let width = stream["width"].as_u64().unwrap_or_default();
    let height = stream["height"].as_u64().unwrap_or_default();
    ensure!(
        width > 0 && height > 0 && width.saturating_mul(height) <= PIXELS,
        "media exceeds pixel budget or has no video stream"
    );
    let (width, height) = (width as u32, height as u32);
    Ok(match format {
        Format::Image(_) => image_locations(width, height),
        Format::Video(_) => {
            let duration = [&stream["duration"], &value["format"]["duration"]]
                .into_iter()
                .filter_map(|v| v.as_str().and_then(|v| v.parse::<f64>().ok()))
                .find(|v| v.is_finite() && *v > 0.0)
                .context("video duration unavailable")?;
            ensure!(duration <= 7.0 * 86400.0, "video exceeds duration budget");
            if duration >= 45.0 {
                let end = (duration * 1000.0) as u64;
                let boundaries = shot_boundaries(path, format, end).unwrap_or_default();
                if !boundaries.is_empty() {
                    return Ok(std::iter::once(0)
                        .chain(boundaries)
                        .chain(std::iter::once(end))
                        .collect::<Vec<_>>()
                        .windows(2)
                        .map(|segment| VisualLocation::VideoFrame {
                            width,
                            height,
                            timestamp_ms: segment[0] + (segment[1] - segment[0]) / 2,
                            shot: Some([segment[0], segment[1]]),
                        })
                        .collect());
                }
            }
            let fractions: &[f64] = if duration >= 8.0 {
                &[0.08, 0.25, 0.5, 0.75, 0.92]
            } else {
                &[0.5]
            };
            fractions
                .iter()
                .map(|f| VisualLocation::VideoFrame {
                    width,
                    height,
                    timestamp_ms: (duration * f * 1000.0) as u64,
                    shot: None,
                })
                .collect()
        }
        Format::Audio(_) => Vec::new(),
    })
}

fn image_locations(width: u32, height: u32) -> Vec<VisualLocation> {
    let mut all = vec![VisualLocation::Image { width, height, tile: None }];
    if width.max(height) > 2048 {
        let w = width.div_ceil(2).saturating_add(width / 20).min(width);
        let h = height.div_ceil(2).saturating_add(height / 20).min(height);
        for y in [0, height - h] {
            for x in [0, width - w] {
                let location = VisualLocation::Image { width, height, tile: Some([x, y, w, h]) };
                if !all.contains(&location) {
                    all.push(location);
                }
            }
        }
    }
    all
}

fn shot_boundaries(path: &Path, format: Format, end: u64) -> Result<Vec<u64>> {
    let mut command = tool("ffmpeg", "KB_FFMPEG_PATH")?;
    input(&mut command, format);
    command.args(["-threads","1","-filter_threads","1","-max_pixels",&PIXELS.to_string(),"-i"]).arg(path)
        .args(["-map","0:V:0","-an","-sn","-dn","-vf",
            r"fps=4,scale=160:-2,select=gt(scene\,0.28),metadata=print:key=lavfi.scene_score:file=-",
            "-frames:v","95","-f","null","-"]);
    let log = String::from_utf8(run_bounded(
        &mut command,
        64 * 1024,
        Duration::from_secs(90),
    )?)?;
    let mut cuts = Vec::new();
    for time in log
        .lines()
        .filter_map(|line| line.split_once("pts_time:")?.1.trim().parse::<f64>().ok())
    {
        let ms = (time * 1000.0) as u64;
        if ms > cuts.last().copied().unwrap_or(0) + 1250 && ms + 1250 < end {
            cuts.push(ms);
        }
    }
    Ok(cuts)
}

fn subtitles(path: &Path, format: Format) -> Result<Vec<(VisualLocation, String)>> {
    let mut probe = tool("ffprobe", "KB_FFPROBE_PATH")?;
    input(&mut probe, format);
    probe
        .args([
            "-select_streams",
            "s",
            "-show_entries",
            "stream=index,codec_name",
            "-of",
            "json",
            "-i",
        ])
        .arg(path);
    let value: Value = serde_json::from_slice(&run(probe, 32 * 1024)?)?;
    let mut cues = Vec::new();
    for stream in value["streams"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|stream| {
            matches!(
                stream["codec_name"].as_str(),
                Some("ass" | "ssa" | "subrip" | "webvtt" | "mov_text" | "text")
            )
        })
        .take(3)
    {
        let Some(index) = stream["index"]
            .as_u64()
            .and_then(|index| u32::try_from(index).ok())
        else {
            continue;
        };
        let mut command = tool("ffmpeg", "KB_FFMPEG_PATH")?;
        input(&mut command, format);
        command.arg("-i").arg(path).args([
            "-map",
            &format!("0:{index}"),
            "-c:s",
            "webvtt",
            "-f",
            "webvtt",
            "pipe:1",
        ]);
        let caption = String::from_utf8(run_bounded(
            &mut command,
            3 * 1024 * 1024,
            Duration::from_secs(45),
        )?)?;
        cues.extend(parse_cues(&caption).into_iter().map(|cue| {
            (
                VisualLocation::VideoSubtitle {
                    start_ms: cue.start,
                    end_ms: cue.end,
                    stream: index,
                },
                cue.text,
            )
        }));
    }
    Ok(cues)
}

pub(crate) fn parse_cues(caption: &str) -> Vec<Cue> {
    let normalized = caption.replace("\r\n", "\n").replace('\r', "\n");
    normalized
        .split("\n\n")
        .take(8000)
        .filter_map(|block| {
            let mut lines = block.lines();
            if lines
                .clone()
                .next()
                .is_some_and(|line| line.starts_with("NOTE") || line == "STYLE" || line == "REGION")
            {
                return None;
            }
            let (left, right) = lines.by_ref().find_map(|line| line.split_once("-->"))?;
            let start = timestamp_ms(left.trim())?;
            let end = right.split_whitespace().next().and_then(timestamp_ms)?;
            if end <= start || end > 7 * 86_400_000 {
                return None;
            }
            let text = lines
                .collect::<Vec<_>>()
                .join("\n")
                .chars()
                .take(2000)
                .collect::<String>();
            (!text.trim().is_empty()).then_some(Cue { start, end, text })
        })
        .collect()
}

fn timestamp_ms(raw: &str) -> Option<u64> {
    let (clock, ms) = raw.split_once(['.', ','])?;
    let mut parts = clock.rsplit(':');
    let sec = parts.next()?.parse::<u64>().ok()?;
    let min = parts.next()?.parse::<u64>().ok()?;
    let hour = parts.next().map_or(Some(0), |s| s.parse::<u64>().ok())?;
    if parts.next().is_some() || hour > 168 || min > 59 || sec > 59 || ms.len() != 3 {
        return None;
    }
    Some(((hour * 60 + min) * 60 + sec) * 1000 + ms.parse::<u64>().ok()?)
}

fn render(path: &Path, format: Format, location: &VisualLocation) -> Result<Vec<u8>> {
    let bytes = render_frame(path, format, location, None)?;
    ensure!(
        bytes.starts_with(b"\xff\xd8") && bytes.ends_with(b"\xff\xd9"),
        "no frame at the indexed position"
    );
    Ok(bytes)
}

pub(crate) fn rgb(
    path: &Path,
    location: &VisualLocation,
    width: usize,
    height: usize,
) -> Result<Vec<u8>> {
    let pixels = render_frame(
        path,
        format(path).context("unsupported image")?,
        location,
        Some((width, height)),
    )?;
    ensure!(
        pixels.len() == width * height * 3,
        "invalid vision input size"
    );
    Ok(pixels)
}

fn render_image(
    image: &DynamicImage,
    location: &VisualLocation,
    rgb: Option<(usize, usize)>,
) -> Result<Vec<u8>> {
    let VisualLocation::Image { width, height, tile } = location else {
        anyhow::bail!("expected a still image");
    };
    ensure!(image.dimensions() == (*width, *height), "image dimensions changed");
    let crop;
    let frame = if let Some([x, y, w, h]) = *tile {
        ensure!(w > 0 && h > 0 && w <= *width && h <= *height
            && x <= width - w && y <= height - h, "invalid image tile");
        crop = image.crop_imm(x, y, w, h);
        &crop
    } else {
        image
    };
    if let Some((w, h)) = rgb {
        return Ok(frame.resize_exact(w.try_into()?, h.try_into()?, FilterType::CatmullRom)
            .into_rgb8().into_raw());
    }
    let preview = frame.thumbnail(frame.width().min(1024), frame.height().min(1024)).into_rgb8();
    let mut bytes = Vec::new();
    image::codecs::jpeg::JpegEncoder::new_with_quality(&mut bytes, 85).encode_image(&preview)?;
    ensure!(bytes.len() as u64 <= JPEG_BYTES, "image preview exceeds size limit");
    Ok(bytes)
}

fn render_frame(
    path: &Path,
    format: Format,
    location: &VisualLocation,
    rgb: Option<(usize, usize)>,
) -> Result<Vec<u8>> {
    if builtin_image(format) {
        return render_image(&DynamicImage::from_decoder(image_decoder(path)?)?, location, rgb);
    }
    let mut command = tool("ffmpeg", "KB_FFMPEG_PATH")?;
    input(&mut command, format);
    command.args([
        "-noautorotate",
        "-threads",
        "1",
        "-filter_threads",
        "1",
        "-max_pixels",
        &PIXELS.to_string(),
    ]);
    if let Some(timestamp_ms) = location.timestamp() {
        command.args(["-ss", &format!("{:.3}", timestamp_ms as f64 / 1000.0)]);
    }
    let scale = rgb.map_or_else(
        || "scale=w='min(1024,iw)':h='min(1024,ih)':force_original_aspect_ratio=decrease".into(),
        |(width, height)| format!("scale={width}:{height}:flags=bicubic,format=rgb24"),
    );
    let filter = match location {
        VisualLocation::Image {
            tile: Some([x, y, w, h]),
            ..
        } => format!("crop={w}:{h}:{x}:{y}:exact=1,{scale}"),
        _ => scale,
    };
    command.arg("-i").arg(path).args([
        "-map",
        "0:V:0",
        "-an",
        "-sn",
        "-dn",
        "-frames:v",
        "1",
        "-vf",
        &filter,
    ]);
    if let Some((width, height)) = rgb {
        command.args([
            "-threads", "1", "-c:v", "rawvideo", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
        ]);
        return run(command, (width * height * 3) as u64);
    }
    command.args([
        "-c:v",
        "mjpeg",
        "-pix_fmt",
        "yuvj444p",
        "-q:v",
        "4",
        "-threads",
        "1",
        "-f",
        "image2pipe",
        "pipe:1",
    ]);
    run(command, JPEG_BYTES)
}

pub(crate) struct Extractors<'a> {
    pub ocr: Option<&'a Ocr>,
    pub speech: Option<&'a crate::speech::Speech>,
    pub checkpoints: Option<&'a crate::speech_cache::Checkpoints>,
}

pub(crate) struct Extraction {
    pub samples: Vec<(VisualLocation, String)>,
    pub speech_error: Option<String>,
}

pub(crate) fn extract(
    path: &Path,
    root: &Path,
    tracks: &[Sidecar],
    tools: Extractors<'_>,
    report: &mut crate::model::ScanReport,
    progress: &mut crate::ingestion::Progress,
) -> Result<Extraction> {
    let Extractors { ocr, speech, checkpoints } = tools;
    let format = format(path).context("unsupported media file")?;
    let title = path.file_name().unwrap_or(OsStr::new("")).to_string_lossy();
    let mut results = Vec::new();
    let mut error = None;
    // Decode once, even for tiled images. PNG and JPEG work on a clean OS
    // without either ffprobe or ffmpeg installed.
    let image = if builtin_image(format) {
        Some(DynamicImage::from_decoder(image_decoder(path)?)?)
    } else {
        None
    };
    let positions = match &image {
        Some(image) => image_locations(image.width(), image.height()),
        None => locations(path, format)?,
    };
    for location in positions {
        let rendered = match &image {
            Some(_) if ocr.is_none() => Ok(Vec::new()),
            Some(image) => render_image(image, &location, None),
            None => render(path, format, &location),
        };
        match rendered {
            Ok(jpg) => {
                let mut text = format!("{title}\n{}", location.label());
                if let Some(ocr) = ocr {
                    let words = ocr.image(&jpg)?;
                    if !words.trim().is_empty() {
                        text.push('\n');
                        text.extend(words.chars().take(4000));
                    }
                }
                results.push((location, text));
            }
            Err(reason) => error = Some(reason),
        }
    }
    let mut speech_error = None;
    let mut captions = Vec::new();
    if matches!(format, Format::Video(_)) {
        for track in tracks {
            for cue in parse_cues(&track.text) {
                let location = VisualLocation::ExternalSubtitle {
                    name: track.name.clone(),
                    sha256: track.sha256.clone(),
                    start_ms: cue.start,
                    end_ms: cue.end,
                };
                captions.push((location, cue.text));
            }
            if !captions.is_empty() {
                ensure!(
                    hash_file(&path.with_file_name(&track.name), root, SUBTITLE_BYTES)?.0
                        == track.sha256,
                    "subtitle changed during extraction"
                );
            }
        }
        match subtitles(path, format) {
            Ok(items) => captions.extend(items),
            Err(error) if report.warnings.len() < 20 => report.warnings.push(format!(
                "{}: subtitle extraction failed: {error}",
                path.display()
            )),
            Err(_) => (),
        }
    }
    let audio_only = matches!(format, Format::Audio(_));
    if (audio_only || matches!(format, Format::Video(_))) && captions.is_empty() {
        if let Some(speech) = speech {
            match speech.transcribe(path, format, checkpoints, report, progress) {
                Ok(items) => captions.extend(items.into_iter().map(|cue| {
                    (
                        VisualLocation::Transcript {
                            start_ms: cue.start,
                            end_ms: cue.end,
                            audio_only,
                            model: speech.identity().to_owned(),
                        },
                        cue.text,
                    )
                })),
                Err(error) if audio_only => return Err(error),
                Err(error) => speech_error = Some(format!("local transcription failed: {error:#}")),
            }
        } else {
            ensure!(
                !audio_only,
                "prepare the local speech model before scanning audio"
            );
        }
    }
    results.extend(captions.into_iter().map(|(location, cue)| {
        let text = format!("{title}\n{}\n{cue}", location.label());
        (location, text)
    }));
    if audio_only {
        return Ok(Extraction { samples: results, speech_error });
    }
    if results.is_empty() {
        return Err(error.unwrap_or_else(|| anyhow::anyhow!("no visual evidence")));
    }
    Ok(Extraction { samples: results, speech_error })
}

/// Return one bounded JPEG only while the exact workspace citation is current.
pub fn preview(data: &Path, id: &str, version: i64) -> Result<(Citation, Vec<u8>)> {
    let citation = evidence(data, id, Some(version))?;
    ensure!(
        citation.status == "current",
        "visual citation is {}",
        citation.status
    );
    let source = citation.source.as_ref().context("missing visual source")?;
    let location = source.visual.as_ref().context("citation is not visual")?;
    ensure!(
        !location.audio_only(),
        "use audio-evidence for an audio citation"
    );
    let path = Path::new(&source.path);
    let jpg = render(
        path,
        format(path).context("unsupported media file")?,
        location,
    )?;
    let current = evidence(data, id, Some(version))?;
    ensure!(
        current.status == "current" && current.source == citation.source,
        "visual citation changed during readback"
    );
    Ok((current, jpg))
}
