use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::{Path, PathBuf},
    sync::LazyLock,
    time::{Duration, Instant},
};

use anyhow::{Context, Result, ensure};
use regex::Regex;

use crate::model::*;

#[derive(Debug, Clone)]
pub struct ScanOptions {
    /// Internal partition used by the resumable collection scanner.
    pub shard: Option<(u16, u16)>,
    #[doc(hidden)]
    pub planned_paths: Option<Vec<PathBuf>>,
    #[doc(hidden)]
    pub managed_shard: Option<i64>,
    #[doc(hidden)]
    pub reuse_paths: Option<BTreeSet<PathBuf>>,
    pub max_files: usize,
    pub max_file_bytes: u64,
    pub max_pdf_bytes: u64,
    pub max_total_bytes: u64,
    pub extensions: Option<BTreeSet<String>>,
    pub im_conversations: Option<BTreeSet<String>>,
    pub expected_source_id: Option<String>,
    #[doc(hidden)]
    pub reparse_im: bool,
    #[doc(hidden)]
    pub workspace_remaining: Option<(usize, usize)>,
    #[doc(hidden)]
    pub speech_checkpoint_root: Option<PathBuf>,
    pub progress: Option<fn(ScanProgress<'_>)>,
}

pub const DEFAULT_MAX_FILES: usize = 1_000_000;
pub(crate) const MAX_WORKSPACE_OBJECTS: usize = 125_000;
pub(crate) const MAX_WORKSPACE_TEXT_BYTES: usize = 128 * 1024 * 1024;

#[derive(serde::Serialize)]
pub struct ScanProgress<'a> {
    stage: &'a str,
    path: &'a Path,
    completed: usize,
    total: Option<usize>,
}

pub(crate) struct Progress {
    send: Option<fn(ScanProgress<'_>)>,
    stage: &'static str,
    last: Option<Instant>,
}

impl Progress {
    pub(crate) fn new(send: Option<fn(ScanProgress<'_>)>) -> Self {
        Self {
            send,
            stage: "",
            last: None,
        }
    }

    pub(crate) fn update(
        &mut self,
        stage: &'static str,
        path: &Path,
        completed: usize,
        total: Option<usize>,
    ) {
        if let Some(send) = self.send
            && (stage != self.stage
                || total == Some(completed)
                || self
                    .last
                    .is_none_or(|time| time.elapsed() >= Duration::from_millis(120)))
        {
            self.stage = stage;
            self.last = Some(Instant::now());
            send(ScanProgress {
                stage,
                path,
                completed,
                total,
            });
        }
    }
}

fn failed(report: &mut ScanReport, path: &Path, error: impl std::fmt::Display) {
    report.failed_paths += 1;
    if report.failures.len() < 1000 {
        report.failures.push(ScanFailure {
            path: PathBuf::from(path.to_string_lossy().into_owned()),
            reason: format!("{error:#}").chars().take(600).collect(),
        });
    }
}
pub fn preview_im(path: &Path) -> Result<Vec<serde_json::Value>> {
    crate::im::preview(path)
}
impl Default for ScanOptions {
    fn default() -> Self {
        Self {
            shard: None,
            planned_paths: None,
            managed_shard: None,
            reuse_paths: None,
            max_files: DEFAULT_MAX_FILES,
            max_file_bytes: 2 * 1024 * 1024,
            max_pdf_bytes: 32 * 1024 * 1024,
            max_total_bytes: 2 * 1024 * 1024 * 1024,
            extensions: None,
            im_conversations: None,
            expected_source_id: None,
            reparse_im: false,
            workspace_remaining: None,
            speech_checkpoint_root: None,
            progress: None,
        }
    }
}

pub fn canonical(path: &Path) -> Result<PathBuf> {
    let path = fs::canonicalize(path).with_context(|| format!("resolve {}", path.display()))?;
    #[cfg(windows)]
    {
        let text = path.to_str().context("path contains invalid Unicode")?;
        if let Some(rest) = text.strip_prefix(r"\\?\UNC\") {
            return Ok(PathBuf::from(format!(r"\\{rest}")));
        }
        if let Some(rest) = text.strip_prefix(r"\\?\") {
            return Ok(PathBuf::from(rest));
        }
    }
    Ok(path)
}

pub fn is_link(metadata: &fs::Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        metadata.file_attributes() & 0x400 != 0
    }
    #[cfg(not(windows))]
    {
        metadata.file_type().is_symlink()
    }
}

fn excluded(path: &Path) -> bool {
    let name = path
        .file_name()
        .unwrap_or_default()
        .to_string_lossy()
        .to_lowercase();
    name.starts_with('.')
        || name.ends_with(".kb-engines.json")
        || matches!(
            name.as_str(),
            "target"
                | "node_modules"
                | "__pycache__"
                | "venv"
                | "credentials"
                | "credentials.json"
                | "secrets.json"
                | "token.json"
                | "id_rsa"
                | "id_ed25519"
        )
        || [".pem", ".key", ".p12", ".pfx", ".kdbx", ".keystore"]
            .iter()
            .any(|ext| name.ends_with(ext))
        || [
            "credentials.",
            "secret.",
            "secrets.",
            "token.",
            "tokens.",
            "api_key.",
            "apikey.",
        ]
        .iter()
        .any(|prefix| name.starts_with(prefix))
}

fn supported(path: &Path) -> bool {
    crate::media::format(path).is_some() || matches!(
        path.extension()
            .and_then(|e| e.to_str())
            .unwrap_or("")
            .to_lowercase()
            .as_str(),
        "md" | "markdown"
            | "pdf"
            | "docx"
            | "pptx"
            | "xlsx" | "csv" | "tsv" | "ris" | "bib" | "ipynb"
            | "txt"
            | "rs"
            | "py"
            | "sql"
            | "tex"
            | "json"
            | "jsonl"
            | "c"
            | "cpp"
            | "cc"
            | "h"
            | "hpp"
            | "java"
            | "js"
            | "ts"
    )
}

fn is_engine_manifest(text: &str) -> bool {
    text.contains("\"connections\"")
        && serde_json::from_str::<serde_json::Value>(text).is_ok_and(|value| {
            value["version"].is_u64()
                && value["connections"].as_array().is_some_and(|items| {
                    items.iter().any(|item| {
                        matches!(item["driver"].as_str(), Some("postgresql" | "process"))
                    })
                })
        })
}

struct Inventory<'a> {
    paths: Vec<PathBuf>,
    report: ScanReport,
    unread: BTreeSet<PathBuf>,
    extensions: &'a Option<BTreeSet<String>>,
    progress: Progress,
    max_files: usize,
    visited: usize,
    selected: usize,
    visit: Option<&'a mut dyn FnMut(&Path, &fs::Metadata) -> Result<()>>,
}

