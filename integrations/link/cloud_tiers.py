"""Local encrypted memory queue. Only the serialized host worker touches this state."""

import logging
import shutil
import time

MIB = 1024**2
RESERVE = 4 * 1024 * MIB
PACK = 4 * MIB


class Tiers:
    def __init__(self, db, cloud):
        self.db = db
        self.cloud = cloud
        self.next_retry = 0
        self.failed = False
        db.executescript("""
        CREATE TABLE IF NOT EXISTS limits(
            id INTEGER PRIMARY KEY CHECK(id=1), memory_mib INTEGER, cache_mib INTEGER, used INTEGER);
        INSERT OR IGNORE INTO limits VALUES(1,4096,8192,0);
        CREATE TABLE IF NOT EXISTS hot(
            id INTEGER PRIMARY KEY, digest TEXT UNIQUE NOT NULL, data BLOB NOT NULL);
        CREATE INDEX IF NOT EXISTS record_blobs ON records(blob);
        CREATE TRIGGER IF NOT EXISTS hot_insert AFTER INSERT ON hot BEGIN
            UPDATE limits SET used=used+length(new.data) WHERE id=1;
        END;
        CREATE TRIGGER IF NOT EXISTS hot_remove AFTER DELETE ON hot BEGIN
            UPDATE limits SET used=used-length(old.data) WHERE id=1;
        END;
        """)

    def status(self):
        memory, cache, used = self.db.execute(
            "SELECT memory_mib,cache_mib,used FROM limits WHERE id=1"
        ).fetchone()
        return dict(
            memory_mib=memory,
            cache_mib=cache,
            local_bytes=used,
            free_bytes=shutil.disk_usage(self.cloud.root).free,
            archive_failed=self.failed,
            reserve_bytes=RESERVE,
        )

    def configure(self, memory, cache):
        if not all(type(v) is int and 0 <= v <= 65536 for v in (memory, cache)):
            raise ValueError("invalid local storage limits")
        self.db.execute(
            "UPDATE limits SET memory_mib=?,cache_mib=? WHERE id=1", (memory, cache)
        )
        self.next_retry = 0
        self.cloud.trim()

    def put(self, key, raw):
        # The caller commits the encrypted body, record and search index together.
        self.db.execute("INSERT INTO hot(digest,data) VALUES (?,?)", (key, raw))
        return "local:" + key

    def read(self, ref):
        if ref.startswith("local:"):
            return self.db.execute(
                "SELECT data FROM hot WHERE digest=?", (ref[6:],)
            ).fetchone()[0]
        key, *bounds = ref.split(":")
        raw = self.cloud.block(self.cloud.archive, key)
        if bounds:
            start, length = map(int, bounds)
            return raw[start : start + length]
        return raw  # Legacy one-record OSS object.

    def maintain(self):
        """Move at most one bounded batch per call, never drop pending writes on error."""
        if time.monotonic() < self.next_retry:
            return False
        info = self.status()
        pressure = info["free_bytes"] < RESERVE
        limit = info["memory_mib"] * MIB
        if not info["local_bytes"] or (not pressure and info["local_bytes"] <= limit):
            self.failed = False
            return False
        try:
            if pressure:
                self.cloud.trim(True)
                if (
                    shutil.disk_usage(self.cloud.root).free >= RESERVE
                    and info["local_bytes"] <= limit
                ):
                    return False
            # Oldest first. Hysteresis avoids a PUT for every subsequent note.
            target = min(
                PACK,
                info["local_bytes"]
                if pressure
                else max(1, info["local_bytes"] - int(limit * 0.85)),
            )
            payload, rows = bytearray(), []
            for key, raw in self.db.execute(
                "SELECT digest,data FROM hot ORDER BY id LIMIT 1024"
            ):
                if rows and len(payload) + len(raw) > PACK:
                    break
                rows.append((key, len(payload), len(raw)))
                payload.extend(raw)
                if len(payload) >= target:
                    break
            packed = self.cloud.archive_pack(bytes(payload))
            with self.db:
                for key, offset, size in rows:
                    changed = self.db.execute(
                        "UPDATE records SET blob=? WHERE blob=?",
                        (f"{packed}:{offset}:{size}", "local:" + key),
                    )
                    if changed.rowcount != 1:
                        raise ValueError("invalid local reference")
                    self.db.execute("DELETE FROM hot WHERE digest=?", (key,))
            self.failed = False
            self.db.execute("PRAGMA incremental_vacuum(1200)").fetchall()
            return True
        except Exception as exc:
            self.failed = True
            self.next_retry = time.monotonic() + 60
            logging.warning("Archive deferred: %s", type(exc).__name__)
            return False
