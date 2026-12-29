mod parallel;
mod record;
mod relations;
use record::parse_file;
pub use relations::relations;
mod pdf;
use pdf::{parse_pdf,pdf_engine};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::{Path, PathBuf},
    time::{Duration, Instant},
};

use anyhow::{Context, Result, ensure};

use crate::model::*;

#[derive(Debug, Clone)]
pub struct ScanOptions {
    pub exclude: String,
    /// Internal partition used by the resumable collection scanner.
    pub shard: Option<(u16, u16)>,
    #[doc(hidden)]
    pub planned_paths: Option<Vec<PathBuf>>,
    #[doc(hidden)]
    pub priority_file: Option<PathBuf>,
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
    /// Opaque receipt for a staged, immutable connector manifest.
    pub connector_commit: Option<String>,
    #[doc(hidden)]
    pub reparse_im: bool,
    #[doc(hidden)]
    pub workspace_remaining: Option<(usize, usize)>,
    #[doc(hidden)]
    pub speech_checkpoint_root: Option<PathBuf>,
    pub progress: Option<fn(ScanProgress<'_>)>,
}

pub const DEFAULT_MAX_FILES: usize = 1_000_000;
const MAX_TEXT_BYTES: u64 = 16 * 1024 * 1024;
pub(crate) const MAX_DOCUMENT_BYTES: u64 = 128 * 1024 * 1024;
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
            exclude: String::new(),
            priority_file: None,
            managed_shard: None,
            reuse_paths: None,
            max_files: DEFAULT_MAX_FILES,
            max_file_bytes: MAX_TEXT_BYTES,
            max_pdf_bytes: MAX_DOCUMENT_BYTES,
            max_total_bytes: 2 * 1024 * 1024 * 1024,
            extensions: None,
            im_conversations: None,
            expected_source_id: None,
            connector_commit: None,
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

pub(crate) fn check_source_root(root: &Path) -> Result<()> {
    ensure!(
        !crate::scan_policy::protected_root(root),
        "Git 或其他敏感目录不能作为来源"
    );
    Ok(())
}

pub(crate) fn excluded(path: &Path) -> bool {
    let name = path
        .file_name()
        .unwrap_or_default()
        .to_string_lossy()
        .to_lowercase();
    crate::scan_policy::restricted(&name,path)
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

pub(crate) fn supported(path: &Path) -> bool {
    crate::scan_policy::projection(path).is_some() || crate::media::format(path).is_some() || matches!(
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

type VisitFile<'a> = dyn FnMut(&Path, &fs::Metadata) -> Result<()> + 'a;

struct Inventory<'a> {
    rules: crate::scan_policy::Rules,
    paths: Vec<PathBuf>,
    report: ScanReport,
    unread: BTreeSet<PathBuf>,
    extensions: &'a Option<BTreeSet<String>>,
    progress: Progress,
    max_files: usize,
    visited: usize,
    selected: usize,
    visit: Option<&'a mut VisitFile<'a>>,
}

impl<'a> Inventory<'a> {
    fn new(options: &'a ScanOptions) -> Result<Self> {
        Ok(Self {
            rules:crate::scan_policy::Rules::parse(&options.exclude)?,
            paths: Vec::new(),
            report: ScanReport::default(),
            unread: BTreeSet::new(),
            extensions: &options.extensions,
            progress: Progress::new(options.progress),
            max_files: options.max_files,
            visited: 0,
            selected: 0,
            visit: None,
        })
    }

    fn unread(&mut self, path: &Path, error: impl std::fmt::Display) {
        failed(&mut self.report, path, error);
        self.unread.insert(path.to_owned());
    }

    fn file(&mut self, path: PathBuf, metadata: &fs::Metadata) -> Result<()> {
        self.report.discovered += 1;
        let selected = self.extensions.as_ref().is_none_or(|set| {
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
    if root == directory {
        check_source_root(root)?;
    }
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
        crate::work_budget::charge(0,1);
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
        if excluded(&path) || inventory.rules.excludes(path.strip_prefix(root)?) {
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
            if crate::scan_policy::projection(&path).is_some() {
                inventory.report.excluded += 1;
                continue;
            }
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
    visit: &'a mut VisitFile<'a>,
) -> Result<(ScanReport, BTreeSet<PathBuf>)> {
    validate_extensions(options)?;
    let mut inventory = Inventory::new(options)?;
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
    check_source_root(root)?;
    ensure!(
        options.max_files > 0
            && options.max_file_bytes > 0
            && options.max_file_bytes <= MAX_TEXT_BYTES
            && options.max_pdf_bytes > 0
            && options.max_pdf_bytes <= MAX_DOCUMENT_BYTES
            && options.max_total_bytes > 0,
        "invalid scan limits (text <=16 MiB, PDF/Office <=128 MiB)"
    );
    let mut inventory = Inventory::new(options)?;
    validate_extensions(options)?;
    if let Some(relative) = &options.priority_file {
        ensure!(options.planned_paths.is_none() && root.is_dir() && !relative.as_os_str().is_empty(), "invalid priority source");
        ensure!(!inventory.rules.excludes_tree(relative), "文件已被排除");
        let mut path=root.to_owned();
        for component in relative.components(){
            ensure!(matches!(component,std::path::Component::Normal(_)),"invalid relative path");
            path.push(component);
            ensure!(!excluded(&path) && !is_link(&fs::symlink_metadata(&path)?),"excluded or linked path");
        }
        let info=fs::metadata(&path)?;
        ensure!(canonical(&path)?==path && info.is_file() && info.len()<=file_limit(&path,options),"ineligible priority file");
        inventory.file(path,&info)?;
        ensure!(inventory.paths.len()==1,"file type outside selection");
    } else if let Some(planned) = &options.planned_paths {
        let check_shard = options.shard;
        ensure!(
            options.managed_shard.is_some()
                || check_shard.is_some_and(|(index, count)| count >= 2 && index < count),
            "planned paths require a scan shard"
        );
        let mut seen = BTreeSet::new();
        for relative in planned {
            crate::work_budget::charge(0,1);
            ensure!(
                relative
                    .components()
                    .all(|component| matches!(component, std::path::Component::Normal(_)))
                    && check_shard
                        .is_none_or(|(index, count)| shard_number(relative, count) == index)
                    && seen.insert(relative),
                "invalid or duplicated planned source path"
            );
            ensure!(!inventory.rules.excludes_tree(relative), "文件已被排除");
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
            options.shard.is_none() && !excluded(root) && !inventory.rules.excludes(Path::new(root.file_name().unwrap_or_default())),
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
    let mut inventory = Inventory::new(&options)?;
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
        .is_some_and(|ext| matches!(ext.to_ascii_lowercase().as_str(), "pdf" | "docx" | "pptx" | "xlsx" | "csv" | "tsv"))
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
        let extension=crate::scan_policy::projection(&path).map(String::from).unwrap_or(extension);
        *preview.extensions.entry(extension).or_default() += 1;
    }
    preview.failed_paths = report.failed_paths;
    preview.failures = report.failures;
    Ok(preview)
}

pub(crate) fn read_scan_file(path: &Path, root: &Path, limit: u64) -> Result<(Vec<u8>, fs::Metadata)> {
    read_checked(path, root, limit, |reader| {
        let mut bytes = Vec::new();
        reader.read_to_end(&mut bytes)?;
        Ok(bytes)
    })
}

// Both passes must validate the path before and after reading. Stream the first
// pass so its memory cost is independent of the largest authorized file.
fn read_checked<T>(
    path: &Path,
    root: &Path,
    limit: u64,
    consume: impl FnOnce(&mut dyn std::io::Read) -> std::io::Result<T>,
) -> Result<(T, fs::Metadata)> {
    use std::io::Read;
    let metadata = fs::symlink_metadata(path)?;
    ensure!(
        !is_link(&metadata) && canonical(path)?.starts_with(root),
        "source escaped authorization during scan"
    );
    let reader = fs::File::open(path)?;
    let metadata = reader.metadata()?;
    let capacity = limit.saturating_add(1);
    let mut reader = crate::work_budget::Paced(reader).take(capacity);
    let result = consume(&mut reader)?;
    ensure!(reader.limit() > 0, "source grew beyond file limit");
    ensure!(
        capacity - reader.limit() == metadata.len(),
        "source changed during scan; retry without publishing"
    );
    ensure!(
        !is_link(&fs::symlink_metadata(path)?) && canonical(path)?.starts_with(root),
        "source escaped authorization during scan"
    );
    Ok((result, metadata))
}

struct SourceFile {
    path: PathBuf,
    relative: String,
    digest: String,
    modified: Option<String>,
    size: Option<u64>,
}

pub fn scan(
    root: &Path,
    source_id: &str,
    previous: &[FileRecord],
    options: &ScanOptions,
) -> Result<(Vec<FileRecord>, ScanReport)> {
    scan_using(root, source_id, previous, options, crate::work_budget::scan_threads())
}

fn scan_using(
    root: &Path,
    source_id: &str,
    previous: &[FileRecord],
    options: &ScanOptions,
    workers: usize,
) -> Result<(Vec<FileRecord>, ScanReport)> {
    let Inventory {
        paths,
        mut report,
        mut unread,
        mut progress,
        ..
    } = candidates(root, options)?;
    if options.priority_file.is_some(){
        // Retain all siblings as-is, including renamed/deleted paths until a full reconciliation.
        unread.extend(previous.iter().map(|f|PathBuf::from(&f.path)));
    }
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
    enum Read {
        Reuse,
        Oversized(u64),
        Unreadable(anyhow::Error),
        Hashed(String, fs::Metadata),
    }
    let read = |path: &PathBuf| -> Result<_> {
        let relative = path
            .strip_prefix(base)?
            .to_str()
            .context("non-Unicode filename")?
            .to_owned();
        if options.reuse_paths.as_ref().is_some_and(|paths| paths.contains(Path::new(&relative)))
            && old.contains_key(&relative)
        {
            return Ok((relative, Read::Reuse));
        }
        let limit = file_limit(path, options);
        match fs::symlink_metadata(path) {
            Err(error) => return Ok((relative, Read::Unreadable(error.into()))),
            Ok(meta) if meta.len() > limit => return Ok((relative, Read::Oversized(limit))),
            _ => {}
        }
        let visual = crate::media::format(path).is_some();
        let result = if visual {
            crate::media::hash_file(path, root, limit)
        } else {
            read_checked(path, root, limit, |reader| reader_sha256(reader))
        };
        let outcome = match result {
            Ok((digest, meta)) => Read::Hashed(digest, meta),
            Err(error) if visual || error.downcast_ref::<std::io::Error>().is_some() => {
                Read::Unreadable(error)
            }
            Err(error) => return Err(error),
        };
        Ok((relative, outcome))
    };
    if let Some(first) = paths.first() {
        progress.update("read", first, 0, Some(total_paths));
    }
    parallel::ordered(paths, workers, parallel::read_weight, read, |index, path, prepared| {
        progress.update("read", &path, index, Some(total_paths));
        if let Some(original) = path.to_str().and_then(|path| old_paths.get(path)) {
            present.insert(*original);
        }
        let (relative, outcome) = prepared.map_or_else(|| read(&path), Ok)?;
        let (digest, metadata) = match outcome {
            Read::Reuse => {
                let file = old[&relative];
                raw.push(SourceFile {
                    path, relative, digest: file.hash.clone(), size: None,
                    modified: file.objects.first().and_then(|o| o.source.file_modified_utc.clone()),
                });
                return Ok(());
            }
            Read::Oversized(limit) => {
                report.oversized += 1;
                failed(&mut report, &path, format!("file exceeds the {} MiB limit", limit / (1024 * 1024)));
                return Ok(());
            }
            Read::Unreadable(error) => {
                failed(&mut report, &path, error);
                unread.insert(path);
                return Ok(());
            }
            Read::Hashed(digest, metadata) => (digest, metadata),
        };
        if crate::media::format(&path).is_none() {
            total += metadata.len();
        }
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
        raw.push(SourceFile { path, relative, digest, modified, size: Some(metadata.len()) });
        Ok(())
    })?;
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
    let parse = |file: &SourceFile,
                 report: &mut ScanReport,
                 unread: &mut BTreeSet<PathBuf>,
                 progress: &mut Progress,
                 checkpoints: Option<&crate::speech_cache::Checkpoints>|
     -> Result<Option<(FileRecord, bool)>> {
        let SourceFile { path, relative, digest, modified, size } = file;
        let (path, relative, digest) = (path.clone(), relative.clone(), digest.clone());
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
                failed(report,&path,error);
                unread.insert(path);
                return Ok(None);
            }
        };
        let mut profile = match extension.as_str() {
            _ if crate::scan_policy::projection(&path).is_some() => Some(format!("config-keys-v1-{}",crate::scan_policy::projection(&path).unwrap())),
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
            "pptx" => Some("office-pptx-slides-v3".to_owned()),
            "pdf" => ocr.as_ref().map(crate::office::Ocr::profile),
            name => {
                let structural = crate::chunking::profile(name);
                let previous = prior
                    .filter(|file| file.hash == digest && structural.is_some() && !crate::chunking::native_source(name))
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
                && (!is_pdf || f.encoding == "pdfium-7881-text-v2")
                && f.parser_profile == profile
                && !(im_export && (options.reparse_im || renamed.is_some()))
        });
        let (bytes, text, encoding) = if let Some(known) = reusable {
            (vec![], String::new(), known.encoding.clone())
        } else if is_visual {
            (vec![], String::new(), "visual-utf8-v1".into())
        } else {
            let (bytes, _) = match read_scan_file(&path, root, size.unwrap_or_else(|| file_limit(&path, options))) {
                Ok(result) => result,
                Err(error) if error.downcast_ref::<std::io::Error>().is_some() => {
                    failed(report, &path, error);
                    unread.insert(path);
                    if let Some(renamed) = renamed {
                        unread.insert(PathBuf::from(&renamed.path));
                    }
                    return Ok(None);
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
                return Ok(None);
            }
            let (text, encoding) = match if is_pdf {
                Ok((String::new(), "pdfium-7881-text-v2".into()))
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
                    failed(report, &path, &error);
                    if report.warnings.len() < 20 {
                        report.warnings.push(format!(
                            "unsupported text encoding skipped: {}: {error}",
                            path.display()
                        ));
                    }
                    return Ok(None);
                }
            };
            if crate::scan_policy::contains_key(&text) {
                report.excluded+=1;
                return Ok(None);
            }
            let text=if let Some(kind)=crate::scan_policy::projection(&path) {
                crate::scan_policy::project(kind,&text)
            }else{text};
            if extension == "json" && is_engine_manifest(&text) {
                report.excluded += 1;
                return Ok(None);
            }
            if extension == "jsonl" && !crate::im_sources::chatlab_jsonl_header(&text) {
                ensure!(
                    prior.is_none_or(|file| file.im_conversations.is_empty()),
                    "previously indexed IM export lost its ChatLab header"
                );
                report.unsupported += 1;
                return Ok(None);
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
                    &tracks,
                    crate::media::Extractors {
                        ocr: ocr.as_ref(),
                        speech: speech.as_ref(),
                        checkpoints,
                    },
                    report,
                    progress,
                )
                .and_then(|samples| {
                    let (current, _) = crate::media::hash_file(&path, root, file_limit(&path, options))?;
                    ensure!(current == digest, "media changed during extraction");
                    Ok(samples)
                });
                let crate::media::Extraction { samples, speech_error } = match parsed {
                    Ok(samples) => samples,
                    Err(error) => {
                        failed(report, &path, error);
                        unread.insert(path);
                        if let Some(renamed) = renamed { unread.insert(PathBuf::from(&renamed.path)); }
                        return Ok(None);
                    }
                };
                if let Some(error) = speech_error {
                    failed(report, &path, error);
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
                        summary_title: String::new(),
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
                        failed(report, &path, &error);
                        if report.warnings.len() < 20 {
                            report
                                .warnings
                                .push(format!("PDF skipped: {}: {error:#}", path.display()));
                        }
                        return Ok(None);
                    }
                }
            } else if is_office || notebook || matches!(extension.as_str(),"csv"|"tsv") {
                let parse = || -> Result<FileRecord> {
                    if matches!(extension.as_str(),"xlsx"|"csv"|"tsv") {
                        let tables=crate::tables::parse(&extension,&bytes,&text)?;
                        let mut record=parse_file(&file_id,source_id,&source_path,&relative,&digest,version,&encoding,"",&[])?;
                        crate::tables::index(&mut record,tables,&extension)?;
                        return Ok(record);
                    }
                    if notebook {
                        let (text,basis)=(crate::office::notebook(&bytes)?, "notebook-source-utf8-v1");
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
                        failed(report, &path, &error);
                        if report.warnings.len() < 20 {
                            report
                                .warnings
                                .push(format!("Office skipped: {}: {error:#}", path.display()));
                        }
                        return Ok(None);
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
        crate::headings::annotate(&mut record);
        record.encoding = encoding;
        record.parser_profile = profile;
        if is_visual {
            record.version = version;
        }
        for object in &mut record.objects {
            object.source.file_modified_utc.clone_from(modified);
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
        Ok(Some((record, im_export)))
    };
    // Speech checkpoints, PDFium and externally spawned tools stay on the
    // coordinator. Only isolated file parsers may produce speculative results.
    let prepare = |file: &SourceFile| {
        let mut report = ScanReport::default();
        let mut unread = BTreeSet::new();
        let parsed = parse(file, &mut report, &mut unread, &mut Progress::new(None), None)?;
        Ok((parsed, report, unread))
    };
    if let Some(first) = raw.first() {
        progress.update("parse", &first.path, 0, Some(total_raw));
    }
    parallel::ordered(raw, workers, parallel::parse_weight, prepare, |index, file, prepared| {
        progress.update("parse", &file.path, index, Some(total_raw));
        let parsed = if let Some((parsed, local, skipped)) = prepared {
            parallel::merge(&mut report, local);
            unread.extend(skipped);
            parsed
        } else {
            parse(&file, &mut report, &mut unread, &mut progress, checkpoints.as_ref())?
        };
        let Some((record, im_export)) = parsed else {
            return Ok(());
        };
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
        retained_ids.insert(record.id.clone());
        files.push(record);
        Ok(())
    })?;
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
    let limit = file_limit(path, &ScanOptions::default());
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
