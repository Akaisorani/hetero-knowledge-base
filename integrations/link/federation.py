"""Single-hop federation on the authenticated kb-link transport."""

import asyncio
import logging
import os
import sqlite3
import json
from pathlib import Path
import re
import time
import uuid

from federated_index import Index, db, digest, terms
from hub import Hub, Problem, encode, require
from link import offload

PATH = "/v1/federation"
RELATIONS = {"cite", "supplement", "correct", "verify", "conflict", "supersede"}


def state(home):
    return home / "mcp-server/access/devices.sqlite3"


def grants(home, token):
    """Only active enrollment grants, never invitations, API pairing or anonymous calls."""
    require(isinstance(token, str) and len(token) == 64)
    with db(state(home), True) as c:
        row = c.execute(
            """SELECT d.id,e.share,e.principal,m.name,d.can_write,h.identity
            FROM devices d JOIN enrollments e ON d.id=e.device
            JOIN members m ON e.principal=m.principal CROSS JOIN hosts h
            WHERE d.active=1 AND d.digest=?""",
            (digest(token.encode()),),
        ).fetchone()
        require(row)
        return row


def shares(home):
    with db(state(home), True) as c:
        return dict(
            (sid, (name, Path(path))) for sid, name, path in c.execute("SELECT id,label,root FROM shares")
        )


def folder(home):
    p = home / "federation"
    p.mkdir(mode=0o700, exist_ok=True)
    return p


def note_db(home):
    return folder(home) / "contributions.sqlite"


def contribute(home, scope, author, args):
    title, text = args["title"].strip(), args["text"].strip()
    require(0 < len(title) <= 200 and 0 < len(text) <= 12000)
    rel = args["relation"]
    require(rel in RELATIONS)
    target = args["target"]
    require(re.fullmatch(r"fed-[a-f0-9]{40}", target))
    oid, version = args["object_id"], args["file_version"]
    require(re.fullmatch(r"[\w-]{1,160}", oid) and type(version) is int and version > 0)
    rid = "memory:link-" + str(uuid.UUID(args["request_id"]))
    value = dict(
        title=title,
        text=text,
        author=author,
        relation=rel,
        reference=dict(workspace_id=target, object_id=oid, file_version=version),
        object_id=rid,
        file_version=1,
        visibility="private" if scope.startswith("private:") else "project",
    )
    with db(note_db(home)) as c:
        c.execute("""CREATE TABLE IF NOT EXISTS notes(scope TEXT,id TEXT,target TEXT,oid TEXT,version INTEGER,
            created INTEGER,value TEXT,PRIMARY KEY(scope,id))""")
        c.execute("CREATE INDEX IF NOT EXISTS target ON notes(scope,target,oid,version)")
        data = encode(value).decode()
        c.execute(
            "INSERT OR IGNORE INTO notes VALUES(?,?,?,?,?,?,?)",
            (scope, rid, target, oid, version, int(time.time()), data),
        )
        require(
            c.execute("SELECT value FROM notes WHERE scope=? AND id=?", (scope, rid)).fetchone()
            == (data,)
        )
    return dict(object_id=rid, revision=1)


def notes(home, scope, args):
    if not note_db(home).exists():
        return []
    with db(note_db(home), True) as c:
        params = [scope]
        sql = "SELECT created,value FROM notes WHERE scope=?"
        if "object_id" in args:
            require(args["file_version"] == 1)
            sql += " AND id=?"
            params.append(args["object_id"])
        elif "refs" in args:
            require(0 < len(args["refs"]) <= 64)
            sql += " AND (target,oid,version) IN (" + ",".join("(?,?,?)" for _ in args["refs"]) + ")"
            for ref in args["refs"]:
                require(len(ref) == 3)
                params.extend(ref)
        else:
            words = list(dict.fromkeys(terms(args["query"])))[:24]
            if not words:
                return []
            sql += (
                " AND ("
                + " OR ".join(
                    "instr(lower(json_extract(value,'$.title')||' '||json_extract(value,'$.text')),?)"
                    for _ in words
                )
                + ")"
            )
            params.extend(words)
        return [
            dict(json.loads(v), created=t)
            for t, v in c.execute(sql + " ORDER BY created DESC LIMIT 30", params)
        ]


