"""Offline version and notice path for short-lived Linux commands."""
import json
import os
from pathlib import Path
import platform
import re
import sys
import tempfile
import time

VERSION = "1.8.10"


def require(ok):
    if not ok:
        raise ValueError("Invalid update")


def version(text):
    require(re.fullmatch(r"(0|[1-9]\d{0,5})(\.(0|[1-9]\d{0,5})){2}", text, re.ASCII))
    return tuple(map(int, text.split(".")))


def linux_kind():
    arch = platform.machine().lower()
    if arch in ("arm64", "aarch64"):
        return "linux-aarch64"
    require(arch in ("x86_64", "amd64"))
    return "linux"  # Preserve the manifest key used by existing x86_64 installations.


def bundle():
    root = Path(sys.argv[0]).resolve().parent
    return root, ("windows" if os.name == "nt" else
                  linux_kind() if (root / "bin/kb").is_file() else "client")


def _refresh_later(path):
    """Linux CLI only. Neither network timeouts nor an inherited pipe may delay exit."""
    import fcntl
    import subprocess

    # Coalesce concurrent invocations and back off after a failed check.
    with path.with_suffix(".attempt").open("a+") as stamp:
        fcntl.flock(stamp, fcntl.LOCK_EX | fcntl.LOCK_NB)
        stat = os.fstat(stamp.fileno())
        if stat.st_size and 0 <= time.time() - stat.st_mtime < 300:
            return
        launcher = Path(sys.argv[0]).resolve()
        cmd = [str(launcher)] if os.access(launcher, os.X_OK) else [sys.executable, str(launcher)]
        subprocess.Popen([*cmd, "update", "--refresh-notice"], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if stat.st_size:
            os.utime(stamp.fileno())
        else:
            stamp.write("1")


def notify(*, background=False):
    """Interactive commands read cached notices. The server and refresh helper check online."""
    try:
        _, kind = bundle()
        cache = Path.home() / ".cache/heterokb"
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = cache / ("check-" + kind + ".json")
        item = None
        if path.is_file():
            try:
                item = json.loads(path.read_bytes())
                version(item["version"])
            except (ValueError, KeyError, TypeError):
                item = None
        if item is None or not 0 <= time.time() - path.stat().st_mtime < 21600:
            if background:
                _refresh_later(path)
                return
            from updates import check
            item = check(kind, "auto")
            with tempfile.NamedTemporaryFile(dir=cache, delete=False) as tmp:
                tmp.write(json.dumps(item).encode())
            os.replace(tmp.name, path)
        if version(item["version"]) > version(VERSION):
            print("Hetero KB " + item["version"] + " 可用 / available: kb-link update", file=sys.stderr)
    except Exception:
        pass