impl<'a> Inventory<'a> {
    fn new(options: &'a ScanOptions) -> Self {
        Self {
            paths: Vec::new(),
            report: ScanReport::default(),
            unread: BTreeSet::new(),
            extensions: &options.extensions,
            progress: Progress::new(options.progress),
            max_files: options.max_files,
            visited: 0,
            selected: 0,
            visit: None,
        }
    }

    fn unread(&mut self, path: &Path, error: impl std::fmt::Display) {
        failed(&mut self.report, path, error);
        self.unread.insert(path.to_owned());
    }

    fn file(&mut self, path: PathBuf, metadata: &fs::Metadata) -> Result<()> {
        self.report.discovered += 1;
        let selected = self.extensions.as_ref().map_or_else(|| crate::media::format(&path).is_none(), |set| {
            set.contains(
                &path
                    .extension()
                    .unwrap_or_default()
                    .to_string_lossy()
                    .to_lowercase(),
            )
        });
        if !supported(&path) {
            self.report.unsupported += 1;
        } else if selected {
            self.selected += 1;
            ensure!(
                self.selected <= self.max_files,
                "scan has at least {} supported files, exceeding limit {}; nothing published",
                self.selected,
                self.max_files
            );
            if let Some(visit) = &mut self.visit {
                visit(&path, metadata)?;
            } else {
                self.paths.push(path);
            }
        } else {
            self.report.filtered += 1;
        }
        Ok(())
    }
}

fn walk(root: &Path, directory: &Path, inventory: &mut Inventory<'_>) -> Result<()> {
    inventory
        .progress
        .update("discover", directory, inventory.visited, None);
    let entries = match fs::read_dir(directory) {
        Ok(entries) => entries,
        Err(error) if directory != root => {
            inventory.unread(directory, error);
            return Ok(());
        }
        Err(error) => return Err(error).with_context(|| format!("scan {}", directory.display())),
    };
    for entry in entries {
        let entry = match entry {
            Ok(entry) => entry,
            Err(error) => {
                inventory.unread(directory, error);
                continue;
            }
        };
        let path = entry.path();
        inventory.visited += 1;
        inventory
            .progress
            .update("discover", &path, inventory.visited, None);
        if excluded(&path) {
            inventory.report.excluded += 1;
            continue;
        }
        let meta = match fs::symlink_metadata(&path) {
            Ok(meta) => meta,
            Err(error) => {
                inventory.unread(&path, error);
                continue;
            }
        };
        if is_link(&meta) {
            inventory.report.excluded += 1;
            continue;
        }
        if meta.is_dir() {
            match canonical(&path) {
                Ok(resolved) => ensure!(
                    resolved.starts_with(root),
                    "directory escaped authorized root"
                ),
                Err(error) => {
                    inventory.unread(&path, error);
                    continue;
                }
            }
            walk(root, &path, inventory)?;
        } else if meta.is_file() {
            inventory.file(path, &meta)?;
        }
    }
    Ok(())
}

pub(crate) fn plan_inventory<'a>(
    root: &Path,
    options: &'a ScanOptions,
    visit: &'a mut dyn FnMut(&Path, &fs::Metadata) -> Result<()>,
) -> Result<(ScanReport, BTreeSet<PathBuf>)> {
    validate_extensions(options)?;
    let mut inventory = Inventory::new(options);
    inventory.visit = Some(visit);
    walk(root, root, &mut inventory)?;
    Ok((inventory.report, inventory.unread))
}

pub(crate) fn decode(bytes: &[u8]) -> Result<(String, String)> {
    if let Some(rest) = bytes.strip_prefix(&[0xef, 0xbb, 0xbf]) {
        return Ok((std::str::from_utf8(rest)?.to_owned(), "utf-8-bom".into()));
    }
    for (bom, encoding) in [
        (&[0xff, 0xfe][..], encoding_rs::UTF_16LE),
        (&[0xfe, 0xff][..], encoding_rs::UTF_16BE),
    ] {
        if let Some(rest) = bytes.strip_prefix(bom) {
            let (text, errors) = encoding.decode_without_bom_handling(rest);
            ensure!(!errors, "invalid UTF-16 text");
            return Ok((text.into_owned(), encoding.name().into()));
        }
    }
    ensure!(!bytes.contains(&0), "binary/NUL data in a text file");
    if let Ok(text) = std::str::from_utf8(bytes) {
        return Ok((text.to_owned(), "utf-8".into()));
    }
    let (text, errors) = encoding_rs::GB18030.decode_without_bom_handling(bytes);
    ensure!(
        !errors,
        "text is neither UTF-8, BOM UTF-16, nor valid GB18030"
    );
    Ok((text.into_owned(), "gb18030".into()))
}

fn candidates<'a>(root: &Path, options: &'a ScanOptions) -> Result<Inventory<'a>> {
    ensure!(
        options.max_files > 0
            && options.max_file_bytes > 0
            && options.max_file_bytes <= 2 * 1024 * 1024
            && options.max_pdf_bytes > 0
            && options.max_pdf_bytes <= 32 * 1024 * 1024
            && options.max_total_bytes > 0,
        "invalid scan limits (text <=2 MiB, PDF/Office <=32 MiB)"
    );
    let mut inventory = Inventory::new(options);
    validate_extensions(options)?;
    if let Some(planned) = &options.planned_paths {
        let check_shard = options.shard;
        ensure!(
            options.managed_shard.is_some()
                || check_shard.is_some_and(|(index, count)| count >= 2 && index < count),
            "planned paths require a scan shard"
        );
        let mut seen = BTreeSet::new();
        for relative in planned {
            ensure!(
                relative
                    .components()
                    .all(|component| matches!(component, std::path::Component::Normal(_)))
                    && check_shard
                        .is_none_or(|(index, count)| shard_number(relative, count) == index)
                    && seen.insert(relative),
                "invalid or duplicated planned source path"
            );
            let mut path = root.to_path_buf();
            let mut inaccessible = false;
            for entry in relative.components() {
                path.push(entry.as_os_str());
                let info = match fs::symlink_metadata(&path) {
                    Ok(info) => info,
                    Err(error) if options.managed_shard.is_some() => {
                        inventory.unread(&path, error);
                        inaccessible = true;
                        break;
                    }
                    Err(error) => {
                        return Err(error).context("planned path changed; restart with --refresh");
                    }
                };
                ensure!(
                    !excluded(&path) && !is_link(&info),
                    "planned source path is excluded or linked"
                );
            }
            if inaccessible {
                continue;
            }
            if let Err(error) = canonical(&path).and_then(|resolved| {
                ensure!(
                    path.is_file() && supported(&path) && resolved.starts_with(root),
                    "invalid planned source file"
                );
                Ok(())
            }) {
                if options.managed_shard.is_none()
                    || error.downcast_ref::<std::io::Error>().is_none()
                {
                    return Err(error);
                }
                inventory.unread(&path, error);
                continue;
            }
            inventory.paths.push(path);
        }
        inventory.report.discovered = planned.len();
    } else if root.is_file() {
        ensure!(
            options.shard.is_none() && !excluded(root),
            "invalid single-file source"
        );
        inventory.file(root.to_owned(), &fs::symlink_metadata(root)?)?;
    } else {
        if options.shard.is_some() {
            inventory.max_files = usize::MAX;
        }
        walk(root, root, &mut inventory)?;
        if let Some((index, count)) = options.shard {
            ensure!(count >= 2 && index < count, "invalid scan partition");
            inventory.paths.retain(|p| {
                shard_number(p.strip_prefix(root).expect("walk path under root"), count) == index
            });
        }
    }
    ensure!(
        inventory.paths.len() <= options.max_files,
        "scan has {} supported files, exceeding limit {}; nothing published",
        inventory.paths.len(),
        options.max_files
    );
    inventory.paths.sort_unstable();
    Ok(inventory)
}

