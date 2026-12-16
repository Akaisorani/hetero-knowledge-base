"""Exclusion-only rules for catalog and Git helpers. See core scan_policy.rs."""

from fnmatch import fnmatchcase
from pathlib import PurePosixPath

NEVER = set(
    """.git .hg .svn .idea .vs .venv .tox .cache .pytest_cache .ruff_cache .mypy_cache .gradle
.next .nuxt .turbo .local .pnpm-store .yarn .npm .cargo .rustup .trash .terraform .aws .kube .ssh
.gnupg .docker .azure .password-store .config .mozilla .git-credentials .netrc .npmrc .pypirc
.bash_history .zsh_history dist build coverage __pycache__ appdata auth.json known_hosts authorized_keys
private_key passwords.txt kubeconfig target node_modules venv credentials $recycle.bin""".split()
)
NEVER.add("system volume information")
NEVER.update(
    """.gitconfig .pki .vault .keyrings .aws-credentials .auth.json .security
.bash_sessions .zsh_sessions .python_history .mysql_history .psql_history""".split()
)
SECRET_NAMES = (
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
)
SECRET_PREFIXES = tuple(
    name + suffix for name in SECRET_NAMES for suffix in (".", "-", "_")
)
SECURE = (
    ".env",
    "id_rsa",
    "id_ed25519",
    "id_dsa",
    "id_ecdsa",
    "credentials.",
    "secret.",
    "secrets.",
    "token.",
    "tokens.",
    "api_key.",
    "apikey.",
)
EXT = (
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".ppk",
    ".p8",
    ".jks",
    ".gpg",
    ".asc",
    ".ovpn",
    ".tfstate",
    ".kdbx",
    ".keystore",
    ".kb-engines.json",
    ".bak",
    ".swp",
    ".tmp",
)


def protect_root(root):
    parts = [s.casefold() for s in root.parts]
    if any(
        s
        in (
            ".git",
            ".ssh",
            ".aws",
            ".gnupg",
            ".docker",
            ".kube",
            ".azure",
            ".password-store",
            ".codex",
            ".pki",
            ".vault",
            ".keyrings",
        )
        for s in parts
    ):
        raise ValueError("此位置仅允许普通目录扫描中的安全字段，不能建立扩展快照。")


class Rules:
    def __init__(self, raw=""):
        self.rules = []
        if not isinstance(raw, str) or len(raw.encode()) > 8192:
            raise ValueError("排除规则最多 8192 字节。")
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            body = line.rstrip("/").lower()
            parts = body.removeprefix("/").split("/")
            if (
                len(self.rules) >= 128
                or len(line.encode()) > 512
                or line.startswith("!")
                or any(c in line for c in "[]\\\0")
                or any(p in ("", ".", "..") or "**" in p and p != "**" for p in parts)
            ):
                raise ValueError("无效排除规则。支持 /、*、?、** 和 # 注释。")
            self.rules.append(("/" in body, parts))

    def excluded(self, name, tree=False):
        parts = PurePosixPath(name.replace("\\", "/").lower()).parts
        # The walker checks each ancestor before descending. Git passes whole paths.
        if not parts or ".." in parts:
            return True
        for part in parts if tree else [parts[-1]]:
            bare = part.lstrip(".")
            if bare in SECRET_NAMES or bare.startswith(SECRET_PREFIXES):
                return True
            if (
                part in NEVER
                or part == ".codex"
                or part.startswith(SECURE)
                or part.endswith(EXT)
            ):
                return True
        for rooted, pattern in self.rules:
            if not rooted:
                if any(
                    fnmatchcase(c, pattern[0]) for c in (parts if tree else parts[-1:])
                ):
                    return True
                continue
            positions = {0}
            for idx, word in enumerate(pattern):
                if not positions:
                    break
                if word == "**":
                    positions = (
                        set(range(min(positions) + 1, len(parts) + 1))
                        if idx == len(pattern) - 1
                        else set(range(min(positions), len(parts) + 1))
                    )
                else:
                    positions = {
                        i + 1
                        for i in positions
                        if i < len(parts) and fnmatchcase(parts[i], word)
                    }
            if positions and (tree or len(parts) in positions):
                return True
        return False