class Origin:
    """B only accepts operations against locally offered handles, never paths or generic MCP."""

    def __init__(self, home, host):
        self.home = home
        self.host = host
        self.indexes = {}
        self.delta = {}

    def offered(self):
        h = Hub(self.home, self.home)
        require(self.host in h.data.get("provide", {}))
        options = h.data.get("publication", {})
        return {
            sid: (name, root, options.get(sid, {})) for sid, (name, root) in shares(self.home).items()
        }

    def handle(self, request):
        action = request["op"]
        entries = self.offered()
        if action == "list":
            self.delta.clear()
            out = []
            for sid, (name, root, opt) in entries.items():
                mode = opt.get("sync", "on")
                row = dict(sid=sid, name=name, mode=mode, write=opt.get("write", False))
                try:
                    require(
                        root.resolve(strict=True) == root
                        and (root / ".knowledge-workspace").read_bytes()
                        == b"hetero-knowledge-base/workspace-v1\n"
                    )
                    if sid not in self.indexes:
                        self.indexes[sid] = Index(
                            folder(self.home) / ("export-" + digest(sid.encode()) + ".sqlite")
                        )
                    row["stamp"] = self.indexes[sid].refresh(root)
                except (Problem, OSError, ValueError, sqlite3.Error):
                    logging.warning("Cannot export shared library %s", sid)
                    row["stamp"] = None
                out.append(row)
            with db(state(self.home), True) as c:
                return c.execute("SELECT identity FROM hosts").fetchone()[0], out
        sid = request["sid"]
        _, _, opt = entries[sid]
        idx = self.indexes[sid]
        require(idx.status()[0] == request["stamp"])
        if action in ("manifest", "blocks", "delta"):
            require(opt.get("sync", "on") == "on")
            if action == "manifest":
                if not request["after"]:
                    self.delta[sid] = set()
                return idx.page(request["after"])
            if action == "delta":
                self.delta[sid].update(request["keys"])
                return True
            return idx.blocks(request["files"])
        if action == "query":
            return idx.query(request["args"], delta=self.delta[sid] if request.get("delta") else None)
        if action == "contribute":
            require(opt.get("write") is True)
            return contribute(self.home, sid, "联邦 · " + request["author"], request["args"])
        if action == "notes":
            return notes(self.home, sid, request["args"])
        raise Problem("不支持此操作")


async def offer(home, host, source):
    from network import Session, options
    from link import connect, negotiate, Relay, Direct

    origin = Origin(home, host)
    cfg = Session(source["url"]).cfg
    with await offload(connect, cfg, None, False) as sock:
        pipe = await negotiate(Relay(sock), options(), False)
        try:
            await pipe.send(dict(path=PATH, method="ATTACH", token=source["token"], host=host))
            while True:
                job = await pipe.recv()
                try:
                    # Building the portable index for a large first scan can
                    # exceed the relay idle limit. Keep this dedicated channel
                    # alive without replaying a write.
                    work = asyncio.create_task(offload(origin.handle, job))
                    try:
                        while not (await asyncio.wait({work}, timeout=10))[0]:
                            await pipe.send(dict(busy=True))
                        value = work.result()
                    finally:
                        work.cancel()
                    await pipe.send(dict(result=value))
                except (KeyError, ValueError, OSError, Problem, sqlite3.Error):
                    await pipe.send(dict(error=True))
        finally:
            if isinstance(pipe, Direct):
                await pipe.close()