pub(crate) fn validate_extensions(options: &ScanOptions) -> Result<()> {
    if let Some(extensions) = &options.extensions {
        ensure!(
            !extensions.is_empty()
                && extensions
                    .iter()
                    .all(|ext| ext.bytes().all(|b| b.is_ascii_alphanumeric())
                        && supported(Path::new(&format!("file.{ext}")))),
            "extensions must be supported types, such as pdf,md,txt,rs,py"
        );
    }
    Ok(())
}

fn shard_number(path: &Path, count: u16) -> u16 {
    use sha2::{Digest, Sha256};
    let stable = path.to_string_lossy().replace('\\', "/");
    let fingerprint = Sha256::digest(stable.as_bytes());
    let value = u32::from_be_bytes([
        fingerprint[0],
        fingerprint[1],
        fingerprint[2],
        fingerprint[3],
    ]);
    (value % u32::from(count)) as u16
}

/// Freeze the candidate membership once per pass. File contents remain live
/// and are rechecked by the normal generation builder before publication.
pub fn partition_inventory(root: &Path, count: u16) -> Result<Vec<Vec<PathBuf>>> {
    ensure!((2..=256).contains(&count), "invalid partition count");
    let root = canonical(root)?;
    let options = ScanOptions::default();
    let mut inventory = Inventory::new(&options);
    walk(&root, &root, &mut inventory)?;
    ensure!(
        inventory.unread.is_empty(),
        "could not read all directories for resumable partition inventory"
    );
    inventory.paths.sort_unstable();
    let mut shards = vec![Vec::new(); usize::from(count)];
    for path in inventory.paths {
        let relative = path.strip_prefix(&root)?;
        ensure!(
            relative.to_str().is_some_and(|p| p.len() <= 1024),
            "planned source path exceeds 1024 bytes"
        );
        let items = &mut shards[usize::from(shard_number(relative, count))];
        items.push(relative.to_owned());
        ensure!(
            items.len() <= ScanOptions::default().max_files,
            "shard file budget exceeded; increase the partition count"
        );
    }
    Ok(shards)
}

fn is_document_container(path: &Path) -> bool {
    path.extension()
        .and_then(|e| e.to_str())
        .is_some_and(|ext| matches!(ext.to_ascii_lowercase().as_str(), "pdf" | "docx" | "pptx" | "xlsx"))
}

pub(crate) fn file_limit(path: &Path, options: &ScanOptions) -> u64 {
    if let Some(format) = crate::media::format(path) {
        format.limit()
    } else if is_document_container(path) {
        options.max_pdf_bytes
    } else {
        options.max_file_bytes
    }
}

#[derive(Debug, serde::Serialize)]
pub struct SourcePreview {
    pub selected_files: usize,
    pub selected_bytes: u64,
    pub extensions: BTreeMap<String, usize>,
    pub excluded: usize,
    pub unsupported: usize,
    pub filtered: usize,
    pub oversized: usize,
    pub max_total_bytes: u64,
    pub over_byte_budget: bool,
    pub failed_paths: usize,
    pub failures: Vec<ScanFailure>,
}

/// Apply the scan's selection rules using only directory entries and file metadata.
pub fn preview(root: &Path, options: &ScanOptions) -> Result<SourcePreview> {
    let root = canonical(root)?;
    ensure!(root.is_dir(), "authorized root must be a directory");
    let Inventory {
        paths, mut report, ..
    } = candidates(&root, options)?;
    let mut preview = SourcePreview {
        selected_files: 0,
        selected_bytes: 0,
        extensions: BTreeMap::new(),
        excluded: report.excluded,
        unsupported: report.unsupported,
        filtered: report.filtered,
        oversized: 0,
        max_total_bytes: options.max_total_bytes,
        over_byte_budget: false,
        failed_paths: 0,
        failures: vec![],
    };
    let mut buffered_bytes = 0;
    for path in paths {
        let bytes = match fs::symlink_metadata(&path) {
            Ok(meta) => meta.len(),
            Err(error) => {
                failed(&mut report, &path, error);
                continue;
            }
        };
        if bytes > file_limit(&path, options) {
            preview.oversized += 1;
            continue;
        }
        preview.selected_files += 1;
        preview.selected_bytes += bytes;
        if crate::media::format(&path).is_none() {
            buffered_bytes += bytes;
            preview.over_byte_budget = buffered_bytes > options.max_total_bytes;
        }
        let extension = path
            .extension()
            .unwrap_or_default()
            .to_string_lossy()
            .to_lowercase();
        *preview.extensions.entry(extension).or_default() += 1;
    }
    preview.failed_paths = report.failed_paths;
    preview.failures = report.failures;
    Ok(preview)
}

fn read_scan_file(path: &Path, root: &Path, limit: u64) -> Result<(Vec<u8>, fs::Metadata)> {
    use std::io::Read;
    let metadata = fs::symlink_metadata(path)?;
    ensure!(
        !is_link(&metadata) && canonical(path)?.starts_with(root),
        "source escaped authorization during scan"
    );
    let reader = fs::File::open(path)?;
    let metadata = reader.metadata()?;
    let mut bytes = Vec::new();
    reader.take(limit + 1).read_to_end(&mut bytes)?;
    ensure!(bytes.len() as u64 <= limit, "source grew beyond file limit");
    ensure!(
        !is_link(&fs::symlink_metadata(path)?) && canonical(path)?.starts_with(root),
        "source escaped authorization during scan"
    );
    Ok((bytes, metadata))
}

