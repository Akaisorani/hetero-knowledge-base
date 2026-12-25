//! Local package registry and trusted plugin catalog client.
mod distribution;
mod source;

use std::{
    collections::{BTreeMap, BTreeSet},
    ffi::OsString,
    fs::{self, File, OpenOptions},
    io::Read,
    path::{Path, PathBuf},
};

use anyhow::{Context, Result, bail, ensure};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use distribution::{Catalog, Release};

pub const HELP: &str = "kb plugin search CATALOG [QUERY]\nkb plugin install HOME CATALOG ID VERSION [EXPECTED_SHA256]\nkb plugin install-local HOME ZIP\nkb plugin uninstall HOME ID\nkb plugin list HOME\nkb plugin authorize HOME ID WORKSPACE --trust-current-user\nkb plugin revoke HOME ID WORKSPACE\nkb plugin rollback HOME ID\nkb plugin enumerate HOME ID WORKSPACE SOURCE\nkb plugin changes HOME ID WORKSPACE SOURCE SNAPSHOT\nkb plugin open HOME ID WORKSPACE SOURCE OBJECT REVISION\nkb plugin snapshot HOME ID WORKSPACE SOURCE DESTINATION";

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Package {
    version: u32,
    id: String,
    release: semver::Version,
    source_protocol: Option<u32>,
    model_auth_protocol: Option<u32>,
    name: Option<String>,
    platform: Option<String>,
    entry: String,
    requires_host: semver::VersionReq,
    permission: String,
}

#[derive(Serialize, Deserialize)]
struct Installed {
    directory: String,
    executable: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    model_auth_protocol: Option<u32>,
    source: Release,
    files: BTreeMap<String, String>,
}

#[derive(Default, Serialize, Deserialize)]
struct LocalPlugin {
    active: Option<semver::Version>,
    previous: Option<semver::Version>,
    versions: BTreeMap<semver::Version, Installed>,
    grants: BTreeMap<PathBuf, BTreeSet<String>>,
}

#[derive(Default, Serialize, Deserialize)]
struct Registry {
    plugins: BTreeMap<String, LocalPlugin>,
}

enum Source<'a> {
    Catalog(&'a str),
    Local(Vec<u8>),
}

struct Home {
    root: PathBuf,
    _lock: File,
    state: Registry,
}

fn component(value: &str) -> bool {
    let reserved = value.split('.').next().unwrap_or("").to_ascii_uppercase();
    (1..=120).contains(&value.len())
        && value.as_bytes()[0].is_ascii_alphanumeric()
        && value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || b"-_.".contains(&byte))
        && !value.ends_with('.')
        && !matches!(reserved.as_str(), "CON" | "PRN" | "AUX" | "NUL")
        && !(reserved.len() == 4
            && (reserved.starts_with("COM") || reserved.starts_with("LPT"))
            && reserved.as_bytes()[3].is_ascii_digit())
}

fn read_bounded(path: &Path, limit: usize) -> Result<Vec<u8>> {
    let metadata = fs::symlink_metadata(path)?;
    ensure!(
        metadata.is_file() && !kb_core::ingestion::is_link(&metadata),
        "plugin input must be a regular file"
    );
    let mut data = Vec::new();
    File::open(path)?
        .take(limit as u64 + 1)
        .read_to_end(&mut data)?;
    ensure!(data.len() <= limit, "plugin file exceeds byte limit");
    Ok(data)
}

impl Home {
    fn open(path: &Path) -> Result<Self> {
        fs::create_dir_all(path)?;
        let root = fs::canonicalize(path)?;
        let lock = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(root.join("registry.lock"))?;
        lock.try_lock()
            .context("another plugin operation holds the registry")?;
        let file = root.join("registry.json");
        let state = if file.try_exists()? {
            serde_json::from_slice(&read_bounded(&file, 1024 * 1024)?)?
        } else {
            Registry::default()
        };
        Ok(Self {
            root,
            _lock: lock,
            state,
        })
    }

    fn save(&self) -> Result<()> {
        let mut tmp = tempfile::NamedTempFile::new_in(&self.root)?;
        serde_json::to_writer(&mut tmp, &self.state)?;
        ensure!(
            tmp.as_file().metadata()?.len() <= 1024 * 1024,
            "plugin registry exceeds size limit"
        );
        tmp.as_file().sync_all()?;
        tmp.persist(self.root.join("registry.json"))?;
        Ok(())
    }

