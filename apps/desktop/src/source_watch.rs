use std::{
    collections::BTreeMap,
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};

use notify::{Event, EventKind, RecommendedWatcher, RecursiveMode, Watcher, event::ModifyKind};
use serde::{Deserialize, Serialize};
use tauri::State;

const QUIET: Duration = Duration::from_millis(1100);
const EDIT_QUIET: Duration = Duration::from_secs(12);
const MAX_DELAY: Duration = Duration::from_secs(300);
fn due(p: &Pending, now: Instant) -> bool {
    now.duration_since(p.last) >= if p.edit { EDIT_QUIET } else { QUIET }
        || now.duration_since(p.first) >= MAX_DELAY
}

#[derive(Default)]
pub struct SourceWatches(Mutex<BTreeMap<String, SourceWatch>>);

#[derive(Deserialize)]
pub struct WatchTarget {
    id: String,
    root: PathBuf,
    #[serde(default)]
    file: bool,
}

#[derive(Serialize)]
pub struct WatchUpdate {
    changed: Vec<String>,
    edits: BTreeMap<String, (PathBuf, bool)>,
    unavailable: Vec<String>,
    warnings: Vec<String>,
}

struct Pending {
    first: Instant,
    last: Instant,
    rearm: bool,
    edit: bool,
    preferred: Option<PathBuf>,
    reconcile: bool,
}

struct SourceWatch {
    root: PathBuf,
    parent: Option<PathBuf>,
    pending: Arc<Mutex<Option<Pending>>>,
    watcher: Option<RecommendedWatcher>,
    available: bool,
    warning: Option<String>,
    file: bool,
}