pub fn scan(
    root: &Path,
    source_id: &str,
    previous: &[FileRecord],
    options: &ScanOptions,
) -> Result<(Vec<FileRecord>, ScanReport)> {
    let Inventory {
        paths,
        mut report,
        mut unread,
        mut progress,
        ..
    } = candidates(root, options)?;
    let single_file = paths.first().is_some_and(|path| path == root);
    let base = if single_file {
        root.parent().context("missing file parent")?
    } else {
        root
    };
    let ocr = crate::office::Ocr::configured()?;
    let speech = if paths.iter().any(|path| matches!(crate::media::format(path),Some(crate::media::Format::Video(_) | crate::media::Format::Audio(_)))) {
        crate::speech::Speech::configured()?
    } else { None };
    if paths.iter().any(|path| {
        path.extension()
            .is_some_and(|e| e.eq_ignore_ascii_case("pdf"))
    }) {
        // Runtime failures must not publish deletions of previously indexed PDFs.
        drop(pdf_engine()?);
    }
    let checkpoints = options
        .speech_checkpoint_root
        .as_deref()
        .map(|dir| crate::speech_cache::Checkpoints::open(dir, source_id, speech.is_some()))
        .transpose()?
        .flatten();
    let old = previous
        .iter()
        .map(|f| (f.relative_path.clone(), f))
        .collect::<BTreeMap<_, _>>();
    let old_paths = previous
        .iter()
        .map(|file| file.path.as_str())
        .collect::<BTreeSet<_>>();
    let mut present = BTreeSet::new();
    let mut raw = vec![];
    let mut total = 0;
    let mut new_hash_counts = BTreeMap::<String, usize>::new();
    let total_paths = paths.len();
    for (index, path) in paths.into_iter().enumerate() {
        progress.update("read", &path, index, Some(total_paths));
        if let Some(original) = path.to_str().and_then(|path| old_paths.get(path)) {
            present.insert(*original);
        }
        let relative = path
            .strip_prefix(base)?
            .to_str()
            .context("non-Unicode filename")?
            .to_owned();
        if options
            .reuse_paths
            .as_ref()
            .is_some_and(|paths| paths.contains(Path::new(&relative)))
            && let Some(file) = old.get(&relative)
        {
            raw.push((
                path,
                relative,
                file.hash.clone(),
                file.objects
                    .first()
                    .and_then(|object| object.source.file_modified_utc.clone()),
            ));
            continue;
        }
        let file_limit = file_limit(&path, options);
        let meta = match fs::symlink_metadata(&path) {
            Ok(meta) => meta,
            Err(error) => {
                failed(&mut report, &path, error);
                unread.insert(path);
                continue;
            }
        };
        if meta.len() > file_limit {
            report.oversized += 1;
            failed(
                &mut report,
                &path,
                format!("file exceeds the {} MiB limit", file_limit / (1024 * 1024)),
            );
            continue;
        }
        let visual = crate::media::format(&path).is_some();
        let read = if visual {
            crate::media::hash_file(&path, root, file_limit)
        } else {
            read_scan_file(&path, root, file_limit).map(|(bytes, metadata)| (hash(&bytes), metadata))
        };
        let (digest, metadata) = match read {
            Ok(result) => result,
            Err(error) if visual || error.downcast_ref::<std::io::Error>().is_some() => {
                failed(&mut report, &path, error);
                unread.insert(path);
                continue;
            }
            Err(error) => return Err(error),
        };
        if !visual { total += metadata.len(); }
        report.read_files += 1;
        report.read_bytes += metadata.len();
        ensure!(
            total <= options.max_total_bytes,
            "scan byte budget exceeded ({} MiB); choose a subfolder or filter file types; nothing published",
            options.max_total_bytes / (1024 * 1024)
        );
        if !old.contains_key(&relative) {
            *new_hash_counts.entry(digest.clone()).or_default() += 1;
        }
        let modified = metadata.modified().ok().map(|time| {
            chrono::DateTime::<chrono::Utc>::from(time)
                .to_rfc3339_opts(chrono::SecondsFormat::Nanos, true)
        });
        raw.push((path, relative, digest, modified));
    }
    let mut rename_candidates: BTreeMap<&str, Vec<&FileRecord>> = BTreeMap::new();
    for file in previous {
        let path = Path::new(&file.path);
        if !present.contains(file.path.as_str())
            && !path.ancestors().any(|ancestor| unread.contains(ancestor))
        {
            rename_candidates.entry(&file.hash).or_default().push(file);
        }
    }
    let mut files = vec![];
    let mut retained_ids = BTreeSet::new();
    let total_raw = raw.len();
    let (mut objects, mut text_bytes) = (0, 0);
    for (index, (path, relative, digest, modified)) in raw.into_iter().enumerate() {
        progress.update("parse", &path, index, Some(total_raw));
        let extension = path
            .extension()
            .and_then(|s| s.to_str())
            .unwrap_or_default()
            .to_ascii_lowercase();
        let is_pdf = extension == "pdf";
        let is_office = matches!(extension.as_str(), "docx" | "pptx" | "xlsx");
        let notebook = extension == "ipynb";
        let is_visual = crate::media::format(&path).is_some();
        let existing = old.get(&relative).copied();
        let renamed = if existing.is_none() && new_hash_counts.get(&digest) == Some(&1) {
            rename_candidates
                .get(digest.as_str())
                .filter(|v| v.len() == 1)
                .map(|v| v[0])
        } else {
            None
        };
        let prior = existing.or(renamed);
        let im_export = matches!(extension.as_str(), "json" | "jsonl");
        let tracks = match crate::media::sidecars(&path,root) {
            Ok(tracks)=>tracks,
            Err(error)=>{
                failed(&mut report,&path,error);
                unread.insert(path);
                continue;
            }
        };
        let mut profile = match extension.as_str() {
            _ if is_visual => {
                let ocr_profile=ocr.as_ref().map(crate::office::Ocr::profile).unwrap_or_default();
                let speech_profile=speech.as_ref().map(crate::speech::Speech::identity).unwrap_or_default();
                Some(match crate::media::format(&path) {
                    Some(crate::media::Format::Video(_)) => format!("{}:{ocr_profile}:{speech_profile}:{}", crate::media::VIDEO_INDEX_REVISION,crate::media::sidecar_tag(&tracks)),
                    Some(crate::media::Format::Audio(_)) => format!("audio-v1:{speech_profile}"),
                    _ => format!("visual-v1:{ocr_profile}"),
                })
            }
            "json" | "jsonl" => Some("im-export-adapters-v1".to_owned()),
            "pptx" => Some("office-pptx-slides-v1".to_owned()),
            "pdf" => ocr.as_ref().map(crate::office::Ocr::profile),
            name => {
                let structural = crate::chunking::profile(name);
                let previous = prior
                    .filter(|file| file.hash == digest && structural.is_some())
                    .filter(|file| {
                        matches!(
                            (name, file.parser_profile.as_deref()),
                            ("py", Some("python-import-v1"))
                                | ("docx", Some("office-docx-body-v1"))
                                | (_, None)
                        )
                    });
                // Retain citations for existing, unchanged files across upgrade.
                previous.map_or(structural, |file| file.parser_profile.clone())
            }
        };
        let reusable = prior.filter(|f| {
            f.hash == digest
                && (!is_pdf || f.encoding == "pdfium-7881-text-v1")
                && f.parser_profile == profile
                && !(im_export && (options.reparse_im || renamed.is_some()))
        });
        let (bytes, text, encoding) = if let Some(known) = reusable {
            (vec![], String::new(), known.encoding.clone())
        } else if is_visual {
            (vec![], String::new(), "visual-utf8-v1".into())
        } else {
            let (bytes, _) = match read_scan_file(&path, root, file_limit(&path, options)) {
                Ok(result) => result,
                Err(error) if error.downcast_ref::<std::io::Error>().is_some() => {
                    failed(&mut report, &path, error);
                    unread.insert(path);
                    if let Some(renamed) = renamed {
                        unread.insert(PathBuf::from(&renamed.path));
                    }
                    continue;
                }
                Err(error) => return Err(error),
            };
            ensure!(
                hash(&bytes) == digest,
                "source changed during scan; retry without publishing"
            );
            let binary_magic = [
                b"PK\x03\x04".as_slice(),
                b"%PDF-",
                b"\x89PNG",
                b"GIF8",
                b"\xff\xd8\xff",
                b"\xd0\xcf\x11\xe0",
            ]
            .iter()
            .any(|prefix| bytes.starts_with(prefix));
            if binary_magic && !is_pdf && !is_office {
                report.unsupported += 1;
                if report.warnings.len() < 20 {
                    report.warnings.push(format!(
                        "binary content with text extension skipped: {}",
                        path.display()
                    ));
                }
                continue;
            }
            let (text, encoding) = match if is_pdf {
                Ok((String::new(), "pdfium-7881-text-v1".into()))
            } else if is_office {
                Ok((
                    String::new(),
                    profile.clone().expect("Office parser profile"),
                ))
            } else {
                decode(&bytes)
            } {
                Ok(value) => value,
                Err(error) => {
                    report.invalid_text += 1;
                    failed(&mut report, &path, &error);
                    if report.warnings.len() < 20 {
                        report.warnings.push(format!(
                            "unsupported text encoding skipped: {}: {error}",
                            path.display()
                        ));
                    }
                    continue;
                }
            };
            if extension == "json" && is_engine_manifest(&text) {
                report.excluded += 1;
                continue;
            }
            if extension == "jsonl" && !crate::im_sources::chatlab_jsonl_header(&text) {
                ensure!(
                    prior.is_none_or(|file| file.im_conversations.is_empty()),
                    "previously indexed IM export lost its ChatLab header"
                );
                report.unsupported += 1;
                continue;
            }
            (bytes, text, encoding)
        };
        let file_id = prior
            .map(|f| f.id.clone())
            .unwrap_or_else(|| new_id("file"));
        let version = prior
            .map(|f| f.version + i64::from(f.hash != digest ||
                (is_visual && (renamed.is_some() || f.parser_profile != profile))))
            .unwrap_or(1);
        let source_path = path.to_str().context("non-Unicode source path")?.to_owned();
        let mut record = if let Some(prior) = reusable {
            let mut record = prior.clone();
            record.path = source_path.clone();
            record.relative_path = relative.clone();
            for object in &mut record.objects {
                object.source.path = source_path.clone();
                if renamed.is_some()
                    && matches!(object.kind.as_str(), "file" | "document" | "chunk")
                {
                    let title = path.file_name().unwrap_or_default().to_string_lossy();
                    let old_title = Path::new(&prior.relative_path)
                        .file_name()
                        .unwrap_or_default()
                        .to_string_lossy();
                    let trail = object
                        .title
                        .strip_prefix(old_title.as_ref())
                        .unwrap_or_default();
                    object.title = format!("{title}{trail}");
                    if object.source.visual.is_some() && let Some((_, body)) = object.text.split_once('\n') {
                        object.text = format!("{title}\n{body}");
                        object.source.end_offset = object.text.len();
                    }
                }
            }
            if renamed.is_some() {
                report.moved += 1;
            } else {
                report.unchanged += 1;
            }
            record
        } else {
            let parsed_record = if is_visual {
                let parsed = crate::media::extract(
                    &path,
                    root,
                    ocr.as_ref(),
                    &tracks,
                    speech.as_ref(),
                    checkpoints.as_ref(),
                    &mut report,
                    &mut progress,
                )
                .and_then(|samples| {
                    let (current, _) = crate::media::hash_file(&path, root, file_limit(&path, options))?;
                    ensure!(current == digest, "media changed during extraction");
                    Ok(samples)
                });
                let (samples, speech_error) = match parsed {
                    Ok(samples) => samples,
                    Err(error) => {
                        failed(&mut report, &path, error);
                        unread.insert(path);
                        if let Some(renamed) = renamed { unread.insert(PathBuf::from(&renamed.path)); }
                        continue;
                    }
                };
                if let Some(error) = speech_error {
                    failed(&mut report, &path, error);
                    // Keep the decodable frames, and retry the unfinished audio on the next scan.
                    profile = None;
                }
                let mut record = parse_file(&file_id, source_id, &source_path, &relative, &digest, version, &encoding, "", &[])?;
                record.objects.extend(samples.into_iter().enumerate().map(|(index,(location,text))| {
                    let mut source = record.objects[0].source.clone();
                    source.visual = Some(location);
                    source.offset_basis = encoding.clone();
                    source.end_line = text.lines().count();
                    source.end_offset = text.len();
                    Object {
                        id: id("visual", &[&file_id, &digest, &index.to_string()]),
                        kind: "chunk".into(),
                        title: text.lines().next().unwrap_or_default().into(),
                        text,
                        source,
                        symbol: None,
                        message: None,
                    }
                }).collect::<Vec<_>>());
                record
            } else if is_pdf {
                eprintln!("Extract PDF text: {}", path.display());
                let parsed = std::panic::catch_unwind(|| {
                    parse_pdf(
                        &file_id,
                        source_id,
                        &source_path,
                        &relative,
                        &digest,
                        version,
                        &bytes,
                        ocr.as_ref(),
                    )
                });
                match parsed.unwrap_or_else(|_| Err(anyhow::anyhow!("PDF parser panicked"))) {
                    Ok((record, pages, empty)) => {
                        report.pdf_pages += pages;
                        report.pdf_empty_pages += empty;
                        if empty > 0 && report.warnings.len() < 20 {
                            report.warnings.push(format!(
                                "PDF has {empty} pages without extracted text: {}",
                                path.display()
                            ));
                        }
                        record
                    }
                    Err(error) if ocr.is_some() && error.to_string().contains("OCR") => {
                        return Err(error);
                    }
                    Err(error) => {
                        report.pdf_failed += 1;
                        failed(&mut report, &path, &error);
                        if report.warnings.len() < 20 {
                            report
                                .warnings
                                .push(format!("PDF skipped: {}: {error:#}", path.display()));
                        }
                        continue;
                    }
                }
            } else if is_office || notebook {
                let parse = || -> Result<FileRecord> {
                    if extension == "xlsx" || notebook {
                        let (text, basis) = if notebook {
                            (crate::office::notebook(&bytes)?, "notebook-source-utf8-v1")
                        } else {
                            (crate::office::xlsx(&bytes)?, "office-xlsx-cells-utf8-v1")
                        };
                        let mut record = parse_file(
                            &file_id, source_id, &source_path, &relative, &digest, version,
                            &encoding, &text, &[],
                        )?;
                        for object in &mut record.objects {
                            object.source.offset_basis = basis.into();
                        }
                        return Ok(record);
                    }
                    if extension == "docx" {
                        let (text, headings) = crate::office::docx(&bytes)?;
                        let mut record = parse_file(
                            &file_id,
                            source_id,
                            &source_path,
                            &relative,
                            &digest,
                            version,
                            &encoding,
                            &text,
                            &headings,
                        )?;
                        for object in &mut record.objects {
                            object.source.offset_basis = "office-docx-body-utf8-v1".into();
                        }
                        return Ok(record);
                    }
                    let mut record = parse_file(
                        &file_id,
                        source_id,
                        &source_path,
                        &relative,
                        &digest,
                        version,
                        &encoding,
                        "",
                        &[],
                    )?;
                    for (index, text) in crate::office::pptx(&bytes)?.into_iter().enumerate() {
                        let slide = index + 1;
                        let part = parse_file(
                            &file_id,
                            source_id,
                            &source_path,
                            &relative,
                            &digest,
                            version,
                            &encoding,
                            &text,
                            &[],
                        )?;
                        for mut object in part.objects.into_iter().skip(2) {
                            object.id =
                                id("pptx-chunk", &[&file_id, &slide.to_string(), &object.id]);
                            object.source.page = Some(slide);
                            object.source.offset_basis = "office-pptx-slide-utf8-v1".into();
                            record.objects.push(object);
                        }
                        ensure!(
                            record.objects.len() <= 2000,
                            "presentation exceeds object budget"
                        );
                    }
                    Ok(record)
                };
                match parse() {
                    Ok(record) => record,
                    Err(error) => {
                        report.office_failed += 1;
                        failed(&mut report, &path, &error);
                        if report.warnings.len() < 20 {
                            report
                                .warnings
                                .push(format!("Office skipped: {}: {error:#}", path.display()));
                        }
                        continue;
                    }
                }
            } else {
                parse_file(
                    &file_id,
                    source_id,
                    &source_path,
                    &relative,
                    &digest,
                    version,
                    &encoding,
                    &text,
                    &[],
                )
                .with_context(|| format!("parse {}", path.display()))?
            };
            if single_file {
                ensure!(
                    !parsed_record.im_conversations.is_empty(),
                    "file is not a supported chat export"
                );
            }
            ensure!(
                !im_export
                    || !parsed_record.im_conversations.is_empty()
                    || prior.is_none_or(|file| file.im_conversations.is_empty())
                    || serde_json::from_str::<serde_json::Value>(&text).is_ok(),
                "previously indexed IM export is now malformed"
            );
            if prior.is_some() {
                report.updated += 1;
            } else {
                report.added += 1;
            }
            parsed_record
        };
        if is_pdf {
            report.pdf_files += 1;
        }
        if is_office {
            report.office_files += 1;
        }
        record.encoding = encoding;
        record.parser_profile = profile;
        if is_visual {
            record.version = version;
        }
        for object in &mut record.objects {
            object.source.file_modified_utc.clone_from(&modified);
            if is_visual {
                object.source.version = version;
            }
        }
        if let Some(old) = prior {
            for (id, (revision, digest)) in &old.im_revisions {
                ensure!(
                    record
                        .im_revisions
                        .get(id)
                        .is_some_and(|(r, d)| r > revision || (r == revision && d == digest)),
                    "IM event history regressed or diverged; retain the complete event export"
                );
            }
        }
        if !im_export && let Some((remaining_objects, remaining_text)) = options.workspace_remaining
        {
            objects += record.objects.len();
            text_bytes += record
                .objects
                .iter()
                .map(|object| object.text.len())
                .sum::<usize>();
            ensure!(
                objects <= remaining_objects,
                "workspace object budget exceeded ({}); split the material across workspaces",
                MAX_WORKSPACE_OBJECTS
            );
            ensure!(
                text_bytes <= remaining_text,
                "workspace text budget exceeded (128 MiB)"
            );
        }
        retained_ids.insert(file_id);
        files.push(record);
    }
    for file in previous {
        if !retained_ids.contains(&file.id)
            && Path::new(&file.path)
                .ancestors()
                .any(|path| unread.contains(path))
        {
            retained_ids.insert(file.id.clone());
            files.push(file.clone());
            report.unchanged += 1;
        }
    }
    report.deleted = previous
        .iter()
        .filter(|f| !retained_ids.contains(&f.id))
        .count();
    report.indexed = files.len();
    if report.failed_paths == 0 && let Some(cache) = checkpoints {
        cache.retain(&files)?;
    }
    if let Some(scope) = &options.im_conversations {
        if options.reparse_im {
            let available: BTreeSet<_> = files
                .iter()
                .flat_map(|f| f.im_conversations.iter().cloned())
                .collect();
            ensure!(
                scope.is_subset(&available),
                "unknown selected conversation; inspect this export with kb im-preview"
            );
        }
        crate::im::restrict(&mut files, scope);
    }
    let duplicate_exports = crate::im::collapse_duplicates(&mut files, previous)?;
    if duplicate_exports || options.im_conversations.is_some() {
        let old: BTreeMap<_, _> = previous.iter().map(|f| (&f.id, f)).collect();
        let ids: BTreeSet<_> = files.iter().map(|f| &f.id).collect();
        report.filtered += report.indexed - files.len();
        report.indexed = files.len();
        report.added = files.iter().filter(|f| !old.contains_key(&f.id)).count();
        report.updated = files
            .iter()
            .filter(|f| old.get(&f.id).is_some_and(|p| p.hash != f.hash))
            .count();
        report.moved = files
            .iter()
            .filter(|f| {
                old.get(&f.id)
                    .is_some_and(|p| p.path != f.path && p.hash == f.hash)
            })
            .count();
        report.deleted = old.keys().filter(|id| !ids.contains(**id)).count();
        report.unchanged = files.len() - report.added - report.updated - report.moved;
    }
    let old_by_id: BTreeMap<_, _> = previous.iter().map(|f| (&f.id, f)).collect();
    report.metadata_updated = files
        .iter()
        .filter(|f| {
            old_by_id.get(&f.id).is_some_and(|p| {
                p.hash == f.hash
                    && (p.parser_profile != f.parser_profile
                        || p.objects
                            .first()
                            .and_then(|o| o.source.file_modified_utc.as_ref())
                            != f.objects
                                .first()
                                .and_then(|o| o.source.file_modified_utc.as_ref()))
            })
        })
        .count();
    Ok((files, report))
}