async def maintain(home):
    running = {}
    try:
        while True:
            hub = Hub(home, home)
            targets = hub.data.get("provide", {})
            for key, task in list(running.items()):
                if key not in targets.items() or task.done():
                    task.cancel()
                    (result,) = await asyncio.gather(task, return_exceptions=True)
                    if isinstance(result, Exception) and not isinstance(result, EOFError):
                        logging.warning("Federation disconnected (%s)", type(result).__name__)
                    del running[key]
            for host, device in targets.items():
                src = hub.sources.get(device)
                if src and src["host_id"] == host and (host, device) not in running:
                    running[host, device] = asyncio.create_task(offer(home, host, src))
            await asyncio.sleep(2)
    finally:
        for task in running.values():
            task.cancel()
        await asyncio.gather(*running.values(), return_exceptions=True)


class Peer:
    def __init__(self, pipe):
        self.pipe = pipe
        self.lock = asyncio.Lock()
        self.live = {}
        self.failed = False
        self.withdrawn = set()

    async def call(self, op, **args):
        async with self.lock:
            require(not self.failed)
            try:
                await self.pipe.send(dict(op=op, **args))
                while True:
                    reply = await asyncio.wait_for(self.pipe.recv(), 30)
                    if reply.get("busy") is not True:
                        break
            except BaseException:
                self.failed = True
                raise
            require("result" in reply)
            return reply["result"]


