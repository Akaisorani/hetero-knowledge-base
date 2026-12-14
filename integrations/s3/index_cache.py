"""Cross-process byte-limited LRU for immutable index blocks, never originals."""

import hashlib
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path

OWNED = re.compile(r"[0-9a-f]{64}\.kb-block")


class IndexCache:
    def __init__(self, directory: Path, capacity: int):
        if capacity < 0:
            raise ValueError("negative cache size")
        self.root = directory
        self.capacity = capacity
        self.hits = self.evictions = self.repairs = 0
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.lock():
            self.trim(0)

    @contextmanager
    def lock(self):
        with (self.root / ".kb-cache.lock").open("a+b") as f:
            if os.name == "nt":
                import msvcrt

                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(f, fcntl.LOCK_EX)
            yield  # closing releases the lock, including on exceptions

    def trim(self, incoming):
        entries = []
        size = 0
        for file in self.root.iterdir():
            if (
                not OWNED.fullmatch(file.name)
                or file.is_symlink()
                or not file.is_file()
            ):
                continue
            stat = file.stat()
            entries.append((stat.st_mtime_ns, file, stat.st_size))
            size += stat.st_size
        for _, file, n in sorted(entries):
            if size + incoming <= self.capacity:
                break
            file.unlink()
            size -= n
            self.evictions += 1

    def read(self, key, fetch, max_bytes=8 * 1024**2):
        path = self.root / (key + ".kb-block")
        if not OWNED.fullmatch(path.name) or path.parent != self.root:
            raise ValueError("invalid cache key")
        with self.lock():
            if path.is_file() and not path.is_symlink():
                if path.stat().st_size <= min(self.capacity, max_bytes):
                    data = path.read_bytes()
                    if hashlib.sha256(data).hexdigest() == key:
                        path.touch()
                        self.hits += 1
                        return data
                path.unlink()
                self.repairs += 1
        data = fetch(key)
        if len(data) > min(self.capacity, max_bytes) or not self.capacity:
            return data
        with self.lock():
            if not path.exists() and not path.is_symlink():
                self.trim(len(data))
                with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as f:
                    staging = Path(f.name)
                    try:
                        f.write(data)
                        f.close()
                        staging.replace(path)
                    finally:
                        f.close()
                        staging.unlink(missing_ok=True)
        return data