#[allow(clippy::too_many_arguments)]
fn parse_file(
    file_id: &str,
    source_id: &str,
    path: &str,
    relative: &str,
    digest: &str,
    version: i64,
    encoding: &str,
    text: &str,
    office: &[(usize, u8)],
) -> Result<FileRecord> {
    let title = Path::new(relative)
        .file_name()
        .unwrap_or_default()
        .to_string_lossy()
        .into_owned();
    let source = SourceRef {
        source_id: source_id.into(),
        file_id: file_id.into(),
        path: path.into(),
        start_line: 1,
        end_line: text.lines().count().max(1),
        start_offset: 0,
        end_offset: text.len(),
        offset_basis: offset_basis(),
        file_hash: digest.into(),
        file_modified_utc: None,
        version,
        message_id: None,
        page: None,
        visual: None,
    };
    let mut objects = vec![Object {
        id: file_id.into(),
        kind: "file".into(),
        title: title.clone(),
        text: String::new(),
        source: source.clone(),
        symbol: None,
        message: None,
    }];
    let document_id = id("doc", &[file_id]);
    objects.push(Object {
        id: document_id.clone(),
        kind: "document".into(),
        title: title.clone(),
        text: String::new(),
        source: source.clone(),
        symbol: None,
        message: None,
    });
    let json = crate::im_sources::normalize(text, Path::new(path))?;
    let mut im_revisions = Default::default();
    let mut im_heads = Default::default();
    let mut im_conversations = Default::default();
    if let Some(json) = json {
        let parsed = crate::im::parse(&json, &title, &source)?;
        objects.extend(parsed.objects);
        im_revisions = parsed.revisions;
        im_heads = parsed.heads;
        im_conversations = parsed.conversations;
    } else {
        let mut offsets = vec![0];
        for (index, byte) in text.bytes().enumerate() {
            if byte == b'\n' {
                offsets.push(index + 1);
            }
        }
        if offsets.last() != Some(&text.len()) {
            offsets.push(text.len());
        }
        let mut occurrences = BTreeMap::<String, usize>::new();
        let extension = Path::new(relative)
            .extension()
            .and_then(|s| s.to_str())
            .unwrap_or_default()
            .to_ascii_lowercase();
        for span in crate::chunking::split(text, &extension, &offsets, office) {
            let segment_start = span.bytes.start;
            let segment_end = span.bytes.end;
            let content = &text[span.bytes];
            let text_hash = hash(content.as_bytes());
            let occurrence = occurrences.entry(text_hash.clone()).or_default();
            let mut location = source.clone();
            location.start_line = offsets.partition_point(|offset| *offset <= segment_start);
            location.end_line = offsets
                .partition_point(|offset| *offset < segment_end)
                .max(location.start_line);
            location.start_offset = segment_start;
            location.end_offset = segment_end;
            objects.push(Object {
                id: id("chunk", &[file_id, &text_hash, &occurrence.to_string()]),
                kind: "chunk".into(),
                title: if span.trail.is_empty() {
                    title.clone()
                } else {
                    format!("{title} › {}", span.trail)
                },
                text: content.into(),
                source: location,
                symbol: None,
                message: None,
            });
            *occurrence += 1;
        }
        static SYMBOL: LazyLock<Regex> = LazyLock::new(|| {
            Regex::new(r"^\s*(?:(?:pub(?:\([^)]*\))?|async|unsafe)\s+)*(fn|def|class)\s+([A-Za-z_][A-Za-z_0-9]*)").unwrap()
        });
        let extension = Path::new(relative)
            .extension()
            .and_then(|s| s.to_str())
            .unwrap_or("");
        if extension.eq_ignore_ascii_case("rs") || extension.eq_ignore_ascii_case("py") {
            if extension.eq_ignore_ascii_case("py") {
                crate::python_imports::declarations(text, &source, &mut objects);
            }
            let mut seen = BTreeMap::<String, usize>::new();
            for (line, content) in text.lines().enumerate() {
                if let Some(captures) = SYMBOL.captures(content) {
                    let name = captures[2].to_owned();
                    let occurrence = seen.entry(name.clone()).or_default();
                    let mut location = source.clone();
                    location.start_line = line + 1;
                    location.end_line = line + 1;
                    location.start_offset = offsets[line];
                    location.end_offset = offsets.get(line + 1).copied().unwrap_or(text.len());
                    objects.push(Object {
                        id: id("symbol", &[file_id, &name, &occurrence.to_string()]),
                        kind: "symbol".into(),
                        title: name.clone(),
                        text: content.into(),
                        source: location,
                        symbol: Some(name),
                        message: None,
                    });
                    *occurrence += 1;
                }
            }
        }
    }
    ensure!(objects.len() <= 2_000, "too many objects in a single file");
    Ok(FileRecord {
        id: file_id.into(),
        source_id: source_id.into(),
        relative_path: relative.into(),
        path: path.into(),
        hash: digest.into(),
        version,
        encoding: encoding.into(),
        parser_profile: None,
        objects,
        im_revisions,
        im_heads,
        im_conversations,
    })
}

