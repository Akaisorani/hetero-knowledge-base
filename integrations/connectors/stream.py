"""A durable, coalescing IM inbox with independent receive and publication offsets.

Only the host writes the indexed directory. HTTP requests persist the latest
revision per message in a private SQLite database, including withdrawal markers.
The host serializes prepare -> ingest -> commit for each connector instance.
"""

from contextlib import closing, contextmanager, ExitStack
from hashlib import sha256
from http.server import HTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
from threading import Thread
import time

if __package__ and "." in __package__:
    from ..im import inbox
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        from im import inbox
    finally:
        sys.path.pop(0)


# Leave space for the envelope even if each edited message expands to the
# entire request limit. A slot never moves, so edits preserve HKB object IDs.
SEGMENT_SIZE = (inbox.MAX_EXPORT - 8192) // inbox.MAX_REQUEST
DEFAULT_QUEUE_LIMIT = 4096


def validate(config):
    """Validate a proposed source without looking up sender credentials."""
    port = config.get("port", 8181)
    limit = config.get("queue_limit", DEFAULT_QUEUE_LIMIT)
    if config.get("template") != "im.push":
        raise ValueError("expected im.push")
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("invalid IM listener port")
    if type(limit) is not int or not 1 <= limit <= 100_000:
        raise ValueError("invalid IM queue limit")
    senders = config.get("senders")
    if not isinstance(senders, list) or not senders:
        raise ValueError("configure at least one sender")
    ids, scopes, credentials = set(), set(), set()
    try:
        for sender in senders:
            if set(sender) != {"id", "token_env", "source", "conversations"}:
                raise ValueError("expected id, token_env, source and conversations")
            name = inbox.identifier(sender["id"])
            key = sender["token_env"]
            if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,127}", key):
                raise ValueError("expected a sender token environment variable name")
            if name in ids or key.upper() in credentials:
                raise ValueError("senders require distinct identities and credentials")
            ids.add(name)
            credentials.add(key.upper())
            if set(sender["source"]) != {"platform", "tenant_id", "account_id"}:
                raise ValueError("expected platform, tenant_id and account_id")
            source = inbox.source_key(sender["source"])
            if not isinstance(sender["conversations"], list) or not sender["conversations"]:
                raise ValueError("expected an explicit IM room allowlist")
            for item in sender["conversations"]:
                if set(item) - {"kind", "id", "title"}:
                    raise ValueError("unexpected conversation field")
                if "title" in item:
                    inbox.identifier(item["title"])
                scope = (source, inbox.room_key(item))
                if scope in scopes:
                    raise ValueError("duplicate IM room")
                scopes.add(scope)
    except (TypeError, KeyError, AttributeError):
        raise ValueError("invalid IM sender configuration") from None
    return config


def _binding(config):
    scopes = [(inbox.source_key(sender["source"]), inbox.room_key(room))
              for sender in validate(config)["senders"] for room in sender["conversations"]]
    return sha256(inbox.encode(sorted(scopes))).hexdigest()