class Center:
    def __init__(self, home):
        self.home = home
        self.root = folder(home)
        self.registry = self.root / "directory.sqlite"
        self.peers = {}
        self.relay_rate = max(0, int(os.environ.get("HKB_RELAY_SYNC_KIB", "0"))) * 1024
        self.relay_next = 0.0
        with db(self.registry) as c:
            c.execute("""CREATE TABLE IF NOT EXISTS libraries(
                id TEXT PRIMARY KEY, device TEXT, sid TEXT,name TEXT,mode TEXT,writable INTEGER)""")

    def path(self, key):
        require(re.fullmatch("fed-[a-f0-9]{40}", key))
        return self.root / (key + ".sqlite")

    def purge(self, key):
        from replica_engines import purge

        p = self.path(key)
        purge(p)
        for suffix in ("", "-shm", "-wal"):
            Path(str(p) + suffix).unlink(missing_ok=True)

    def remove(self, device, keep=()):
        with db(self.registry) as c:
            for (key,) in c.execute("SELECT id FROM libraries WHERE device=?", (device,)).fetchall():
                if key not in keep:
                    c.execute("DELETE FROM libraries WHERE id=?", (key,))
                    self.purge(key)

    def drop(self, device, sid=None):
        peer = self.peers.get(device)
        if peer:
            if sid is None:
                peer.failed = True
            else:
                peer.withdrawn.add(sid)
        with db(self.registry) as c:
            for key, source in c.execute(
                "SELECT id,sid FROM libraries WHERE device=?", (device,)
            ).fetchall():
                if sid is None or source == sid:
                    if peer:
                        peer.live.pop(key, None)
                    c.execute("DELETE FROM libraries WHERE id=?", (key,))
                    self.purge(key)

    def catalog(self):
        with db(self.registry, True) as c, db(state(self.home), True) as auth:
            items = []
            for key, device, sid, name, mode, write in c.execute("SELECT * FROM libraries"):
                if not auth.execute(
                    "SELECT 1 FROM devices WHERE id=? AND active=1", (device,)
                ).fetchone():
                    continue
                peer = self.peers.get(device)
                live = peer.live.get(key) if peer else None
                idx = Index(self.path(key)) if self.path(key).exists() else None
                stamp, updated = idx.status() if idx else ("", 0)
                status = (
                    "offline"
                    if not live
                    else "live"
                    if mode == "off"
                    else "paused"
                    if mode == "paused"
                    else "synced"
                    if stamp == live["stamp"]
                    else "syncing"
                )
                if not live and not stamp and idx and idx.partial():
                    status = "partial"
                items.append(
                    dict(
                        workspace_id=key,
                        name=name,
                        write=bool(write),
                        sync=mode,
                        status=status,
                        updated=updated,
                    )
                )
            return items

    async def sync(self, peer, key, ref):
        idx = Index(self.path(key))
        if idx.status()[0] == ref["stamp"]:
            return
        with idx.receiving():
            await self.receive(peer, key, ref, idx)

    async def transfer(self, peer, op, **args):
        """Pace bulk relay traffic without holding the peer lock during sleep."""
        from link import Relay

        value = await peer.call(op, **args)
        if self.relay_rate and isinstance(peer.pipe, Relay):
            now = time.monotonic()
            cost = len(encode(value)) + len(encode(args)) + 128
            self.relay_next = max(self.relay_next, now) + cost / self.relay_rate
            await asyncio.sleep(self.relay_next - now)
        return value

    async def receive(self, peer, key, ref, idx):
        after = ""
        while True:
            page = await self.transfer(peer, "manifest", after=after, **ref)
            missing = await offload(idx.stage, page, not after)
            await self.transfer(peer, "delta", keys=missing, **ref)
            if not page:
                break
            require(page[-1][0] > after)
            after = page[-1][0]
        peer.live[key]["delta"] = True
        after = ""
        while pending := await offload(idx.pending, after, 1024):
            after = pending[-1][0]
            cursor = 0
            while cursor < len(pending):
                self.library(key)
                batch = pending[cursor : cursor + 512]
                packets = await self.transfer(peer, "blocks", files=batch, **ref)
                require(key in peer.live)
                count, resume = await offload(idx.accept_many, batch, packets)
                cursor += count
                if resume:
                    pending[cursor] = resume
        self.library(key)
        require(key in peer.live)
        await offload(idx.commit, ref["stamp"])
        peer.live[key].pop("delta", None)

    async def attach(self, pipe, msg):
        token = msg["token"]
        device, workspace, principal, author, _, host = grants(self.home, token)
        require(host == msg["host"] and not workspace.startswith("private:") and device not in self.peers)
        peer = self.peers[device] = Peer(pipe)
        try:
            while True:
                grants(self.home, token)
                origin, listing = await peer.call("list")
                require(str(uuid.UUID(origin)) == origin and origin != host and not peer.failed)
                keep = {}
                for row in listing:
                    sid, mode = row["sid"], row["mode"]
                    require(re.fullmatch(r"[\w-]{1,160}", sid) and mode in ("on", "paused", "off"))
                    require(0 < len(row["name"]) <= 160 and row["name"].isprintable())
                    if sid in peer.withdrawn:
                        continue
                    key = "fed-" + digest(encode([host, principal, origin, sid]))[:40]
                    with db(self.registry, True) as c:
                        existing = c.execute("SELECT device FROM libraries WHERE id=?", (key,)).fetchone()
                        require(not existing or existing[0] == device or existing[0] not in self.peers)
                    keep[key] = row
                    if mode == "off":
                        self.purge(key)
                    with db(self.registry) as c:
                        c.execute(
                            "INSERT OR REPLACE INTO libraries VALUES(?,?,?,?,?,?)",
                            (key, device, sid, author + " · " + row["name"], mode, bool(row["write"])),
                        )
                self.remove(device, keep)
                peer.live = {
                    k: dict(sid=v["sid"], stamp=v["stamp"]) for k, v in keep.items() if v["stamp"]
                }
                for key, ref in list(peer.live.items()):
                    if keep[key]["mode"] == "on":
                        try:
                            await self.sync(peer, key, ref.copy())
                        except (OSError, ValueError, Problem, sqlite3.Error, KeyError):
                            logging.warning("Transfer incomplete for %s", key)
                            if peer.failed:
                                raise
                peer.withdrawn.clear()
                await asyncio.sleep(2)
        finally:
            self.peers.pop(device, None)

    def library(self, key):
        with db(self.registry, True) as c:
            row = c.execute("SELECT device,writable FROM libraries WHERE id=?", (key,)).fetchone()
            require(row)
            with db(state(self.home), True) as auth:
                require(
                    auth.execute("SELECT 1 FROM devices WHERE id=? AND active=1", (row[0],)).fetchone()
                )
            peer = self.peers.get(row[0])
            return peer, peer.live.get(key) if peer else None, row[1]

    async def query(self, key, args):
        peer, ref, _ = self.library(key)
        idx = Index(self.path(key)) if self.path(key).exists() else None
        stamp = idx.status()[0] if idx else ""
        if not ref and not stamp and idx and idx.partial():
            return await offload(idx.query, args, False, None, True)
        if not ref or stamp == ref["stamp"]:
            require(stamp)
            return await offload(idx.query, args)
        delta = ref.get("delta", False)
        try:
            hits = await peer.call("query", args=args, **ref)
            if delta and stamp:
                central = await offload(idx.query, args, True)
                if idx.status()[0] == ref["stamp"]:
                    return await offload(idx.query, args)
                # Alternate the two ranked lists so a broad delta cannot bury all
                # unchanged matches. The client applies its cross-library rerank.
                hits = [
                    row
                    for i in range(max(len(hits), len(central)))
                    for group in (hits, central)
                    for row in group[i : i + 1]
                ]
            return hits[: args.get("limit", 10)]
        except (ConnectionError, EOFError, OSError):
            require(stamp)
            return await offload(idx.query, args)

    async def request(self, msg):
        try:
            header = msg["headers"]["authorization"]
            require(header.startswith("Bearer ") and msg["method"] == "POST")
            device, scope, _, author, writable, host = grants(self.home, header[7:])
            require(msg["headers"]["x-heterokb-host"] == host)
            req = json.loads(msg["body"])
            op = req["op"]
            key = req.get("key")
            args = req.get("args", {})
            if key or op in ("list", "withdraw", "drop"):
                require(not scope.startswith("private:"))
            if op == "list":
                value = self.catalog()
            elif op == "manage":
                from center_storage import manage

                require(not key and not scope.startswith("private:"))
                value = await offload(manage, self, device, args)
            elif op == "original":
                from center_storage import read_original

                require(key)
                _, ref, _ = self.library(key)
                path = self.path(key)
                require(path.is_file() and (not ref or ref["stamp"] == Index(path).status()[0]))
                try:
                    value = await offload(read_original, self.home, path, args)
                except Exception:
                    raise Problem("原件不可用") from None
                self.library(key)
                grants(self.home, header[7:])
            elif op == "withdraw":
                self.drop(device)
                value = True
            elif op == "drop":
                require(isinstance(args["sid"], str))
                self.drop(device, args["sid"])
                value = True
            elif op == "query":
                require(key)
                value = await self.query(key, args)
            elif op == "traverse":
                from replica_graph import traverse

                keys = args["libraries"]
                require(key and isinstance(keys, list) and 0 < len(keys) <= 16 and key in keys)
                paths = {}
                for lib in keys:
                    _, ref, _ = self.library(lib)
                    path = self.path(lib)
                    require(path.is_file())
                    stamp = Index(path).status()[0]
                    require(stamp and (not ref or ref["stamp"] == stamp))
                    paths[lib] = path
                value = await offload(traverse, paths, args["seeds"])
                for lib in keys:
                    self.library(lib)
            elif op == "notes":
                if key:
                    peer, ref, _ = self.library(key)
                    value = (
                        await peer.call("notes", sid=ref["sid"], stamp=ref["stamp"], args=args)
                        if ref
                        else []
                    )
                else:
                    value = notes(self.home, scope, args)
            elif op == "contribute":
                target = args["target"]
                require(
                    await self.query(
                        target, dict(object_id=args["object_id"], file_version=args["file_version"])
                    )
                )
                if key:
                    peer, ref, write = self.library(key)
                    require(write and ref and key == target)
                    value = await peer.call(
                        "contribute", sid=ref["sid"], stamp=ref["stamp"], author=author, args=args
                    )
                else:
                    require(writable)
                    value = contribute(self.home, scope, author, args)
            else:
                raise Problem("未知请求")
            return dict(status=200, body=encode(value).decode())
        except (
            ValueError,
            KeyError,
            TypeError,
            Problem,
            AttributeError,
            OSError,
            EOFError,
            sqlite3.Error,
        ):
            return dict(status=403, body="{}")