pub fn relations(files: &[FileRecord]) -> Vec<Edge> {
    let objects = files.iter().flat_map(|f| &f.objects).collect::<Vec<_>>();
    let mut symbols = BTreeMap::<&str, Vec<&Object>>::new();
    for object in &objects {
        if let Some(name) = &object.symbol {
            symbols.entry(name).or_default().push(object);
        }
    }
    let mut edges = vec![];
    for object in &objects {
        if object.kind == "file" {
            continue;
        }
        edges.push(Edge {
            from: object.source.file_id.clone(),
            to: object.id.clone(),
            relation: "CONTAINS".into(),
            evidence: object.id.clone(),
            method: if object.kind == "symbol" {
                "definition-regex-v1-heuristic"
            } else {
                "parser-structure-v1"
            }
            .into(),
            confidence: if object.kind == "symbol" { 0.7 } else { 1.0 },
        });
        edges.push(Edge {
            from: object.id.clone(),
            to: object.source.file_id.clone(),
            relation: "DEFINED_IN".into(),
            evidence: object.id.clone(),
            method: if object.kind == "symbol" {
                "definition-regex-v1-heuristic"
            } else {
                "parser-structure-v1"
            }
            .into(),
            confidence: if object.kind == "symbol" { 0.7 } else { 1.0 },
        });
        if !object.searchable() {
            continue;
        }
        let tokens = object
            .text
            .split(|c: char| !c.is_alphanumeric() && c != '_')
            .collect::<BTreeSet<_>>();
        let mut count = 0;
        for token in tokens {
            let Some(candidates) = symbols.get(token) else {
                continue;
            };
            // Identical short names in unrelated files cannot establish a link.
            let mut local = candidates
                .iter()
                .filter(|target| target.source.file_id == object.source.file_id);
            let target = match (local.next(), local.next(), candidates.as_slice()) {
                (Some(target), None, _) => Some(*target),
                (None, _, [target]) => Some(*target),
                _ => None,
            };
            if let Some(symbol) = target.filter(|symbol| symbol.id != object.id) {
                edges.push(Edge {
                    from: object.id.clone(),
                    to: symbol.id.clone(),
                    relation: "MENTIONS".into(),
                    evidence: object.id.clone(),
                    method: "identifier-rule-v1-heuristic".into(),
                    confidence: 0.7,
                });
                count += 1;
                if count == 64 {
                    break;
                }
            }
        }
    }
    crate::im::links(files, &mut edges);
    crate::python_imports::links(files, &mut edges);
    edges
}

