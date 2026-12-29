"""Bounded diagnostics exchanged between source and center, and admin-only progress."""
import errno
import json
import logging
import sqlite3
import time

from hub import Problem, encode

REASONS = {
    "changed": "原件已变化，请在来源端重新索引",
    "missing": "来源原件不存在，请核对文件并重新索引",
    "denied": "来源原件无法读取，请检查占用或读取权限",
    "source_io": "来源文件读取失败",
    "source_index": "来源索引导出失败，请检查索引和共享范围",
    "source_busy": "来源索引正在更新，稍后重试",
    "source_space": "来源端导出空间不足",
    "snapshot": "来源已切换索引版本，将重新获取清单",
    "superseded": "此文件已更新或移除，将核对最新索引",
    "remote": "来源未返回详细原因，请检查来源端日志或升级连接程序",
}


def safe_label(label):
    return "".join(ch for ch in str(label) if ch.isprintable())[:160]


class TransferIssue(Problem):
    def __init__(self, code, name=""):
        self.code = code if isinstance(code, str) and code in REASONS else "remote"
        self.name = safe_label(name) if isinstance(name, str) else ""
        super().__init__(REASONS[self.code] + (" · " + self.name if self.name else ""))


def source_error(exc):
    if isinstance(exc, TransferIssue):
        return exc.code
    if getattr(exc, "errno", None) == errno.ENOSPC or getattr(exc, "sqlite_errorname", "") == "SQLITE_FULL":
        return "source_space"
    if isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc):
        return "source_busy"
    return "source_index"


def explain(exc):
    if isinstance(exc, Problem):
        return safe_label(exc)
    if isinstance(exc, (EOFError, ConnectionError, TimeoutError)):
        return "传输连接中断或超时 · " + type(exc).__name__
    if isinstance(exc, sqlite3.Error):
        return "副本数据库 · " + safe_label(getattr(exc, "sqlite_errorname", str(exc)))
    if isinstance(exc, OSError):
        return safe_label(f"{type(exc).__name__} · {exc.strerror or exc.errno}")
    return "同步数据格式错误 · " + type(exc).__name__


def failure(previous, reason, stage):
    now = int(time.time())
    count = min(previous.get("failures", 0) + 1, 30)
    delay = min(300, 5 * 2 ** (count - 1))
    warn = (previous.get("error") != reason or previous.get("stage") != stage
            or now - previous.get("logged", 0) >= 300)
    return dict(stage=stage, error=reason, failures=count, retry_at=now + delay,
                logged=now if warn else previous["logged"]), warn


class Progress:
    def __init__(self, registry, db):
        self.registry = registry
        self.db = db
        self.flush_at = {}
        with db(registry) as c:
            c.execute("CREATE TABLE IF NOT EXISTS sync_progress(id TEXT PRIMARY KEY, data TEXT)")
            self.values = {key:json.loads(value) for key, value in c.execute("SELECT id,data FROM sync_progress")}

    def get(self, key):
        return self.values.get(key, {})

    def save(self, key, info, force=False):
        self.values[key] = dict(info)
        if not force and time.monotonic() < self.flush_at.get(key, 0):
            return
        self.flush_at[key] = time.monotonic() + 2
        try:
            with self.db(self.registry) as c:
                c.execute("INSERT OR REPLACE INTO sync_progress VALUES(?,?)", (key, encode(info).decode()))
        except sqlite3.Error as exc:
            # Losing a progress update cannot invalidate an already committed file.
            logging.warning("Cannot save sync progress for %s (%s)", key, type(exc).__name__)

    def forget(self, key, connection=None):
        self.flush_at.pop(key, None)
        if self.values.pop(key, None) is not None:
            if connection is not None:
                connection.execute("DELETE FROM sync_progress WHERE id=?", (key,))
            else:
                with self.db(self.registry) as c:
                    c.execute("DELETE FROM sync_progress WHERE id=?", (key,))

    def failed(self, key, name, previous, info, exc):
        details, warn = failure(previous, explain(exc), info["stage"])
        info.update(details)
        self.save(key, info, True)
        if warn:
            logging.warning("联邦同步未完成 库=%s ID=%s 阶段=%s 原因=%s 已校验=%s/%s "
                            "异常文件=%s 重试=%ss", safe_label(name), key, info["stage"], info["error"],
                            info.get("done", 0), info.get("total", "?"), info.get("blocked", 0),
                            max(0, info["retry_at"] - int(time.time())))