    async fn install(
        &mut self,
        input: &str,
        id: &str,
        version: &semver::Version,
        digest: Option<&str>,
    ) -> Result<Value> {
        let selected = Catalog::read(input)
            .await?
            .releases
            .into_iter()
            .find(|item| item.id == id && &item.release == version && item.compatible())
            .context("no compatible plugin release in the selected catalog")?;
        ensure!(
            digest.is_none_or(|expected| expected == selected.sha256),
            "catalog entry changed after selection"
        );
        self.install_release(selected, Source::Catalog(input)).await
    }

    async fn install_release(
        &mut self,
        mut selected: Release,
        source: Source<'_>,
    ) -> Result<Value> {
        let id = selected.id.clone();
        let version = selected.release.clone();
        let plugin = self.state.plugins.entry(id.clone()).or_default();
        if let Some(old) = plugin.versions.get(&version) {
            ensure!(
                old.source.sha256 == selected.sha256
                    && old.source.platform == selected.platform
                    && old.source.requires_host == selected.requires_host,
                "installed version differs from the pinned catalog entry"
            );
        } else {
            ensure!(
                plugin.versions.len() < 16,
                "plugin has too many retained versions"
            );
            let bytes = match source {
                Source::Local(bytes) => bytes,
                Source::Catalog(input) => distribution::download(input, &selected).await?,
            };
            selected.download_url = None;
            let stage = tempfile::Builder::new()
                .prefix("package-")
                .tempdir_in(&self.root)?;
            let (package, files) = distribution::unpack(bytes, stage.path(), &selected)?;
            let directory = stage
                .path()
                .file_name()
                .and_then(|name| name.to_str())
                .context("invalid plugin staging path")?
                .to_owned();
            let _ = stage.keep();
            plugin.versions.insert(
                version.clone(),
                Installed {
                    directory,
                    executable: package.entry,
                    model_auth_protocol: package.model_auth_protocol,
                    source: selected,
                    files,
                },
            );
        }
        if plugin.active.as_ref() != Some(&version) {
            plugin.previous = plugin.active.replace(version.clone());
        }
        self.save()?;
        Ok(json!({"id":id,"active":version,"authorization_required":true}))
    }

    fn uninstall(&mut self, id: &str) -> Result<Value> {
        let plugin = self
            .state
            .plugins
            .get(id)
            .context("plugin is not installed")?;
        let mut dirs = Vec::new();
        for version in plugin.versions.values() {
            ensure!(
                component(&version.directory) && version.directory.starts_with("package-"),
                "invalid package directory"
            );
            let directory = self.root.join(&version.directory);
            ensure!(
                !kb_core::ingestion::is_link(&fs::symlink_metadata(&directory)?),
                "linked plugin directory"
            );
            distribution::check_files(&directory, &version.files)?;
            dirs.push((directory, version.files.keys().cloned().collect::<Vec<_>>()));
        }
        self.state.plugins.remove(id);
        self.save()?;
        // Never recurse into a package directory. Only remove verified package files.
        for (directory, files) in dirs {
            for file in files {
                fs::remove_file(directory.join(file))?;
            }
            fs::remove_dir(directory)?;
        }
        Ok(json!({"removed":id}))
    }

    fn local(&mut self, id: &str) -> Result<&mut LocalPlugin> {
        self.state
            .plugins
            .get_mut(id)
            .context("plugin is not installed")
    }

    fn grant(&mut self, id: &str, workspace: &Path, enabled: bool) -> Result<Value> {
        let workspace =
            fs::canonicalize(workspace).context("choose an existing workspace directory")?;
        ensure!(workspace.is_dir(), "workspace must be a directory");
        let plugin = self.local(id)?;
        if enabled {
            let current = plugin
                .active
                .as_ref()
                .context("plugin has no active version")?;
            let digest = plugin.versions[current].source.sha256.clone();
            plugin.grants.entry(workspace).or_default().insert(digest);
        } else {
            plugin.grants.remove(&workspace);
        }
        self.save()?;
        Ok(json!({"id":id,"authorized":enabled}))
    }

