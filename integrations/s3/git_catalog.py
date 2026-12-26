"""Materialize only bounded Git history, never checkout, fetch or copy blobs."""

from pathlib import Path
import hashlib
import os
import re
import subprocess
import tempfile
import threading

from metadata_catalog import detached
from source_filters import Rules, protect_root


def executable():
    if os.name != "nt":
        return "git"
    for env, rel in [
        ("ProgramW6432", "Git"),
        ("ProgramFiles", "Git"),
        ("LOCALAPPDATA", "Programs/Git"),
    ]:
        if os.getenv(env):
            path = Path(os.environ[env]) / rel / "cmd/git.exe"
            if path.is_file():
                return str(path)
    raise ValueError("未找到 Git for Windows，请先安装 Git。")


def read(root, *args):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(
        GIT_NO_LAZY_FETCH="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_OPTIONAL_LOCKS="0",
        GIT_ALLOW_PROTOCOL="",
    )
    cmd = [
        executable(),
        "--no-pager",
        "--no-replace-objects",
        "-C",
        str(root),
        "-c",
        "core.fsmonitor=false",
        "-c",
        "log.showSignature=false",
        "-c",
        "core.hooksPath=" + os.devnull,
        *args,
    ]
    with subprocess.Popen(
        cmd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as child:
        timer = threading.Timer(15, child.kill)
        timer.start()
        try:
            data = child.stdout.read(8 * 1024**2 + 1)
            if len(data) > 8 * 1024**2:
                child.kill()
                raise ValueError("本次 Git 摘要超过 8 MiB，请减少提交数。")
            if child.wait():
                raise ValueError("无法读取本地 Git 记录，请确认仓库可用且已有提交。")
        finally:
            timer.cancel()
    return data.decode("utf8", "replace")


def safe(text):
    if re.search(
        r"(?i)://|@|password|secret|credential|passwd|token|api[._ -]?key|private key|(?:sk-|ghp_|AKIA|LTAI)[\w-]{10,}",
        text,
    ):
        return ""
    return " ".join(text.split())[:220]


def build(root, base, scope, limit=50, exclude="", titles=True):
    if type(limit) is not int or not 1 <= limit <= 250:
        raise ValueError("请选择 1 到 250 条提交。")
    rules = Rules(exclude)
    if not root.is_absolute() or detached(root.lstat()):
        raise ValueError("请选择本地 Git 仓库根目录。")
    root = root.resolve(strict=True)
    protect_root(root)
    meta = root / ".git"
    if not meta.is_dir() or detached(meta.lstat()):
        raise ValueError(
            "请选择含 .git 目录的独立仓库根目录。当前不支持链接工作树或裸仓库。"
        )
    base = base.resolve()
    if root.is_relative_to(base) or base.is_relative_to(root):
        raise ValueError("原件和 Git 快照目录不能重叠。")
    branch = safe(read(root, "rev-parse", "--abbrev-ref", "HEAD").strip()) or "未显示"
    head = read(root, "rev-parse", "--verify", "HEAD").strip()
    if not re.fullmatch("[0-9a-f]{40,64}", head):
        raise ValueError("无效的提交号。")
    remotes = [
        r
        for r in read(root, "remote").splitlines()
        if re.fullmatch(r"[\w.-]{1,64}", r) and safe(r)
    ][:12]
    fmt = "%x1e%H%x00%cI%x00%P%x00" + ("%s" if titles else "") + "%x00"
    data = read(
        root,
        "log",
        "--no-show-signature",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--diff-merges=first-parent",
        "--name-only",
        "-z",
        "--format=" + fmt,
        "-n",
        str(limit),
        head,
        "--",
    )
    if head != read(root, "rev-parse", "--verify", "HEAD").strip():
        raise ValueError("扫描期间仓库有新提交，请重试。")
    label = safe(root.name) or "项目"
    records = {
        "repository.txt": f"Git 仓库 {label}\n当前分支 {branch}\nHEAD {head}\n远端名称 {', '.join(remotes) or '无'}\n"
    }
    truncated = 0
    for block in data.split("\x1e")[1:]:
        fields = block.split("\0", 4)
        if len(fields) != 5 or not re.fullmatch("[0-9a-f]{40,64}", fields[0]):
            raise ValueError("提交中有无法解析的控制字符。")
        oid, date, parents, title, raw = fields
        paths = [s for s in raw.removeprefix("\0").removeprefix("\n").split("\0") if s]
        visible = [
            p for p in paths if p and safe(p) == p and not rules.excluded(p, tree=True)
        ]
        if paths and not visible:
            continue
        subject = safe(title) if titles and len(paths) == len(visible) else ""
        truncated += int(len(visible) > 64)
        # Keep the same visibility and path budget for the regression hints.
        # A path is not evidence that any check was actually run.
        changed = []
        for p in visible[:64]:
            test = re.search(r"(?:^|/)(?:tests?|regress|isolation|specs?|qa)(?:/|_)|[_.](?:spec|test)\.", p, re.I)
            changed.append(f"测试路径 {p}" if test else p)
        lines = [
            f"Git 提交 {oid[:12]} · {label}",
            subject or "未收录提交标题",
            f"提交号 {oid}",
            f"提交时间 {date}",
            "合并变更路径（相对第一父提交，最多 64 条）" if " " in parents else "变更路径（最多 64 条）",
            *changed,
        ]
        records[oid + ".txt"] = "\n".join(lines) + "\n"
    directory = base / (
        "git-"
        + hashlib.sha256(
            (os.path.normcase(str(root)) + "\0" + scope).encode()
        ).hexdigest()
    )
    directory.mkdir(parents=True, exist_ok=True)
    if detached(directory.lstat()) or directory.resolve().parent != base:
        raise ValueError("Git 快照位置异常。")
    prior = set()
    for item in directory.iterdir():
        if (
            not re.fullmatch(r"(repository|[0-9a-f]{40,64})\.txt", item.name)
            or detached(item.lstat())
            or not item.is_file()
        ):
            raise ValueError("Git 快照目录含非托管文件，已停止。")
        prior.add(item.name)
    reused = 0
    with tempfile.TemporaryDirectory(dir=base) as folder:
        for name, text in records.items():
            result = directory / name
            payload = text.encode()
            if (
                name in prior
                and result.stat().st_size == len(payload)
                and result.read_bytes() == payload
            ):
                reused += 1
                continue
            (Path(folder) / name).write_bytes(payload)
        for src in Path(folder).iterdir():
            src.replace(directory / src.name)
        for name in prior - records.keys():
            (directory / name).unlink()
    return dict(
        directory=str(directory),
        branch=branch,
        head=head,
        remotes=remotes,
        commits=len(records) - 1,
        reused=reused,
        truncated=truncated,
        resources={},
    )
