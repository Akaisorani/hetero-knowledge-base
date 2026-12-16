//! Exclusion-only glob subset. Rules never override protected paths.
use anyhow::{Result, ensure};
use regex::RegexSet;
use std::path::Path;

pub struct Rules(RegexSet);

impl Rules {
    pub fn parse(input: &str) -> Result<Self> {
        ensure!(input.len() <= 8192, "排除规则最多 8192 字节");
        let mut patterns = Vec::new();
        for raw in input.lines() {
            let line = raw.trim();
            if line.is_empty() || line.starts_with('#') {
                continue;
            }
            ensure!(
                patterns.len() < 128
                    && line.len() <= 512
                    && !line.starts_with('!')
                    && !line.contains(['[', ']', '\\', '\0']),
                "排除规则支持 /、*、?、** 和 # 注释，不支持否定、字符组或反斜杠"
            );
            let body = line.trim_end_matches('/');
            let mut out = String::from(if body.contains('/') {
                "(?i)^"
            } else {
                "(?i)(?:^|/)"
            });
            let parts = body
                .strip_prefix('/')
                .unwrap_or(body)
                .split('/')
                .collect::<Vec<_>>();
            for (i, part) in parts.iter().enumerate() {
                ensure!(
                    !matches!(*part, "" | "." | "..") && (*part == "**" || !part.contains("**")),
                    "路径段无效，** 应独占一段"
                );
                if *part == "**" {
                    out.push_str(if i + 1 == parts.len() {
                        ".*"
                    } else {
                        "(?:[^/]+/)*"
                    });
                } else {
                    for c in part.chars() {
                        match c {
                            '*' => out.push_str("[^/]*"),
                            '?' => out.push_str("[^/]"),
                            v => out.push_str(&regex::escape(&v.to_string())),
                        }
                    }
                    if i + 1 < parts.len() {
                        out.push('/');
                    }
                }
            }
            out.push('$');
            patterns.push(out);
        }
        Ok(Self(RegexSet::new(patterns)?))
    }
    pub fn excludes(&self, relative: &Path) -> bool {
        !self.0.is_empty()
            && self
                .0
                .is_match(relative.to_string_lossy().replace('\\', "/").as_str())
    }
    pub fn excludes_tree(&self, relative: &Path) -> bool {
        relative.ancestors().any(|p| self.excludes(p))
    }
}
fn under(p: &Path, name: &str) -> bool {
    p.iter().any(|c| c.eq_ignore_ascii_case(name))
}
pub fn protected_root(path: &Path) -> bool {
    path.iter().any(|part| {
        [
            ".git",
            ".gnupg",
            ".aws",
            ".kube",
            ".azure",
            ".docker",
            ".password-store",
            ".pki",
            ".vault",
            ".keyrings",
        ]
        .iter()
        .any(|s| part.eq_ignore_ascii_case(s))
    }) || path.ancestors().skip(1).any(|p| {
        p.file_name()
            .is_some_and(|s| s.eq_ignore_ascii_case(".ssh"))
    }) && !is_ssh_config(path)
        || codex_private(path)
}
fn codex_private(path: &Path) -> bool {
    if !under(path, ".codex") {
        return false;
    }
    let parts = path
        .iter()
        .skip_while(|s| !s.eq_ignore_ascii_case(".codex"))
        .skip(1);
    for c in parts {
        if [
            "sessions",
            ".credentials.json",
            "credentials.json",
            "secrets",
            "logs",
            "sqlite",
            "archived_sessions",
            "log",
            "auth.json",
            "history.jsonl",
            "config.toml",
            "state",
            "cache",
            "tmp",
            "plugins",
            "memories",
            "shell_snapshots",
        ]
        .iter()
        .any(|s| c.eq_ignore_ascii_case(s))
        {
            return true;
        }
    }
    false
}
fn is_ssh_config(path: &Path) -> bool {
    path.parent()
        .and_then(Path::file_name)
        .is_some_and(|s| s.eq_ignore_ascii_case(".ssh"))
        && path.file_name().is_some_and(|s| {
            s.eq_ignore_ascii_case("config") || s.eq_ignore_ascii_case("ssh_config")
        })
}
pub fn restricted(name: &str, path: &Path) -> bool {
    if name == ".ssh" {
        return false;
    }
    if under(path, ".ssh") {
        return !is_ssh_config(path);
    }
    let bare = name.trim_start_matches('.');
    if [
        "credentials",
        "password",
        "passwd",
        "secret",
        "secrets",
        "token",
        "tokens",
        "api-key",
        "api_key",
        "apikey",
        "private_key",
    ]
    .iter()
    .any(|prefix| {
        bare.strip_prefix(prefix)
            .is_some_and(|rest| rest.is_empty() || rest.starts_with(['.', '-', '_']))
    }) || codex_private(path)
    {
        return true;
    }
    matches!(
        name,
        ".git"
            | ".hg"
            | ".svn"
            | ".idea"
            | ".vs"
            | ".venv"
            | ".tox"
            | ".cache"
            | ".pytest_cache"
            | ".ruff_cache"
            | ".mypy_cache"
            | ".gradle"
            | ".next"
            | ".nuxt"
            | ".turbo"
            | ".local"
            | ".pnpm-store"
            | ".yarn"
            | ".npm"
            | ".cargo"
            | ".rustup"
            | ".trash"
            | ".terraform"
            | ".aws"
            | ".kube"
            | ".gnupg"
            | ".docker"
            | ".azure"
            | ".password-store"
            | ".config"
            | ".mozilla"
            | ".gitconfig"
            | ".pki"
            | ".vault"
            | ".keyrings"
            | ".aws-credentials"
            | ".auth.json"
            | ".security"
            | ".bash_sessions"
            | ".zsh_sessions"
            | ".python_history"
            | ".mysql_history"
            | ".psql_history"
            | ".git-credentials"
            | ".netrc"
            | ".npmrc"
            | ".pypirc"
            | ".bash_history"
            | ".zsh_history"
            | "dist"
            | "build"
            | "coverage"
            | "__pycache__"
            | "appdata"
            | "system volume information"
            | "$recycle.bin"
            | "auth.json"
            | "known_hosts"
            | "authorized_keys"
            | "private_key"
            | "passwords.txt"
            | "kubeconfig"
            | "id_dsa"
            | "id_ecdsa"
            | "id_rsa"
            | "id_ed25519"
    ) || name.starts_with("id_dsa")
        || name.starts_with("id_rsa")
        || name.starts_with("id_ed25519")
        || name.starts_with("id_ecdsa")
        || name.starts_with(".env")
            && !(name == ".env" || name.starts_with(".env.") && !name.ends_with(".json"))
        || [
            ".ppk", ".p8", ".jks", ".gpg", ".asc", ".ovpn", ".bak", ".swp", ".tmp", ".tfstate",
        ]
        .iter()
        .any(|s| name.ends_with(s))
        || name.starts_with(".env.")
            && path.extension().is_some_and(|ext| {
                ![
                    "local",
                    "production",
                    "staging",
                    "development",
                    "test",
                    "example",
                    "sample",
                    "dev",
                    "prod",
                    "template",
                ]
                .iter()
                .any(|s| ext.eq_ignore_ascii_case(s))
            })
}
pub fn projection(path: &Path) -> Option<&'static str> {
    if is_ssh_config(path) {
        return Some("ssh-config");
    }
    let n = path.file_name()?.to_str()?;
    if n.eq_ignore_ascii_case(".env") || n.get(..5).is_some_and(|s| s.eq_ignore_ascii_case(".env."))
    {
        return Some("env");
    }
    None
}
pub fn project(kind: &str, text: &str) -> String {
    let mut fields = std::collections::BTreeSet::new();
    for line in text.lines() {
        if fields.len() >= 256 {
            break;
        }
        let line = line.trim();
        if kind == "env" {
            if let Some((k, _)) = line.strip_prefix("export ").unwrap_or(line).split_once('=') {
                let k = k.trim();
                if k.len() <= 80
                    && k.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_')
                    && k.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
                {
                    fields.insert(k);
                }
            }
        } else {
            let mut words = line.split_ascii_whitespace();
            if words.next().is_some_and(|w| w.eq_ignore_ascii_case("host")) {
                for alias in words.take(16) {
                    if alias.starts_with('#') {
                        break;
                    }
                    if alias.len() <= 60
                        && alias
                            .bytes()
                            .all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b))
                    {
                        fields.insert(alias);
                    }
                }
            }
        }
    }
    let label = if kind == "env" {
        "环境变量名"
    } else {
        "SSH 主机别名"
    };
    format!(
        "{label}（仅名称，已隐藏配置值）\n{}",
        fields.into_iter().collect::<Vec<_>>().join("\n")
    )
}
pub fn contains_key(text: &str) -> bool {
    text.contains("PRIVATE KEY-----") || text.starts_with("PuTTY-User-Key-File-")
}
