"""Portable, data-only index. Never open databases, model paths or SQL supplied by peers."""

import base64
import itertools
import os
from contextlib import nullcontext
from contextlib import closing, contextmanager, ExitStack
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import time

from hub import encode, require
from replica_features import Features, extra_state, validate

BLOCK = 384 * 1024


def digest(data):
    return sha256(data).hexdigest()


@contextmanager
def db(path, readonly=False, *, worker=False, existing=False):
    # Rust canonicalize returns Windows extended-length paths (\\?\D:\...).
    resolved = path.resolve()
    if str(resolved).startswith("\\\\?\\") and str(resolved)[5:7] == ":\\":
        resolved = Path(str(resolved)[4:])
    url = resolved.as_uri() + ("?mode=ro" if readonly else "?mode=rw" if existing else "")
    # Lance consumes the Arrow stream on a worker while the caller waits.
    with closing(sqlite3.connect(url, uri=True, timeout=10, check_same_thread=not worker)) as c, c:
        if readonly:
            c.execute("BEGIN")
        yield c


def terms(text):
    for word in re.findall(r"[a-z0-9_]+|[\u3400-\u9fff]+", text.lower()):
        if word.isascii():
            yield word
        elif len(word) == 1:
            yield word
        else:
            for i in range(1, len(word)):
                yield word[i - 1 : i + 1]


def catalogs(root):
    main = root / "catalog.db"
    yield main
    with db(main, True) as c:
        for (sid,) in c.execute("SELECT source_id FROM sources WHERE enabled AND kind='sharded'"):
            require(re.fullmatch(r"source-[a-f0-9-]{36}", sid))
            directory = root / "partitioned-sources" / sid
            if (directory / "inventory.db").exists():
                with db(directory / "inventory.db", True) as parts:
                    for (i,) in parts.execute(
                        "SELECT id FROM partitions WHERE generation IS NOT NULL AND files>0 ORDER BY id"
                    ):
                        yield directory / f"part-{i:06}" / "catalog.db"


def generation(c):
    row = c.execute("SELECT value FROM knowledge_state WHERE key='active_generation'").fetchone()
    return (
        int(row[0]) if row else 0,
        list(c.execute("SELECT source_id FROM sources WHERE enabled ORDER BY source_id")),
    )


def fingerprint(root):
    state = []
    for path in catalogs(root):
        with db(path, True) as c:
            state.append((str(path), path.stat().st_ino, generation(c), extra_state(path)))
    return digest(encode([3, state]))


def export(root):
    """Read only active, enabled objects. Never export the catalog or memory tables."""
    for path in catalogs(root):
        with db(path, True) as c, ExitStack() as stack:
            gen = generation(c)[0]
            features = Features(c, gen, path, stack, db)
            rows = c.execute(
                """SELECT f.file_id,f.path,f.content_hash,f.version,k.object_json
                FROM knowledge_objects k JOIN sources s USING(source_id)
                JOIN files f ON f.file_id=json_extract(k.object_json,'$.source.file_id') AND f.source_id=s.source_id
                WHERE k.generation=? AND s.enabled AND f.status='ready'
                ORDER BY f.file_id,k.object_id""",
                (gen,),
            )
            for fid, group in itertools.groupby(rows, lambda r: r[0]):
                items = []
                for _, name, sha, version, raw in group:
                    obj = json.loads(raw)
                    src = obj["source"]
                    require(src["version"] == version and src["file_hash"] == sha)
                    text = obj.get("text") or ""
                    attrs = features.item(obj)
                    items.append(
                        dict(
                            object_id=obj["id"],
                            file_name=Path(name).name,
                            kind=obj["kind"],
                            file_version=version,
                            excerpt=text or obj.get("title") or Path(name).name,
                            **{k: src.get(k) for k in ("page", "start_line", "end_line")},
                            **attrs,
                        )
                    )
                if items:
                    yield fid, name, sha, encode(items)