    fn rollback(&mut self, id: &str) -> Result<Value> {
        let plugin = self.local(id)?;
        let previous = plugin
            .previous
            .take()
            .context("no previous installed version")?;
        plugin.previous = plugin.active.replace(previous.clone());
        self.save()?;
        Ok(json!({"id":id,"active":previous}))
    }

    fn current(&self, id: &str, workspace: &Path) -> Result<(&Installed, PathBuf)> {
        let workspace = fs::canonicalize(workspace)?;
        let plugin = self
            .state
            .plugins
            .get(id)
            .context("plugin is not installed")?;
        let version = plugin
            .active
            .as_ref()
            .context("plugin has no active version")?;
        let installed = plugin
            .versions
            .get(version)
            .context("plugin version missing")?;
        ensure!(
            plugin
                .grants
                .get(&workspace)
                .is_some_and(|grants| grants.contains(&installed.source.sha256)),
            "plugin version requires trusted-process authorization for this workspace"
        );
        ensure!(
            component(&installed.directory) && component(&installed.executable),
            "invalid installed plugin entry"
        );
        let directory = self.root.join(&installed.directory);
        ensure!(
            !kb_core::ingestion::is_link(&fs::symlink_metadata(&directory)?),
            "linked plugin directory"
        );
        distribution::check_files(&directory, &installed.files)?;
        Ok((installed, directory))
    }
}

pub(crate) async fn run(args: &[OsString]) -> Result<()> {
    if args.first().is_none_or(|arg| arg == "--help") {
        println!("{HELP}");
        return Ok(());
    }
    let text = |i: usize| -> Result<&str> {
        args.get(i)
            .and_then(|arg| arg.to_str())
            .context("missing or invalid plugin argument")
    };
    let path =
        |i: usize| -> Result<&Path> { Ok(Path::new(args.get(i).context("missing plugin path")?)) };
    let command = text(0)?;
    if command == "search" {
        ensure!((2..=3).contains(&args.len()), "{HELP}");
        let query = args
            .get(2)
            .map(|v| v.to_string_lossy().to_lowercase())
            .unwrap_or_default();
        let items = Catalog::read(text(1)?)
            .await?
            .releases
            .into_iter()
            .filter(|item| {
                item.compatible()
                    && format!("{} {} {}", item.id, item.name, item.repository)
                        .to_lowercase()
                        .contains(&query)
            })
            .collect::<Vec<_>>();
        println!("{}", serde_json::to_string(&items)?);
        return Ok(());
    }
    let mut home = Home::open(path(1)?)?;
    let report = match (command, args.len()) {
        ("list", 2) => serde_json::to_value(&home.state.plugins)?,
        ("install-local", 3) => {
            let (release, bytes) = distribution::local(path(2)?)?;
            home.install_release(release, Source::Local(bytes)).await?
        }
        ("uninstall", 3) => home.uninstall(text(2)?)?,
        ("model-entry", 5) => {
            let (installed, dir) = home.current(text(2)?, path(3)?)?;
            ensure!(
                installed.model_auth_protocol == Some(1) && installed.source.sha256 == text(4)?,
                "model provider version changed or incompatible"
            );
            json!({"entry":dir.join(&installed.executable)})
        }
        ("install", 5 | 6) => {
            home.install(
                text(2)?,
                text(3)?,
                &semver::Version::parse(text(4)?)?,
                args.get(5).map(|_| text(5)).transpose()?,
            )
            .await?
        }
        ("authorize", 5) if text(4)? == "--trust-current-user" => {
            home.grant(text(2)?, path(3)?, true)?
        }
        ("revoke", 4) => home.grant(text(2)?, path(3)?, false)?,
        ("rollback", 3) => home.rollback(text(2)?)?,
        ("enumerate", 5) => source::enumerate(&home, text(2)?, path(3)?, text(4)?).await?,
        ("changes", 6) => source::changes(&home, text(2)?, path(3)?, text(4)?, text(5)?).await?,
        ("open", 7) => {
            source::open(&home, text(2)?, path(3)?, text(4)?, text(5)?, text(6)?).await?
        }
        ("snapshot", 6) => source::snapshot(&home, text(2)?, path(3)?, text(4)?, path(5)?).await?,
        _ => bail!("{HELP}"),
    };
    println!("{}", serde_json::to_string(&report)?);
    Ok(())
}