@contextmanager
def _database(directory, config=None, *, threaded=False):
    directory = Path(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(directory / "stream.sqlite3", check_same_thread=not threaded)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS offsets (
                id INTEGER PRIMARY KEY CHECK(id=1), binding TEXT NOT NULL,
                received INTEGER NOT NULL DEFAULT 0,
                prepared INTEGER NOT NULL DEFAULT 0,
                published INTEGER NOT NULL DEFAULT 0,
                last_publish_ms INTEGER
            );
            CREATE TABLE IF NOT EXISTS heads (
                room BLOB NOT NULL, message TEXT NOT NULL, slot INTEGER NOT NULL,
                seq INTEGER NOT NULL UNIQUE, title TEXT NOT NULL,
                body BLOB NOT NULL, accepted REAL NOT NULL,
                PRIMARY KEY(room, message), UNIQUE(room, slot)
            );
            CREATE TABLE IF NOT EXISTS segments (
                room BLOB NOT NULL, segment INTEGER NOT NULL, seq INTEGER NOT NULL,
                checksum BLOB,
                PRIMARY KEY(room, segment)
            );
        """)
        if config is not None:
            binding = _binding(config)
            with db:
                db.execute("INSERT OR IGNORE INTO offsets(id,binding) VALUES (1,?)", (binding,))
                if db.execute("SELECT binding FROM offsets").fetchone()[0] != binding:
                    raise ValueError("changed IM account or room scope requires a new instance")
        yield db


def _receive(db, limit, source, room, title, change):
    identifier = inbox.encode((source, room))
    key = change["message_id"]
    body = inbox.encode(change)
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT slot,body FROM heads WHERE room=? AND message=?",
                         (identifier, key)).fetchone()
        if row:
            slot, old = row
            previous = json.loads(old)
            if previous["revision"] > change["revision"]:
                return "stale"
            if previous["revision"] == change["revision"]:
                if old == body:
                    return "duplicate"
                raise inbox.Rejected(409, "revision_conflict")
            if previous["op"] == "withdraw" and change["op"] != "withdraw":
                raise inbox.Rejected(409, "message_withdrawn")
        else:
            slot = db.execute("SELECT COALESCE(MAX(slot)+1,0) FROM heads WHERE room=?",
                              (identifier,)).fetchone()[0]
        received, published = db.execute("SELECT received,published FROM offsets").fetchone()
        if received - published >= limit:
            raise inbox.Rejected(503, "queue_full")
        db.execute("INSERT OR REPLACE INTO heads VALUES (?,?,?,?,?,?,?)",
                   (identifier, key, slot, received + 1, title, body, time.time()))
        db.execute("INSERT OR REPLACE INTO segments(room,segment,seq) VALUES (?,?,?)",
                   (identifier, slot // SEGMENT_SIZE, received + 1))
        db.execute("UPDATE offsets SET received=received+1")
    return "stored"


class _Handler(inbox.Inbox):
    def store(self, *args):
        try:
            return _receive(self.server.db, self.server.limit, *args)
        except sqlite3.Error:
            raise inbox.Rejected(503, "unable_to_queue") from None


class _Listener:
    def __init__(self, directory, config):
        validate(config)
        grants = inbox.sender_grants(config["senders"])
        with ExitStack() as stack:
            db = stack.enter_context(_database(directory, config, threaded=True))
            server = stack.enter_context(HTTPServer(("127.0.0.1", config.get("port", 8181)), _Handler))
            server.grants = grants
            server.db = db  # used only by the single serve_forever thread
            server.limit = config.get("queue_limit", DEFAULT_QUEUE_LIMIT)
            self.url = f"http://127.0.0.1:{server.server_port}{inbox.ENDPOINT}"
            thread = Thread(target=server.serve_forever, args=(0.1,), daemon=True)
            thread.start()
            stack.callback(thread.join)
            stack.callback(server.shutdown)
            self._resources = stack.pop_all()

    def close(self):
        self._resources.close()


def listen(state_dir, config):
    """Start a loopback listener. Keep it open while the host drains the queue."""
    return _Listener(state_dir, config)


def status(state_dir):
    # Listing can race with the first listener start. Never create a database
    # or try to switch its journal mode from a concurrent status request.
    path = Path(state_dir) / "stream.sqlite3"
    row = None
    if path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='offsets'").fetchone():
                row = db.execute("SELECT received,published,last_publish_ms FROM offsets").fetchone()
    received, published, latency = row or (0, 0, None)
    return dict(received=received, published=published, pending=received - published,
                last_publish_ms=latency)


def _export(db, room, segment):
    (platform, tenant, account), (kind, conv) = json.loads(room)
    # HKB rejects two overlapping exports for one logical conversation.
    # Keep the native conversation name and assign later parts their own IDs.
    conv_id = f"{kind}-{conv}"
    if segment:
        conv_id = f"segment:{segment}:{conv_id}"
    messages = []
    rows = db.execute("SELECT title,body FROM heads WHERE room=? AND slot>=? AND slot<? ORDER BY slot",
                      (room, segment * SEGMENT_SIZE, (segment + 1) * SEGMENT_SIZE))
    for title, raw in rows:
        change = json.loads(raw)
        if change.pop("op") == "withdraw":
            continue
        del change["event_id"]
        change["edited_at"] = change.pop("event_at")
        messages.append(change)
    data = inbox.encode({
        "provider": platform, "tenant_id": f"im-stream-v1:{tenant}", "account_id": account,
        "conversations": [{"conv_id": conv_id, "kind": kind, "title": title, "messages": messages}],
    })
    if len(data) > inbox.MAX_EXPORT:
        raise ValueError("IM segment exceeds export limit")
    return data


def prepare(state_dir, root, config, *, previous=None):
    """Materialize a consistent batch. Re-run after any interrupted ingest."""
    root = Path(root).resolve()
    if Path(state_dir).resolve().is_relative_to(root):
        raise ValueError("keep the IM queue outside the indexed directory")
    root.mkdir(parents=True, exist_ok=True)
    with _database(state_dir, config) as db:
        with db:
            # WAL snapshot. Pushes received during this read belong to the next batch.
            db.execute("BEGIN")
            watermark, published = db.execute("SELECT received,published FROM offsets").fetchone()
            existing = set()
            for path in root.iterdir():
                if path.name.startswith(".im-tmp-") and path.suffix == ".tmp":
                    path.unlink()
                else:
                    existing.add(path.name)
            writes = []
            for room, segment, seq, checksum in db.execute("SELECT room,segment,seq,checksum FROM segments"):
                name = f"im-{sha256(room).hexdigest()}-{segment}.json"
                path = root / name
                old = Path(previous) / name if previous is not None else path
                if seq > published or not old.exists():
                    data = _export(db, room, segment)
                    inbox.publish(path, data)
                    writes.append((sha256(data).digest(), room, segment, seq))
                else:
                    if (old.is_symlink() or not old.is_file() or old.stat().st_size > inbox.MAX_EXPORT
                            or sha256(old.read_bytes()).digest() != checksum):
                        raise ValueError("IM export changed outside host; rebuild required")
                    if old != path:
                        try:
                            os.link(old, path)
                        except OSError:
                            shutil.copy2(old, path)
                existing.discard(name)
            if existing:
                raise ValueError("unexpected file in managed IM directory")
        if not writes and watermark == published:
            return None
        with db:
            db.executemany("UPDATE segments SET checksum=? WHERE room=? AND segment=? AND seq=?", writes)
            db.execute("UPDATE offsets SET prepared=?", (watermark,))
        return watermark


def commit(state_dir, watermark):
    """Only acknowledge a batch after HKB has published its index generation."""
    with _database(state_dir) as db, db:
        db.execute("BEGIN IMMEDIATE")
        prepared, published = db.execute("SELECT prepared,published FROM offsets").fetchone()
        if watermark == published:
            return
        if watermark != prepared or watermark < published:
            raise ValueError("unexpected IM publication watermark")
        first = db.execute("SELECT MIN(accepted) FROM heads WHERE seq>? AND seq<=?",
                           (published, watermark)).fetchone()[0]
        latency = max(0, round((time.time() - first) * 1000)) if first else None
        db.execute("UPDATE offsets SET published=?, last_publish_ms=?", (watermark, latency))
