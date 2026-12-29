"""One local destination per center. The registry and origin exports stay in --home."""
from contextlib import closing, contextmanager
import hashlib
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import uuid

from federated_index import db
from hub import Problem, require, service_state

REPLICA = re.compile(r"fed-[0-9a-f]{40}\.(sqlite|engines)")
MARKER = ".hkb-replicas"


@contextmanager
def guard(home, moving=False):
    # Separate rollback-journal database: a service holds a shared lock for its
    # whole lifetime. CLI reads can coexist, relocation requires exclusivity.
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    base = home / "federation"
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(base / "maintenance.sqlite", timeout=0)) as lock:
        try:
            lock.execute("BEGIN EXCLUSIVE" if moving else "BEGIN")
            lock.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except sqlite3.OperationalError as exc:
            raise Problem("副本目录正在使用或迁移中，请先停止 kb-link serve 和存储维护任务") from exc
        if moving:
            require(not service_state(home), "请先停止 kb-link serve 再迁移副本")
        yield


def location(registry):
    with db(registry) as c:
        c.execute("CREATE TABLE IF NOT EXISTS replica_location(path TEXT, token TEXT)")
        row = c.execute("SELECT path,token FROM replica_location").fetchone()
    if not row:
        return registry.parent.resolve(), None
    path, token = Path(row[0]), row[1]
    check(path, token)
    return path, token


def check(path, token):
    if token:
        try:
            require(not path.is_symlink() and (path / MARKER).read_text("ascii") == token,
                    "联邦副本目录标记不匹配，请核对挂载位置")
        except (OSError, UnicodeError) as exc:
            raise Problem("无法访问联邦副本目录，请检查磁盘挂载和权限") from exc


def copy_verified(source, dest):
    with source.open("rb") as src, open(dest, "xb", opener=lambda p, flags: os.open(p, flags, 0o600)) as out:
        h = hashlib.sha256()
        for block in iter(lambda: src.read(1024 * 1024), b""):
            out.write(block)
            h.update(block)
        out.flush()
        os.fsync(out.fileno())
    with dest.open("rb") as stream:
        require(hashlib.file_digest(stream, "sha256").digest() == h.digest(), "副本复制校验失败")


def migrate(center, directory):
    """Caller holds guard(moving=True). Only remove owned files after registry commit."""
    source = center.replica_dir
    default = center.registry.parent.resolve()
    target = directory.expanduser()
    require(target.is_absolute() and not target.is_symlink(), "请指定副本专用的绝对目录，不能使用符号链接")
    target = target.resolve()
    if target == source:
        return dict(moved=0, bytes=0)
    require(target != target.parent and target != center.home.resolve()
            and not source.is_relative_to(target) and not target.is_relative_to(source),
            "副本目录不能是根目录、配置目录或与原目录嵌套")
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    if target != default:
        require(not any(target.iterdir()), "请指定一个空目录，避免覆盖其他文件")
    else:
        require(not any(REPLICA.fullmatch(p.name) or p.name.startswith("fed-") for p in target.iterdir()),
                "默认目录已存在副本文件，请先核对")
    entries = [p for p in source.iterdir() if REPLICA.fullmatch(p.name)]
    files = []
    databases = []
    for item in entries:
        require(not item.is_symlink(), "副本目录中存在符号链接")
        if item.suffix == ".sqlite":
            require(item.is_file(), "副本数据库类型异常")
            # Flush committed WAL pages before hashing; never copy a live WAL/SHM pair.
            with db(item, existing=True) as c:
                require(c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0,
                        "副本数据库仍被占用")
            databases.append(item)
            files.append(item)
        else:
            require(item.is_dir(), "副本索引目录类型异常")
            for p in item.rglob("*"):
                require(not p.is_symlink() and (p.is_file() or p.is_dir()), "副本索引中存在特殊文件")
                if p.is_file():
                    files.append(p)
    size = sum(p.stat().st_size for p in files)
    require(shutil.disk_usage(target).free >= size + 16 * 1024**2, "迁移目标磁盘可用空间不足")
    token = None if target == default else uuid.uuid4().hex
    installed = []
    with tempfile.TemporaryDirectory(prefix=".hkb-move-", dir=target) as scratch:
        stage = Path(scratch)
        for p in entries:
            if p.is_dir():
                (stage / p.name).mkdir(mode=0o700)
        for p in files:
            dest = stage / p.relative_to(source)
            dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            copy_verified(p, dest)
        for p in databases:
            with db(stage / p.name, True) as c:
                require(c.execute("PRAGMA quick_check").fetchone() == ("ok",), "副本数据库完整性检查失败")
        if token:
            with (stage / MARKER).open("x", encoding="ascii") as f:
                f.write(token)
                f.flush()
                os.fsync(f.fileno())
        try:
            for name in [p.name for p in entries] + ([MARKER] if token else []):
                final = target / name
                require(not final.exists() and not final.is_symlink(), "目标出现同名文件，已取消迁移")
                (stage / name).rename(final)
                installed.append(final)
            with db(center.registry) as c:
                c.execute("DELETE FROM replica_location")
                if token:
                    c.execute("INSERT INTO replica_location VALUES(?,?)", (str(target), token))
        except BaseException:
            for p in installed:
                p.rename(stage / p.name)
            raise
    center.replica_dir, center.replica_token = target, token
    leftovers = []
    for p in entries + ([source / MARKER] if source != default else []):
        try:
            if p.is_dir():
                shutil.rmtree(p)
            else:
                p.unlink()
                if p.suffix == ".sqlite":
                    for ext in ("-wal", "-shm"):
                        Path(str(p) + ext).unlink(missing_ok=True)
        except OSError:
            leftovers.append(str(p))
    return dict(moved=len(databases), bytes=size, cleanup_pending=leftovers)