SCHEMA = """
CREATE TABLE IF NOT EXISTS state(stamp TEXT,updated INTEGER);
CREATE TABLE IF NOT EXISTS files(fid TEXT PRIMARY KEY, key TEXT UNIQUE, path TEXT, sha TEXT, size INTEGER);
CREATE TABLE IF NOT EXISTS refs(key TEXT, oid TEXT, rowid INTEGER PRIMARY KEY, value TEXT);
CREATE INDEX IF NOT EXISTS by_key ON refs(key);
CREATE INDEX IF NOT EXISTS by_oid ON refs(oid);
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(terms);
CREATE TABLE IF NOT EXISTS pending(fid TEXT PRIMARY KEY, key TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS blobs(key TEXT, offset INTEGER, data BLOB, PRIMARY KEY(key,offset));
CREATE TABLE IF NOT EXISTS ready(key TEXT PRIMARY KEY, sha TEXT, size INTEGER);
CREATE TABLE IF NOT EXISTS cold(key TEXT PRIMARY KEY, sha TEXT, size INTEGER, blocks TEXT, archived INTEGER);
CREATE TABLE IF NOT EXISTS heat(key TEXT PRIMARY KEY, accessed INTEGER);
"""


def add(c, key, payload):
    items = json.loads(payload)
    require(isinstance(items, list) and items)
    for item in items:
        oid = item["object_id"]
        require(
            re.fullmatch(r"[\w-]{1,160}", oid)
            and type(item["file_version"]) is int
            and item["file_version"] > 0
        )
        value = {
            k: item.get(k)
            for k in (
                "object_id",
                "file_name",
                "kind",
                "file_version",
                "excerpt",
                "page",
                "start_line",
                "end_line",
            )
        }
        value.update(validate(item))
        row = c.execute(
            "INSERT INTO refs(key,oid,value) VALUES(?,?,?)", (key, oid, encode(value).decode())
        ).lastrowid
        if value["kind"] not in ("file", "document"):
            tokens = " ".join(terms(value["file_name"] + " " + value["excerpt"]))
            c.execute("INSERT INTO words(rowid,terms) VALUES(?,?)", (row, tokens))


def sweep(c):
    c.execute(
        "DELETE FROM words WHERE rowid IN (SELECT rowid FROM refs WHERE key NOT IN (SELECT key FROM files))"
    )
    for table in ("refs", "blobs", "ready", "heat"):
        c.execute(f"DELETE FROM {table} WHERE key NOT IN (SELECT key FROM files)")