fn path_key(path: &Path) -> PathBuf {
    #[cfg(windows)]
    {
        let path = path.to_string_lossy();
        let standard = if let Some(rest) = path.strip_prefix(r"\\?\UNC\") {
            format!(r"\\{rest}")
        } else {
            path.strip_prefix(r"\\?\").unwrap_or(&path).to_owned()
        };
        PathBuf::from(standard.to_lowercase())
    }
    #[cfg(not(windows))]
    {
        path.to_owned()
    }
}

fn is_available(path: &Path, file: bool) -> bool {
    std::fs::symlink_metadata(path).is_ok_and(|meta| {
        let kind_matches = if file { meta.is_file() } else { meta.is_dir() };
        #[cfg(windows)]
        {
            use std::os::windows::fs::MetadataExt;
            // A moved source may be replaced with a junction. Its replacement needs explicit selection.
            kind_matches && meta.file_attributes() & 0x400 == 0
        }
        #[cfg(not(windows))]
        {
            kind_matches && !meta.file_type().is_symlink()
        }
    })
}

fn observe(event: notify::Result<Event>, root: &Path, pending: &Mutex<Option<Pending>>) {
    let mut edit = false;
    let mut preferred = None;
    let mut reconcile = true;
    let rearm = match event {
        Err(_) => true,
        Ok(event) if event.need_rescan() => true,
        Ok(event) => {
            if !event.kind.is_create() && !event.kind.is_remove() && !event.kind.is_modify() {
                return;
            }
            let lifecycle = !event.kind.is_modify()
                || matches!(event.kind, EventKind::Modify(ModifyKind::Name(_)));
            let mut inside = false;
            let mut exact_root_change = false;
            reconcile = lifecycle || event.paths.len() != 1;
            for path in &event.paths {
                let original = path;
                let path = path_key(path);
                if root.file_name().is_some_and(|s| s == ".git") {
                    // Explicit Git sources need ref changes only. Ignore object and index churn.
                    if let Ok(rel) = path.strip_prefix(root)
                        && (matches!(rel.to_str(), Some("head" | "packed-refs" | "config"))
                            || rel.starts_with("refs/heads")
                                && rel.extension().is_none_or(|s| s != "lock"))
                    {
                        inside = true;
                    }
                    continue;
                }
                if path.iter().any(|part| part == ".git") {
                    continue;
                }
                let code = path.starts_with(root)
                    && matches!(
                        path.extension().and_then(|s| s.to_str()),
                        Some(
                            "rs" | "c"
                                | "h"
                                | "cpp"
                                | "hpp"
                                | "cc"
                                | "js"
                                | "jsx"
                                | "ts"
                                | "tsx"
                                | "go"
                                | "java"
                                | "py"
                                | "sql"
                                | "sh"
                                | "cs"
                                | "kt"
                                | "swift"
                                | "json"
                                | "toml"
                                | "yaml"
                                | "yml"
                        )
                    );
                if code && path != root {
                    edit = true;
                    // Keep the original spelling of the last saved file. The catalog is case-sensitive.
                    if let Ok(relative) = path.strip_prefix(root) {
                        let n = original
                            .components()
                            .count()
                            .saturating_sub(relative.components().count());
                        preferred = Some(original.components().skip(n).collect::<PathBuf>());
                    }
                }
                inside |= path.starts_with(root);
                exact_root_change |= lifecycle && path == root;
            }
            if !inside {
                return;
            }
            exact_root_change
        }
    };
    if let Ok(mut state) = pending.lock() {
        let now = Instant::now();
        let batch = state.get_or_insert(Pending {
            first: now,
            last: now,
            rearm: false,
            edit: false,
            preferred: None,
            reconcile: false,
        });
        batch.reconcile |= reconcile
            || preferred.is_none()
            || batch.preferred.is_some() && batch.preferred != preferred;
        if preferred.is_some() {
            batch.preferred = preferred;
        }
        batch.edit |= edit;
        batch.last = now;
        batch.rearm |= rearm;
    }
}

impl SourceWatch {
    fn new(root: PathBuf, file: bool) -> Self {
        let now = Instant::now();
        let parent = root.parent().map(Path::to_owned);
        let mut state = Self {
            root,
            parent,
            pending: Arc::new(Mutex::new(Some(Pending {
                first: now,
                last: now,
                rearm: false,
                edit: false,
                preferred: None,
                reconcile: true,
            }))),
            watcher: None,
            available: false,
            warning: None,
            file,
        };
        state.arm();
        state
    }

    fn arm(&mut self) {
        let root_key = path_key(&self.root);
        let pending = Arc::clone(&self.pending);
        self.available = is_available(&self.root, self.file);
        self.warning = None;
        self.watcher =
            match notify::recommended_watcher(move |event| observe(event, &root_key, &pending)) {
                Ok(mut watcher) => {
                    if let Some(parent) = &self.parent
                        && let Err(error) = watcher.watch(parent, RecursiveMode::NonRecursive)
                    {
                        self.warning = Some(format!(
                            "{}：无法监控上级目录（{error}）",
                            self.root.display()
                        ));
                    }
                    if self.available
                        && !self.file
                        && let Err(error) = watcher.watch(&self.root, RecursiveMode::Recursive)
                    {
                        self.warning = Some(format!(
                            "{}：无法监控文件变化（{error}）",
                            self.root.display()
                        ));
                    }
                    Some(watcher)
                }
                Err(error) => {
                    self.warning = Some(format!(
                        "{}：无法启动文件监控（{error}）",
                        self.root.display()
                    ));
                    None
                }
            };
    }

    fn take_change(&mut self) -> Result<Option<Pending>, String> {
        let due = {
            let mut pending = self.pending.lock().map_err(crate::message)?;
            let ready = pending.as_ref().is_some_and(|x| due(x, Instant::now()));
            if ready { pending.take() } else { None }
        };
        let Some(event) = due else {
            return Ok(None);
        };
        let available = is_available(&self.root, self.file);
        if event.rearm || available != self.available {
            self.arm();
        }
        Ok(self.available.then_some(event))
    }
}

#[tauri::command]
pub fn observe_sources(
    state: State<'_, SourceWatches>,
    sources: Vec<WatchTarget>,
    take_changes: bool,
) -> Result<WatchUpdate, String> {
    let mut watches = state.0.lock().map_err(crate::message)?;
    let targets: BTreeMap<_, _> = sources
        .into_iter()
        .filter(|s| s.root.is_absolute())
        .map(|s| (s.id, (s.root, s.file)))
        .collect();
    watches.retain(|id, old| {
        targets
            .get(id)
            .is_some_and(|(root, file)| *root == old.root && *file == old.file)
    });
    for (id, (root, file)) in targets {
        watches
            .entry(id)
            .or_insert_with(|| SourceWatch::new(root, file));
    }
    let mut update = WatchUpdate {
        changed: Vec::new(),
        edits: BTreeMap::new(),
        unavailable: Vec::new(),
        warnings: Vec::new(),
    };
    for (id, watch) in watches.iter_mut() {
        if take_changes && let Some(event) = watch.take_change()? {
            if let Some(path) = event.preferred {
                update.edits.insert(id.clone(), (path, !event.reconcile));
            }
            update.changed.push(id.clone());
        }
        if !watch.available {
            update.unavailable.push(id.clone());
        }
        if let Some(warning) = &watch.warning {
            update.warnings.push(warning.clone());
        }
    }
    Ok(update)
}

#[test]
fn autosaves_coalesce_until_quiet() {
    let start = Instant::now();
    let mut p = Pending {
        first: start,
        last: start,
        edit: true,
        preferred: None,
        reconcile: false,
        rearm: false,
    };
    for i in 1..100 {
        let now = start + Duration::from_secs(i);
        assert!(!due(&p, now));
        p.last = now;
    }
    assert!(due(&p, p.last + EDIT_QUIET));
    p.last = start + MAX_DELAY;
    assert!(due(&p, p.last));
}

#[test]
fn repeated_edits_can_hint_a_single_path_without_skipping_renames() {
    let root = Path::new(r"C:\synthetic");
    let pending = Mutex::new(None);
    for _ in 0..100 {
        observe(
            Ok(Event::new(EventKind::Modify(ModifyKind::Any)).add_path(root.join("Main.rs"))),
            &path_key(root),
            &pending,
        );
    }
    {
        let guard = pending.lock().unwrap();
        let batch = guard.as_ref().unwrap();
        assert_eq!(batch.preferred.as_deref(), Some(Path::new("Main.rs")));
        assert!(!batch.reconcile && batch.edit);
    }
    observe(
        Ok(Event::new(EventKind::Modify(ModifyKind::Any)).add_path(root.join("Next.rs"))),
        &path_key(root),
        &pending,
    );
    assert!(pending.lock().unwrap().as_ref().unwrap().reconcile);
}

#[test]
fn ignore_git_churn_but_keep_worktree_events() {
    let root = Path::new(r"c:\synthetic");
    let pending = Mutex::new(None);
    for item in [
        ".git/index.lock",
        "nested/.GIT/objects/ab/hash",
        ".git/refs/heads/main",
    ] {
        observe(
            Ok(Event::new(EventKind::Modify(ModifyKind::Any)).add_path(root.join(item))),
            root,
            &pending,
        );
    }
    assert!(pending.lock().unwrap().is_none());
    observe(
        Ok(Event::new(EventKind::Modify(ModifyKind::Any)).add_path(root.join("src/Main.rs"))),
        root,
        &pending,
    );
    assert!(pending.lock().unwrap().as_ref().unwrap().edit);
}

#[test]
fn git_source_responds_only_to_refs_and_configuration() {
    let root = Path::new(r"c:\synthetic\.git");
    for item in [
        "objects/ab/hash",
        "refs/heads/main.lock",
        "index",
        "logs/HEAD",
        "index.lock",
        "HEAD",
        "refs/heads/team/main",
        "packed-refs",
        "config",
    ] {
        let pending = Mutex::new(None);
        observe(
            Ok(Event::new(EventKind::Modify(ModifyKind::Any)).add_path(root.join(item))),
            root,
            &pending,
        );
        let expected = matches!(
            item,
            "HEAD" | "refs/heads/team/main" | "packed-refs" | "config"
        );
        assert_eq!(pending.lock().unwrap().is_some(), expected, "{item}");
    }
}