pub fn verify_file(file: &FileRecord, root: &Path) -> Result<()> {
    let path=Path::new(&file.path);
    verify_source_bytes(path, &file.hash, root)?;
    let mut seen=BTreeSet::new();
    for location in file.objects.iter().filter_map(|object|object.source.visual.as_ref()) {
        if let Some(key)=location.companion() && seen.insert(key) {
            crate::media::verify_companion(path,root,Some(location))?;
        }
    }
    Ok(())
}

pub(crate) fn verify_source_bytes(path: &Path, expected_hash: &str, root: &Path) -> Result<()> {
    if let Some(format) = crate::media::format(path) {
        ensure!(crate::media::hash_file(path, root, format.limit())?.0 == expected_hash, "source changed since indexing");
        return Ok(());
    }
    ensure!(
        !is_link(&fs::symlink_metadata(path)?),
        "source is now a link"
    );
    ensure!(
        canonical(path)?.starts_with(root),
        "source outside authorized root"
    );
    let mut reader = fs::File::open(path)?;
    use std::io::Read;
    let limit = if is_document_container(path) {
        32 * 1024 * 1024
    } else {
        2 * 1024 * 1024
    };
    ensure!(
        reader.metadata()?.len() <= limit,
        "source exceeds indexed size budget"
    );
    let mut bytes = vec![];
    reader.by_ref().take(limit + 1).read_to_end(&mut bytes)?;
    ensure!(
        bytes.len() as u64 <= limit && hash(&bytes) == expected_hash,
        "source changed since indexing"
    );
    Ok(())
}