class Index:
    def __init__(self, path, *, existing=False):
        self.path = path
        self.verified = {}
        self.receiver = None
        with db(path, existing=existing) as c:
            if not c.execute("PRAGMA page_count").fetchone()[0]:
                c.execute("PRAGMA auto_vacuum=INCREMENTAL")
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)

    def status(self):
        with db(self.path, True) as c:
            return c.execute("SELECT stamp,updated FROM state").fetchone() or ("", 0)

    def refresh(self, root):
        stamp = fingerprint(root)
        if self.status()[0] == stamp:
            return stamp
        with db(self.path) as c:
            c.execute("DELETE FROM pending")
            for fid, path, sha, payload in export(root):
                key = digest(sha.encode() + payload)
                c.execute("INSERT INTO pending VALUES(?,?)", (fid, key))
                if not c.execute("SELECT 1 FROM files WHERE key=?", (key,)).fetchone():
                    add(c, key, payload)
                    # Cache large index payloads by block. Re-serializing the
                    # entire payload at each offset is quadratic in its size.
                    if len(payload) > BLOCK:
                        c.executemany(
                            "INSERT INTO blobs VALUES(?,?,?)",
                            ((key, i, payload[i : i + BLOCK]) for i in range(0, len(payload), BLOCK)),
                        )
                c.execute(
                    "INSERT OR REPLACE INTO files VALUES(?,?,?,?,?)", (fid, key, path, sha, len(payload))
                )
            require(fingerprint(root) == stamp)
            c.execute("DELETE FROM files WHERE fid NOT IN (SELECT fid FROM pending)")
            self.finish(c, stamp)
        return stamp

    @staticmethod
    def finish(c, stamp):
        c.execute("DELETE FROM state")
        c.execute("INSERT INTO state VALUES(?,?)", (stamp, int(time.time())))
        c.execute("DELETE FROM pending")
        sweep(c)

    def page(self, after):
        with db(self.path, True) as c:
            return list(
                c.execute("SELECT fid,key FROM files WHERE fid>? ORDER BY fid LIMIT 4096", (after,))
            )

    @contextmanager
    def receiving(self):
        # One serialized writer per transfer. Retain page cache between network
        # batches without holding a write transaction across a network await.
        with db(self.path, worker=True) as c:
            c.execute("PRAGMA cache_size=-98304")
            c.execute("PRAGMA wal_autocheckpoint=16384")
            self.receiver = c
            try:
                yield
            finally:
                self.receiver = None

    def stage(self, rows, first):
        with self.receiver or db(self.path) as c:
            if first:
                c.execute("DELETE FROM pending")
            for fid, key in rows:
                require(re.fullmatch(r"[\w-]{1,160}", fid) and re.fullmatch("[a-f0-9]{64}", key))
            c.executemany("INSERT INTO pending VALUES(?,?)", rows)
            return [
                key
                for _, key in rows
                if not c.execute("SELECT 1 FROM files WHERE key=?", (key,)).fetchone()
            ]

    def pending(self, after="", limit=-1):
        with db(self.path, True) as c:
            return list(
                c.execute(
                    """SELECT p.key, COALESCE((SELECT offset+length(data) FROM blobs b
                WHERE b.key=p.key ORDER BY offset DESC LIMIT 1),0) FROM pending p
                WHERE p.key>? AND key NOT IN (SELECT key FROM files) AND key NOT IN (SELECT key FROM ready)
                ORDER BY p.key LIMIT ?""",
                    (after, limit),
                )
            )

    def blocks(self, files):
        packets = []
        size = 0
        with db(self.path, True) as c:
            for key, offset in files[:512]:
                packet = self.block(key, offset, c)
                packets.append(packet)
                size += len(packet["data"])
                if size >= BLOCK or not packet["end"]:
                    break
        return packets

    def block(self, key, offset, connection=None):
        with db(self.path, True) if connection is None else nullcontext(connection) as c:
            path, sha, size = c.execute("SELECT path,sha,size FROM files WHERE key=?", (key,)).fetchone()
            require(type(offset) is int and offset >= 0 and offset % BLOCK == 0)
            packet = b""
            if offset < size and size > BLOCK:
                part = c.execute(
                    "SELECT data FROM blobs WHERE key=? AND offset=?", (key, offset)
                ).fetchone()
                if part:
                    packet = part[0]
            if offset < size and not packet:
                payload = (
                    "["
                    + ",".join(
                        r[0]
                        for r in c.execute("SELECT value FROM refs WHERE key=? ORDER BY rowid", (key,))
                    )
                    + "]"
                )
                packet = payload.encode()[offset : offset + BLOCK]
            with Path(path).open("rb") as f:

                def identity():
                    stat = os.fstat(f.fileno())
                    return (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)

                before = identity()
                if not offset or self.verified.get(key) != before:
                    check = sha256()
                    for piece in iter(lambda: f.read(1024 * 1024), b""):
                        check.update(piece)
                    require(check.hexdigest() == sha, "原件已变化，请重新索引")
                    require(identity() == before)
                    self.verified[key] = before
                total = size + f.seek(0, 2)
                require(offset < total)
                f.seek(max(0, offset - size))
                packet += f.read(BLOCK - len(packet))
                require(identity() == before)
                if offset + len(packet) == total:
                    self.verified.pop(key, None)
            return dict(
                data=base64.b64encode(packet).decode(),
                sha=sha,
                size=size,
                check=digest(packet),
                end=offset + len(packet) == total,
            )

    def accept_many(self, files, packets):
        require(0 < len(packets) <= min(512, len(files)))
        with self.receiver or db(self.path) as c:
            for i, packet in enumerate(packets):
                key, offset = files[i]
                size = self.accept(key, offset, packet, c)
                if size:
                    require(i == len(packets) - 1)
                    return i, (key, offset + size)
        return len(packets), None

    def accept(self, key, offset, packet, connection=None):
        raw = base64.b64decode(packet["data"], validate=True)
        require(0 < len(raw) <= BLOCK and digest(raw) == packet["check"])
        with db(self.path) if connection is None else nullcontext(connection) as c:
            c.execute("INSERT INTO blobs VALUES(?,?,?)", (key, offset, raw))
            if not packet["end"]:
                return len(raw)
            size = packet["size"]
            require(type(size) is int and 0 < size <= 256 * 1024 * 1024)
            original = sha256()
            payload = bytearray()
            for (part,) in c.execute("SELECT data FROM blobs WHERE key=? ORDER BY offset", (key,)):
                n = min(len(part), size - len(payload))
                payload.extend(part[:n])
                original.update(part[n:])
            sha = original.hexdigest()
            if sha == packet["sha"] and digest(sha.encode() + payload) == key:
                add(c, key, payload)
                c.execute("INSERT INTO ready VALUES(?,?,?)", (key, sha, size))
                c.execute("INSERT OR REPLACE INTO heat VALUES(?,?)", (key, int(time.time())))
                c.execute("DELETE FROM cold WHERE key=?", (key,))
                return 0
            c.execute("DELETE FROM blobs WHERE key=?", (key,))
            c.commit()
        raise ValueError("File changed during transfer")

    def commit(self, stamp):
        with db(self.path) as c:
            c.execute("DELETE FROM files WHERE key NOT IN (SELECT key FROM pending)")
            c.execute("""INSERT INTO files SELECT p.fid,p.key,NULL,r.sha,r.size FROM pending p
                JOIN ready r USING(key) WHERE p.key NOT IN (SELECT key FROM files)""")
            require(
                c.execute("SELECT count(*) FROM files").fetchone()
                == c.execute("SELECT count(*) FROM pending").fetchone()
            )
            self.finish(c, stamp)

    def partial(self):
        with db(self.path, True) as c:
            return bool(c.execute("SELECT 1 FROM pending JOIN ready USING(key) LIMIT 1").fetchone())

    def query(self, args, unchanged=False, delta=None, partial=False, connection=None):
        limit = args.get("limit", 10)
        require(type(limit) is int and 1 <= limit <= 100)
        if delta is not None and not delta:
            return []
        if (
            "object_id" not in args
            and not args.get("focus_object")
            and args.get("retrieval_mode", "lexical") != "lexical"
        ):
            from replica_engines import search

            return search(self, args, unchanged, delta, partial)
        with db(self.path, True) if connection is None else nullcontext(connection) as c:
            # A commit can finish while a live response is on the wire. The new
            # files table is complete once pending has been cleared.
            table = "files"
            if partial and not c.execute("SELECT 1 FROM state").fetchone():
                table = "(SELECT key FROM pending JOIN ready USING(key))"
            condition = (
                " AND f.key IN (SELECT key FROM pending)"
                if unchanged and c.execute("SELECT 1 FROM pending LIMIT 1").fetchone()
                else ""
            )
            if "object_id" in args or args.get("focus_object"):
                rows = c.execute(
                    f"SELECT r.value,f.key FROM refs r JOIN {table} f USING(key) WHERE oid=?" + condition,
                    (args.get("object_id", args.get("focus_object")),),
                )
            else:
                tokens = list(dict.fromkeys(terms(args["query"])))[:64]
                if not tokens:
                    return []
                expr = " OR ".join('"' + t + '"' for t in tokens)
                rows = c.execute(
                    f"""SELECT r.value,f.key FROM words JOIN refs r ON r.rowid=words.rowid
                    JOIN {table} f USING(key) WHERE words MATCH ?"""
                    + condition
                    + " ORDER BY rank",
                    (expr,),
                )
            hits = []
            for value, key in rows:
                if delta is not None and key not in delta:
                    continue
                item = json.loads(value)
                for private in ("e5", "model", "fixed", "naflex", "links"):
                    item.pop(private, None)
                if "object_id" in args and item["file_version"] != args["file_version"]:
                    continue
                item["excerpt"] = item["excerpt"][: 32000 if "object_id" in args else 1800]
                hits.append(item)
                if len(hits) >= limit:
                    break
            return hits
