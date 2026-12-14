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
const MAX_DELAY: Duration = Duration::from_secs(5);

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
    unavailable: Vec<String>,
    warnings: Vec<String>,
}

struct Pending {
    first: Instant,
    last: Instant,
    rearm: bool,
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
            for path in &event.paths {
                let path = path_key(path);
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
        });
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

    fn take_change(&mut self) -> Result<bool, String> {
        let due = {
            let mut pending = self.pending.lock().map_err(crate::message)?;
            let ready = pending
                .as_ref()
                .is_some_and(|x| x.last.elapsed() >= QUIET || x.first.elapsed() >= MAX_DELAY);
            if ready { pending.take() } else { None }
        };
        let Some(event) = due else {
            return Ok(false);
        };
        let available = is_available(&self.root, self.file);
        if event.rearm || available != self.available {
            self.arm();
        }
        Ok(self.available)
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
        unavailable: Vec::new(),
        warnings: Vec::new(),
    };
    for (id, watch) in watches.iter_mut() {
        if take_changes && watch.take_change()? {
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