#[allow(clippy::too_many_arguments)]
fn parse_pdf(
    file_id: &str,
    source_id: &str,
    path: &str,
    relative: &str,
    digest: &str,
    version: i64,
    bytes: &[u8],
    ocr: Option<&crate::office::Ocr>,
) -> Result<(FileRecord, usize, usize)> {
    ensure!(bytes.starts_with(b"%PDF-"), "invalid PDF header");
    use pdfium_render::prelude::*;
    // Serialize initialization/document lifetimes as well as native calls.
    // The pinned library has no V8/JavaScript or XFA support.
    let guard = pdf_engine()?;
    let pdfium = guard.as_ref().context("PDF engine initialization failed")?;
    let doc = pdfium
        .load_pdf_from_byte_slice(bytes, None)
        .context("open PDF (password-protected or damaged PDFs are unsupported)")?;
    ensure!(
        matches!(
            doc.permissions().security_handler_revision()?,
            PdfSecurityHandlerRevision::Unprotected
        ),
        "encrypted PDF is unsupported; no password was requested"
    );
    let page_count = doc.pages().len() as usize;
    ensure!(
        page_count > 0 && page_count <= 500,
        "PDF page budget exceeded (1..500)"
    );
    let mut record = parse_file(
        file_id,
        source_id,
        path,
        relative,
        digest,
        version,
        "pdfium-7881-text-v1",
        "",
        &[],
    )?;
    let mut total = 0;
    let mut empty = 0;
    let mut ocr_pages = 0;
    for index in 0..page_count {
        let page = index + 1;
        let pdf_page = doc
            .pages()
            .get(index as i32)
            .with_context(|| format!("load PDF page {page}"))?;
        let page_text = pdf_page
            .text()
            .with_context(|| format!("extract PDF page {page}"))?;
        ensure!(
            (0..=128 * 1024).contains(&page_text.len()),
            "PDF page character budget exceeded"
        );
        let mut text = page_text.all();
        let mut recognized = false;
        if let Some(ocr) = ocr.filter(|_| text.trim().is_empty() && ocr_pages < 32) {
            ocr_pages += 1;
            text = ocr
                .page(&pdf_page)
                .with_context(|| format!("OCR failed on page {page}"))?;
            recognized = true;
        }
        ensure!(text.len() <= 256 * 1024, "PDF page text exceeds 256 KiB");
        total += text.len();
        ensure!(total <= 8 * 1024 * 1024, "PDF extracted text exceeds 8 MiB");
        if text.trim().is_empty() {
            empty += 1;
            continue;
        }
        let page_record = parse_file(
            file_id,
            source_id,
            path,
            relative,
            digest,
            version,
            "pdfium-7881-text-v1",
            &text,
            &[],
        )?;
        for mut object in page_record.objects.into_iter().skip(2) {
            object.id = id("pdf-chunk", &[file_id, &page.to_string(), &object.id]);
            object.source.page = Some(page);
            object.source.offset_basis = if recognized {
                "tesseract-page-utf8-v1"
            } else {
                "pdfium-7881-page-utf8-v1"
            }
            .into();
            record.objects.push(object);
        }
        ensure!(
            record.objects.len() <= 2_000,
            "PDF exceeds 2000-object budget"
        );
    }
    record.objects[0].source.start_line = 0;
    record.objects[0].source.end_line = 0;
    record.objects[1].source.start_line = 0;
    record.objects[1].source.end_line = 0;
    for object in record.objects.iter_mut().take(2) {
        object.source.offset_basis = "pdf-container".into();
    }
    Ok((record, page_count, empty))
}

fn pdfium_path() -> Result<PathBuf> {
    Ok(std::env::current_exe()?
        .parent()
        .context("executable directory missing")?
        .join(if cfg!(target_os = "linux") {
            "libpdfium.so"
        } else {
            "pdfium.dll"
        }))
}

fn pdf_engine() -> Result<std::sync::MutexGuard<'static, Option<pdfium_render::prelude::Pdfium>>> {
    use pdfium_render::prelude::Pdfium;
    static ENGINE: std::sync::Mutex<Option<Pdfium>> = std::sync::Mutex::new(None);
    let mut guard = ENGINE
        .lock()
        .map_err(|_| anyhow::anyhow!("PDF parser lock poisoned; restart the process"))?;
    if guard.is_none() {
        let bindings = Pdfium::bind_to_library(pdfium_path()?)
            .context("PDFium runtime missing/incompatible; run scripts/setup-pdfium.ps1 then scripts/build.ps1")?;
        *guard = Some(Pdfium::new(bindings));
    }
    Ok(guard)
}
