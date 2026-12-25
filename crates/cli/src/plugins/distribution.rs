use std::{
    collections::{BTreeMap, BTreeSet},
    fs::{self, File},
    io::{self, Cursor, Read},
    path::Path,
    time::Duration,
};

use anyhow::{Context, Result, ensure};
use reqwest::{Client, Url};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::{Digest, Sha256};

use super::{Package, component, read_bounded};

const PACKAGE_LIMIT: usize = 32 * 1024 * 1024;
const INDEX_LIMIT: usize = 256 * 1024;
const API: &str = "https://api.github.com";

#[derive(Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Release {
    pub id: String,
    pub name: String,
    pub release: semver::Version,
    pub platform: String,
    pub requires_host: semver::VersionReq,
    pub repository: String,
    pub tag: String,
    pub asset: String,
    pub sha256: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub download_url: Option<String>,
}

impl Release {
    pub fn compatible(&self) -> bool {
        self.platform == format!("{}-{}", std::env::consts::OS, std::env::consts::ARCH)
            && semver::Version::parse(env!("CARGO_PKG_VERSION"))
                .is_ok_and(|host| self.requires_host.matches(&host))
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Catalog {
    version: u32,
    pub releases: Vec<Release>,
}

impl Catalog {
    pub async fn read(input: &str) -> Result<Self> {
        let bytes = if input.starts_with("https://") || input.starts_with("http://") {
            fetch_market(stable_url(input)?, INDEX_LIMIT).await?
        } else {
            read_bounded(Path::new(input), INDEX_LIMIT)?
        };
        let catalog: Self = serde_json::from_slice(&bytes)
            .context("expected catalog JSON, check the raw file URL and read access")?;
        ensure!(
            catalog.version == 1 && catalog.releases.len() <= 512,
            "unsupported plugin catalog or size"
        );
        let mut releases = BTreeSet::new();
        for entry in &catalog.releases {
            if let Some(link) = &entry.download_url {
                resolve(input, link, &entry.asset)?;
            }
            let repo = entry.repository.split('/').collect::<Vec<_>>();
            ensure!(
                component(&entry.id)
                    && entry.id == entry.id.to_ascii_lowercase()
                    && (entry.download_url.is_some() || repo.len() == 2)
                    && repo.iter().all(|p| component(p))
                    && component(&entry.tag)
                    && component(&entry.asset)
                    && entry.asset.ends_with(".zip")
                    && entry.sha256.len() == 64
                    && entry
                        .sha256
                        .bytes()
                        .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
                    && entry.name.len() <= 160
                    && releases.insert((&entry.id, &entry.release, &entry.platform)),
                "invalid or duplicate plugin catalog entry"
            );
        }
        Ok(catalog)
    }
}

fn secure(url: Url) -> Result<Url> {
    ensure!(
        (url.scheme() == "https"
            || (url.scheme() == "http" && url.host_str() == Some("127.0.0.1")))
            && url.host_str().is_some()
            && url.username().is_empty()
            && url.password().is_none()
            && url.fragment().is_none(),
        "invalid plugin distribution URL"
    );
    Ok(url)
}

fn http(loopback: bool) -> Result<Client> {
    let client = Client::builder()
        .user_agent("HeteroKB-plugin-market")
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(60));
    Ok(if loopback { client.no_proxy() } else { client }.build()?)
}

async fn limited(mut reply: reqwest::Response, limit: usize) -> Result<Vec<u8>> {
    ensure!(
        reply.status().is_success(),
        "plugin distribution HTTP {}",
        reply.status()
    );
    let mut bytes = Vec::new();
    while let Some(chunk) = reply
        .chunk()
        .await
        .map_err(|_| anyhow::anyhow!("could not read plugin download"))?
    {
        ensure!(
            bytes.len() + chunk.len() <= limit,
            "plugin download exceeds byte limit"
        );
        bytes.extend(chunk);
    }
    Ok(bytes)
}

async fn read_response(request: reqwest::RequestBuilder, limit: usize) -> Result<Vec<u8>> {
    limited(
        request
            .send()
            .await
            .map_err(|_| anyhow::anyhow!("plugin distribution connection failed"))?,
        limit,
    )
    .await
}

// Persistent links may contain routing parameters, never credentials or signed tickets.
// A signed redirect returned by the server lives only for the duration of this request.
fn stable_url(input: &str) -> Result<Url> {
    let url = secure(Url::parse(input)?)?;
    ensure!(
        url.query_pairs().all(|(key, _)| matches!(
            key.as_ref(),
            "ref"
                | "download"
                | "raw"
                | "inline"
                | "filepath"
                | "file_path"
                | "filePath"
                | "branch"
        )),
        "use a stable plugin URL without credentials or temporary query parameters"
    );
    Ok(url)
}

fn resolve(input: &str, link: &str, asset: &str) -> Result<Option<Url>> {
    let base = if input.starts_with("https://") || input.starts_with("http://") {
        Some(stable_url(input)?)
    } else {
        None
    };
    if link.starts_with("https://") || link.starts_with("http://") {
        let url = stable_url(link)?;
        ensure!(
            url.scheme() == "https" || base.as_ref().is_some_and(|u| u.origin() == url.origin()),
            "plugin asset must use HTTPS"
        );
        return Ok(Some(url));
    }
    ensure!(
        link.split('/').all(component) && link.rsplit('/').next() == Some(asset),
        "invalid relative plugin asset path"
    );
    Ok(base.map(|u| u.join(link)).transpose()?)
}

fn market_request(client: &Client, url: &Url, allow_auth: bool) -> Result<reqwest::RequestBuilder> {
    let request = client.get(url.clone()).header("Cache-Control", "no-cache");
    let (Ok(origin), Ok(token)) = (
        std::env::var("KB_PLUGIN_MARKET_ORIGIN"),
        std::env::var("KB_PLUGIN_MARKET_TOKEN"),
    ) else {
        return Ok(request);
    };
    if !allow_auth
        || origin.trim_end_matches('/') != url.origin().ascii_serialization()
        || token.is_empty()
    {
        return Ok(request);
    }
    Ok(
        match std::env::var("KB_PLUGIN_MARKET_AUTH")
            .as_deref()
            .unwrap_or("bearer")
        {
            "bearer" => request.bearer_auth(token),
            "private-token" => request.header("PRIVATE-TOKEN", token),
            "x-auth-token" => request.header("X-Auth-Token", token),
            _ => anyhow::bail!("unsupported KB_PLUGIN_MARKET_AUTH"),
        },
    )
}

async fn fetch_market(mut url: Url, limit: usize) -> Result<Vec<u8>> {
    let client = http(url.host_str() == Some("127.0.0.1"))?;
    let mut allow_auth = true;
    for _ in 0..=3 {
        let reply = market_request(&client, &url, allow_auth)?
            .send()
            .await
            .map_err(|_| {
                anyhow::anyhow!("plugin distribution connection failed, check network and TLS")
            })?;
        if matches!(reply.status().as_u16(), 301 | 302 | 303 | 307 | 308) {
            let location = reply
                .headers()
                .get("Location")
                .context("missing plugin redirect")?
                .to_str()?;
            let next = secure(url.join(location)?)?;
            ensure!(
                next.scheme() == "https" || next.origin() == url.origin(),
                "unsafe plugin redirect"
            );
            allow_auth &= next.origin() == url.origin();
            url = next;
            continue;
        }
        ensure!(
            !matches!(reply.status().as_u16(), 401 | 403),
            "plugin market HTTP {}, check read access and KB_PLUGIN_MARKET_ORIGIN / KB_PLUGIN_MARKET_TOKEN",
            reply.status()
        );
        ensure!(
            !reply
                .headers()
                .get("Content-Type")
                .and_then(|h| h.to_str().ok())
                .is_some_and(|mime| mime.to_ascii_lowercase().starts_with("text/html")),
            "plugin market returned HTML, check the raw download link and read access"
        );
        return limited(reply, limit).await;
    }
    anyhow::bail!("too many plugin market redirects, check read access")
}

pub(super) async fn download(input: &str, release: &Release) -> Result<Vec<u8>> {
    if let Some(link) = &release.download_url {
        let bytes = match resolve(input, link, &release.asset)? {
            Some(url) => fetch_market(url, PACKAGE_LIMIT).await?,
            None => {
                let root = Path::new(input).canonicalize()?;
                let root = root.parent().context("missing catalog directory")?;
                let path = link
                    .split('/')
                    .fold(root.to_owned(), |path, part| path.join(part));
                ensure!(
                    path.canonicalize()?.starts_with(root),
                    "plugin asset outside catalog directory"
                );
                read_bounded(&path, PACKAGE_LIMIT)?
            }
        };
        ensure!(
            hash(&bytes) == release.sha256,
            "downloaded plugin digest mismatch"
        );
        return Ok(bytes);
    }
    github_asset(release).await
}

async fn github_asset(release: &Release) -> Result<Vec<u8>> {
    let root = std::env::var("KB_PLUGIN_TEST_GITHUB_API").unwrap_or_else(|_| API.into());
    let mut base = secure(Url::parse(&root)?)?;
    let official = base.as_str() == format!("{API}/");
    ensure!(
        official || (base.scheme() == "http" && base.host_str() == Some("127.0.0.1")),
        "test GitHub endpoint must be local"
    );
    base.set_query(None);
    let repo = format!("repos/{}", release.repository);
    let client = http(!official)?;
    let request = |url, accept| {
        let request = client.get(url).header("Accept", accept);
        if official && let Ok(token) = std::env::var("KB_PLUGIN_GITHUB_TOKEN") {
            return request.bearer_auth(token);
        }
        request
    };
    let bytes = read_response(
        request(
            base.join(&format!("{repo}/releases/tags/{}", release.tag))?,
            "application/vnd.github+json",
        ),
        INDEX_LIMIT,
    )
    .await?;
    let metadata: Value = serde_json::from_slice(&bytes)?;
    ensure!(
        metadata["tag_name"] == release.tag && metadata["draft"] == false,
        "unexpected GitHub release"
    );
    let asset = metadata["assets"]
        .as_array()
        .into_iter()
        .flatten()
        .find(|a| a["name"] == release.asset && a["state"] == "uploaded")
        .context("pinned asset missing from GitHub release")?;
    let id = asset["id"].as_u64().context("invalid GitHub asset ID")?;
    let length = asset["size"]
        .as_u64()
        .context("invalid GitHub asset size")?;
    ensure!(
        (1..=PACKAGE_LIMIT as u64).contains(&length),
        "GitHub plugin asset exceeds size limit"
    );
    if let Some(digest) = asset["digest"].as_str() {
        ensure!(
            digest == format!("sha256:{}", release.sha256),
            "GitHub asset digest differs from catalog"
        );
    }
    let mut reply = request(
        base.join(&format!("{repo}/releases/assets/{id}"))?,
        "application/octet-stream",
    )
    .send()
    .await
    .map_err(|_| anyhow::anyhow!("plugin asset connection failed"))?;
    if reply.status().is_redirection() {
        let redirect = secure(Url::parse(
            reply
                .headers()
                .get("Location")
                .context("missing asset redirect")?
                .to_str()?,
        )?)?;
        ensure!(
            official
                && redirect.scheme() == "https"
                && matches!(
                    redirect.host_str(),
                    Some("release-assets.githubusercontent.com" | "objects.githubusercontent.com")
                ),
            "unexpected asset redirect"
        );
        reply = client
            .get(redirect)
            .send()
            .await
            .map_err(|_| anyhow::anyhow!("GitHub asset download failed"))?;
    }
    let bytes = limited(reply, length as usize).await?;
    ensure!(
        bytes.len() as u64 == length && hash(&bytes) == release.sha256,
        "downloaded plugin digest or length mismatch"
    );
    Ok(bytes)
}

pub(super) fn hash(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

pub(super) fn local(path: &Path) -> Result<(Release, Vec<u8>)> {
    let bytes = read_bounded(path, PACKAGE_LIMIT)?;
    let package: Package = {
        let mut archive = zip::ZipArchive::new(Cursor::new(&bytes))?;
        let manifest = archive.by_name("plugin.json")?;
        ensure!(manifest.size() <= 16384, "manifest too large");
        serde_json::from_reader(manifest.take(16385))?
    };
    ensure!(
        component(&package.id) && package.id == package.id.to_ascii_lowercase(),
        "invalid plugin ID"
    );
    let name = package.name.context("local package requires name")?;
    ensure!(
        !name.trim().is_empty() && name.len() <= 160 && !name.chars().any(char::is_control),
        "invalid plugin name"
    );
    let release = Release {
        id: package.id,
        name,
        tag: package.release.to_string(),
        release: package.release,
        platform: package
            .platform
            .context("local package requires platform")?,
        requires_host: package.requires_host,
        repository: "local".into(),
        asset: "package.zip".into(),
        sha256: hash(&bytes),
        download_url: None,
    };
    ensure!(
        release.compatible(),
        "incompatible plugin platform or host version"
    );
    Ok((release, bytes))
}

pub(super) fn unpack(
    bytes: Vec<u8>,
    target: &Path,
    entry: &Release,
) -> Result<(Package, BTreeMap<String, String>)> {
    let mut archive = zip::ZipArchive::new(Cursor::new(bytes))?;
    ensure!(
        (1..=64).contains(&archive.len()),
        "plugin package exceeds entry count limit"
    );
    let mut expanded = 0_u64;
    let mut names = BTreeSet::new();
    let mut files = BTreeMap::new();
    for index in 0..archive.len() {
        let item = archive.by_index(index)?;
        let name = item.name().to_owned();
        ensure!(
            component(&name)
                && names.insert(name.to_ascii_lowercase())
                && item.is_file()
                && item
                    .unix_mode()
                    .is_none_or(|mode| matches!(mode & 0o170000, 0 | 0o100000)),
            "unsafe plugin archive entry"
        );
        let size = item.size();
        expanded = expanded.saturating_add(size);
        ensure!(
            expanded <= 64 * 1024 * 1024,
            "plugin archive exceeds unpacked size limit"
        );
        let mut output = File::create_new(target.join(&name))?;
        let mut digest = Sha256::new();
        let mut item = item.take(size + 1);
        let mut buffer = [0; 32768];
        loop {
            let n = item.read(&mut buffer)?;
            if n == 0 {
                break;
            }
            use std::io::Write;
            output.write_all(&buffer[..n])?;
            digest.update(&buffer[..n]);
        }
        ensure!(
            output.metadata()?.len() == size,
            "plugin archive size mismatch"
        );
        output.sync_all()?;
        files.insert(name, format!("{:x}", digest.finalize()));
    }
    let package: Package =
        serde_json::from_slice(&read_bounded(&target.join("plugin.json"), 16 * 1024)?)?;
    let host = semver::Version::parse(env!("CARGO_PKG_VERSION"))?;
    ensure!(
        package.id == entry.id
            && package.release == entry.release
            && package.version == 1
            && matches!(
                (package.source_protocol, package.model_auth_protocol),
                (Some(kb_engine_sdk::source::VERSION), None) | (None, Some(1))
            )
            && package
                .platform
                .as_ref()
                .is_none_or(|p| p == &entry.platform)
            && package.requires_host == entry.requires_host
            && package.requires_host.matches(&host)
            && package.permission == "trusted_current_user"
            && component(&package.entry)
            && files.contains_key(&package.entry),
        "incompatible or unrecognized plugin manifest"
    );
    #[cfg(windows)]
    ensure!(
        package.entry.to_ascii_lowercase().ends_with(".exe"),
        "Windows plugins must be .exe files"
    );
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(
            target.join(&package.entry),
            fs::Permissions::from_mode(0o500),
        )?;
    }
    Ok((package, files))
}

pub(super) fn check_files(path: &Path, expected: &BTreeMap<String, String>) -> Result<()> {
    let mut seen = 0;
    for entry in fs::read_dir(path)? {
        let entry = entry?;
        let name = entry.file_name();
        let digest = name
            .to_str()
            .and_then(|name| expected.get(name))
            .context("unapproved plugin directory entry")?;
        let file = entry.path();
        let meta = fs::symlink_metadata(&file)?;
        ensure!(
            meta.is_file() && !kb_core::ingestion::is_link(&meta) && meta.len() <= 64 * 1024 * 1024,
            "invalid plugin package file"
        );
        let mut hash = Sha256::new();
        io::copy(&mut File::open(file)?, &mut hash)?;
        ensure!(
            format!("{:x}", hash.finalize()) == *digest,
            "installed plugin file changed"
        );
        seen += 1;
    }
    ensure!(
        seen == expected.len(),
        "installed plugin is missing package files"
    );
    Ok(())
}
