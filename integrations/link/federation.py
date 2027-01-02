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
import native
import replica_store
from sync_status import Progress, TransferIssue, failure, safe_label, source_error

from federated_index import Index, InvalidFile, db, digest, terms
from hub import Hub, Problem, encode, require
from link import interactive, offload

PATH = "/v1/federation"
INTERACTIVE = {"query", "notes"}
YIELDING = {"list", "blocks"}
SYNC_SLICE = .1


def state(home):
    return home / "mcp-server/access/devices.sqlite3"


def control(home, op, **params):
    try:
        return native.control.call(op, home=str(home.resolve()), **params)
    except (OSError, RuntimeError) as e:
        raise Problem("无法验证联邦请求") from e


def grants(home, token):
    return control(home, "grant", token=token)


def shares(home):
    return {sid: (name, Path(path)) for sid, name, path in control(home, "shares")}


def folder(home):
    p = home / "federation"
    p.mkdir(mode=0o700, exist_ok=True)
    return p


def contribute(home, scope, author, args):
    folder(home)
    return control(home, "contribute", scope=scope, author=author, args=args)


def notes(home, scope, args):
    if "object_id" in args:
        require(args["file_version"] == 1)
        selector = dict(id=args["object_id"])
    elif "refs" in args:
        selector = dict(refs=args["refs"])
    else:
        words = list(dict.fromkeys(terms(args["query"])))[:24]
        if not words:
            return []
        selector = dict(words=words)
    return control(home, "notes", scope=scope, filter=selector)


class Origin:
    """B only accepts operations against locally offered handles, never paths or generic MCP."""

    def __init__(self, home, host):
        self.home = home
        self.host = host
        self.indexes = {}
        self.delta = {}
        self.errors = {}

    def offered(self):
        h = Hub(self.home, self.home)
        require(self.host in h.data.get("provide", {}))
        options = h.data.get("publication", {})
        return {
            sid: (name, root, options.get(sid, {}))
            for sid, (name, root) in shares(self.home).items()
        }

    def handle(self, request):
        action = request["op"]
        active_delta = self.delta
        entries = self.offered()
        if action == "list":
            out = []
            for sid, (name, root, opt) in entries.items():
                mode = opt.get("sync", "on")
                row = dict(sid=sid, name=name, mode=mode, write=opt.get("write", False))
                previous = self.errors.get(sid, {})
                if previous.get("retry_at", 0) > time.time():
                    out.append(dict(row, stamp=None, issue=previous["error"]))
                    continue
                try:
                    require(
                        root.resolve(strict=True) == root
                        and (root / ".knowledge-workspace").read_bytes()
                        == b"hetero-knowledge-base/workspace-v1\n"
                    )
                    if sid not in self.indexes:
                        self.indexes[sid] = Index(
                            folder(self.home)
                            / ("export-" + digest(sid.encode()) + ".sqlite")
                        )
                    row["stamp"] = self.indexes[sid].refresh(root)
                    self.errors.pop(sid, None)
                except (Problem, OSError, ValueError, sqlite3.Error, RuntimeError) as exc:
                    code = source_error(exc)
                    self.errors[sid], warn = failure(previous, code, "导出")
                    if warn:
                        logging.warning("联邦导出失败 库=%s ID=%s 原因=%s (%s)",
                                        safe_label(name), sid, TransferIssue(code), type(exc).__name__)
                    row["stamp"] = None
                    row["issue"] = code
                out.append(row)
            # A slow export can still serve the previous manifest. Drop the
            # old (potentially very large) sets only at handover. Reads that
            # already started keep their own snapshot until they finish.
            self.delta = {}
            with db(state(self.home), True) as c:
                return c.execute("SELECT identity FROM hosts").fetchone()[0], out
        sid = request["sid"]
        _, _, opt = entries[sid]
        idx = self.indexes[sid]
        # A second center may refresh this export while a transfer is in
        # progress. Block keys bind the full payload and the original digest;
        # current membership of each key is checked again in Index.block().
        if action != "blocks" and idx.status()[0] != request["stamp"]:
            raise TransferIssue("snapshot")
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
            result = idx.query(
                request["args"], delta=active_delta[sid] if request.get("delta") else None
            )
            if idx.status()[0] != request["stamp"]:
                raise TransferIssue("snapshot")
            return result
        if action == "contribute":
            require(opt.get("write") is True)
            return contribute(
                self.home, sid, "联邦 · " + request["author"], request["args"]
            )
        if action == "notes":
            return notes(self.home, sid, request["args"])
        raise Problem("不支持此操作")


async def origin_reply(origin, job):
    try:
        run = interactive if job["op"] in INTERACTIVE else offload
        return dict(result=await run(origin.handle, job))
    except TransferIssue as exc:
        return dict(error=True, issue=exc.code, file=exc.name)
    except (KeyError, ValueError, OSError, Problem, sqlite3.Error):
        return dict(error=True)


async def serve_offer(origin, pipe):
    """One outstanding export or file read, plus one interactive call.

    Both ends keep single-reader, ordered framing even on a TLS relay. A
    slow sync job continues in the executor while its caller polls for the
    result. Queries can take the next turn without opening another tunnel.
    """
    pending = None
    try:
        while True:
            job = await pipe.recv()
            op = job["op"]
            if "sync_id" in job:
                ticket = job["sync_id"]
                require(type(ticket) is int and 0 < ticket < 2**63)
                if op == "poll":
                    require(pending is not None and pending[0] == ticket)
                else:
                    require(op in YIELDING and pending is None)
                    pending = ticket, asyncio.create_task(origin_reply(origin, job))
                work = pending[1]
                if not (await asyncio.wait({work}, timeout=SYNC_SLICE))[0]:
                    await pipe.send(dict(busy=True, sync_id=ticket))
                    continue
                pending = None
                await pipe.send(dict(work.result(), sync_id=ticket))
                continue
            # A legacy center sends untagged requests only. In particular,
            # never run a mutation concurrently with an unfinished export.
            require(op != "poll" and (pending is None or op in INTERACTIVE))
            work = asyncio.create_task(origin_reply(origin, job))
            try:
                while not (await asyncio.wait({work}, timeout=10))[0]:
                    await pipe.send(dict(busy=True))
                await pipe.send(work.result())
            finally:
                work.cancel()
    finally:
        if pending:
            pending[1].cancel()
            await asyncio.gather(pending[1], return_exceptions=True)


async def offer(home, host, source):
    from network import Session, options
    from link import connect, negotiate, Relay, Direct

    origin = Origin(home, host)
    cfg = Session(source["url"]).cfg
    with await offload(connect, cfg, None, False) as sock:
        pipe = await negotiate(Relay(sock), options(), False)
        try:
            await pipe.send(
                dict(path=PATH, method="ATTACH", token=source["token"], host=host,
                     yield_sync=True)
            )
            await serve_offer(origin, pipe)
        finally:
            if isinstance(pipe, Direct):
                await pipe.close()


async def maintain(home):
    running = {}
    try:
        while True:
            hub = Hub(home, home)
            targets = {}
            for host, device in hub.data.get("provide", {}).items():
                src = hub.sources.get(device)
                if src and src["host_id"] == host:
                    targets[host, device, src.get("offer_session")] = src
            # A withdrawal invalidates the remote peer even if the device is
            # already enabled again. Never wait for the old transport to time out.
            retiring = set()
            for key, task in list(running.items()):
                if key not in targets or task.done():
                    if key not in targets:
                        retiring.add(key[:2])
                    task.cancel()
                    (result,) = await asyncio.gather(task, return_exceptions=True)
                    if isinstance(result, Exception) and not isinstance(
                        result, EOFError
                    ):
                        logging.warning(
                            "Federation disconnected (%s)", type(result).__name__
                        )
                    del running[key]
            for key, src in targets.items():
                # Give the center a poll to release the withdrawn peer.
                if key not in running and key[:2] not in retiring:
                    running[key] = asyncio.create_task(offer(home, key[0], src))
            await asyncio.sleep(2)
    finally:
        for task in running.values():
            task.cancel()
        await asyncio.gather(*running.values(), return_exceptions=True)


class Peer:
    def __init__(self, pipe, yield_sync=False):
        self.pipe = pipe
        self.lock = asyncio.Lock()
        self.sync_lock = asyncio.Lock()
        self.yield_sync = yield_sync
        self.ticket = 0
        self.live = {}
        self.failed = False
        self.withdrawn = set()

    async def frame(self, msg):
        require(not self.failed)
        if msg["op"] in INTERACTIVE or msg["op"] == "contribute":
            require(msg["sid"] not in self.withdrawn)
        try:
            await self.pipe.send(msg)
            while True:
                reply = await asyncio.wait_for(self.pipe.recv(), 30)
                require(reply.get("sync_id") == msg.get("sync_id"))
                if "sync_id" in msg or reply.get("busy") is not True:
                    return reply
        except BaseException:
            self.failed = True
            raise

    async def exchange(self, msg):
        if msg["op"] not in INTERACTIVE:
            async with self.lock:
                return await self.frame(msg)
        # A caller may time out while a reply is in flight. Finish draining
        # that one frame before releasing the channel to the next caller.
        await self.lock.acquire()
        def drained(task):
            self.lock.release()
            if not task.cancelled():
                task.exception()
        task = asyncio.create_task(self.frame(msg))
        task.add_done_callback(drained)
        return await asyncio.shield(task)

    async def call(self, op, **args):
        msg = dict(op=op, **args)
        if not self.yield_sync or op in INTERACTIVE:
            reply = await self.exchange(msg)
        else:
            # Keep writes and sync operations in order. asyncio.Lock is fair,
            # so an already waiting read runs before the next poll.
            async with self.sync_lock:
                if op in YIELDING:
                    self.ticket += 1
                    msg["sync_id"] = self.ticket
                reply = await self.exchange(msg)
                while reply.get("busy") is True:
                    reply = await self.exchange(dict(op="poll", sync_id=self.ticket))
        if op in INTERACTIVE:
            require(not self.failed and args["sid"] not in self.withdrawn)
        if "result" not in reply:
            raise TransferIssue(reply.get("issue"), reply.get("file"))
        return reply["result"]


class Center:
    def __init__(self, home):
        self.home = home
        self.root = folder(home)
        self.registry = self.root / "directory.sqlite"
        self.replica_dir, self.replica_token = replica_store.location(self.registry)
        self.progress = Progress(self.registry, db)
        self.archive_retries = {}
        self.peers = {}
        self.prebuilder = None
        self.relay_rate = max(0, int(os.environ.get("HKB_RELAY_SYNC_KIB", "0"))) * 1024
        self.relay_next = 0.0
        with db(self.registry) as c:
            c.execute("""CREATE TABLE IF NOT EXISTS libraries(
                id TEXT PRIMARY KEY, device TEXT, sid TEXT,name TEXT,mode TEXT,writable INTEGER)""")
            # Source policy is refreshed on every offer. Keep the center's
            # independent receive switch across reconnects and service restarts.
            c.execute("CREATE TABLE IF NOT EXISTS paused_replicas(id TEXT PRIMARY KEY)")

    def pause_replica(self, key, paused):
        require(isinstance(key, str) and type(paused) is bool)
        self.library(key)  # Only active sources, including offline replicas.
        with db(self.registry) as c:
            c.execute("BEGIN IMMEDIATE")
            require(c.execute("SELECT 1 FROM libraries WHERE id=?", (key,)).fetchone())
            if paused:
                c.execute("INSERT OR IGNORE INTO paused_replicas VALUES(?)", (key,))
            else:
                c.execute("DELETE FROM paused_replicas WHERE id=?", (key,))
        if not paused:
            info = self.progress.get(key)
            if info.get("retry_at"):
                self.progress.save(key, dict(info, retry_at=0), True)

    def paused(self, key):
        with db(self.registry, True) as c:
            return bool(c.execute("SELECT 1 FROM paused_replicas WHERE id=?", (key,)).fetchone())

    def path(self, key):
        require(re.fullmatch("fed-[a-f0-9]{40}", key))
        replica_store.check(self.replica_dir, self.replica_token)
        return self.replica_dir / (key + ".sqlite")

    def purge(self, key, connection=None):
        from replica_engines import purge

        p = self.path(key)
        if self.prebuilder:
            self.prebuilder.cancel(p)
        purge(p)
        for suffix in ("", "-shm", "-wal"):
            Path(str(p) + suffix).unlink(missing_ok=True)
        self.progress.forget(key, connection)

    def remove(self, device, keep=()):
        with db(self.registry) as c:
            for (key,) in c.execute(
                "SELECT id FROM libraries WHERE device=?", (device,)
            ).fetchall():
                if key not in keep:
                    c.execute("DELETE FROM paused_replicas WHERE id=?", (key,))
                    c.execute("DELETE FROM libraries WHERE id=?", (key,))
                    self.purge(key, c)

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
                    c.execute("DELETE FROM paused_replicas WHERE id=?", (key,))
                    c.execute("DELETE FROM libraries WHERE id=?", (key,))
                    self.purge(key, c)

    def local_status(self):
        with db(self.registry, True) as c:
            return [dict(workspace_id=key, name=name, sync=mode, center_paused=bool(paused),
                         progress=self.progress.get(key))
                    for key, name, mode, paused in c.execute(
                        "SELECT id,name,mode,id IN (SELECT id FROM paused_replicas) FROM libraries")]

    def catalog(self, managed=False):
        with db(self.registry, True) as c, db(state(self.home), True) as auth:
            items = []
            paused = {row[0] for row in c.execute("SELECT id FROM paused_replicas")}
            for key, device, sid, name, mode, write in c.execute(
                "SELECT * FROM libraries"
            ):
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
                    if mode == "paused" or key in paused
                    else "synced"
                    if stamp == live["stamp"]
                    else "syncing"
                )
                if not live and (stamp.startswith("partial-") or (not stamp and idx and idx.partial())):
                    status = "partial"
                items.append(
                    dict(
                        workspace_id=key,
                        name=name,
                        write=bool(write),
                        sync=mode,
                        center_paused=key in paused,
                        status=status,
                        updated=updated,
                        **({"progress":self.progress.get(key)} if managed else {}),
                    )
                )
            return items

    async def sync(self, peer, key, ref, name="", issue=None):
        if self.paused(key):
            return
        previous = self.progress.get(key)
        stamp = ref.get("stamp")
        if previous.get("retry_at", 0) > time.time() and previous.get("stamp") == stamp:
            return
        info = dict(stage="导出", stamp=stamp)
        try:
            if not stamp:
                raise TransferIssue(issue or "source_index")
            info["stage"] = "打开副本"
            idx = Index(self.path(key))
            if idx.status()[0] == stamp:
                if previous.get("stage") == "完成" and previous.get("stamp") == stamp:
                    return
                info.update(previous if previous.get("stamp") == stamp else {})
                for field in ("error", "failures", "retry_at", "logged"):
                    info.pop(field, None)
            else:
                with idx.receiving():
                    if not await self.receive(peer, key, ref, idx, info):
                        return
            info["stage"] = "完成"
            self.progress.save(key, info, True)
            if previous.get("error"):
                logging.info("联邦同步恢复 库=%s ID=%s", safe_label(name), key)
        except (OSError, ValueError, Problem, sqlite3.Error, KeyError, EOFError) as exc:
            if ref["sid"] not in peer.withdrawn:
                self.progress.failed(key, name, previous, info, exc)
            if peer.failed:
                raise
        finally:
            # A paused or interrupted pass must revert to full live reads.
            if key in peer.live:
                peer.live[key].pop("delta", None)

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

    async def receive(self, peer, key, ref, idx, info):
        # Polling peers should not repeatedly fetch a manifest when the receiver
        # has no room even for the next transaction.
        info["stage"] = "检查空间"
        await offload(idx.check_space)
        info.update(stage="清单", total=0)
        after = ""
        while True:
            if self.paused(key):
                return
            page = await self.transfer(peer, "manifest", after=after, **ref)
            require(key in peer.live, "来源已撤回")
            missing = await offload(idx.stage, page, not after)
            info["total"] += len(page)
            self.progress.save(key, info)
            await self.transfer(peer, "delta", keys=missing, **ref)
            if not page:
                break
            require(page[-1][0] > after)
            after = page[-1][0]
        peer.live[key]["delta"] = True
        info.update(await offload(idx.progress))
        info.update(stage="传输文件", blocked=0)
        self.progress.save(key, info, True)
        first_error = None
        first_stage = None
        after = ""
        while pending := await offload(idx.pending, after, 1024):
            after = pending[-1][0]
            cursor = 0
            while cursor < len(pending):
                self.library(key)
                if self.paused(key):
                    return
                batch = pending[cursor : cursor + 512]
                info["stage"] = "传输文件"
                try:
                    while True:
                        try:
                            packets = await self.transfer(peer, "blocks", files=batch, **ref)
                            break
                        except TransferIssue as exc:
                            # A legacy sender rejects the entire batch on one
                            # bad file. Find a good prefix or isolate that file.
                            if exc.code != "remote" or len(batch) == 1:
                                raise
                            batch = batch[:len(batch)//2]
                except TransferIssue as exc:
                    if exc.code not in ("changed", "missing", "denied", "source_io", "superseded", "remote"):
                        raise
                    if first_error is None:
                        first_error, first_stage = exc, info["stage"]
                    info["blocked"] += 1
                    cursor += 1
                    continue
                require(key in peer.live, "来源已撤回")
                info["stage"] = "校验写入"
                try:
                    while True:
                        try:
                            count, resume = await offload(idx.accept_many, batch, packets)
                            break
                        except InvalidFile:
                            # A rejected batch is transactional. Narrow to a good
                            # prefix or a single bad file, never skip its peers.
                            if len(packets) <= 1:
                                raise
                            packets = packets[:len(packets)//2]
                except InvalidFile as exc:
                    if first_error is None:
                        first_stage = info["stage"]
                        first_error = Problem(f"{exc} · 文件 {batch[0][0][:12]}")
                    info["blocked"] += 1
                    cursor += 1
                    continue
                info["received"] += sum(len(p["data"]) // 4 * 3 - p["data"].count("=") for p in packets)
                info["done"] += count
                self.progress.save(key, info)
                cursor += count
                if resume:
                    pending[cursor] = resume
        self.library(key)
        require(key in peer.live)
        if self.paused(key):
            return
        info["stage"] = "提交副本"
        if first_error:
            await offload(idx.publish_verified, ref["stamp"])
            info["stage"] = first_stage
            raise first_error
        await offload(idx.commit, ref["stamp"])
        if self.prebuilder:
            self.prebuilder.schedule(idx.path, ref["stamp"])
        return True

    async def attach(self, pipe, msg):
        token = msg["token"]
        device, workspace, principal, author, _, host = grants(self.home, token)
        require(
            host == msg["host"]
            and not workspace.startswith("private:")
            and device not in self.peers
        )
        peer = self.peers[device] = Peer(pipe, yield_sync=msg.get("yield_sync") is True)
        try:
            while True:
                grants(self.home, token)
                origin, listing = await peer.call("list")
                require(
                    str(uuid.UUID(origin)) == origin
                    and origin != host
                    and not peer.failed
                )
                keep = {}
                for row in listing:
                    sid, mode = row["sid"], row["mode"]
                    require(
                        re.fullmatch(r"[\w-]{1,160}", sid)
                        and mode in ("on", "paused", "off")
                    )
                    require(0 < len(row["name"]) <= 160 and row["name"].isprintable())
                    if sid in peer.withdrawn:
                        continue
                    key = "fed-" + digest(encode([host, principal, origin, sid]))[:40]
                    with db(self.registry, True) as c:
                        existing = c.execute(
                            "SELECT device FROM libraries WHERE id=?", (key,)
                        ).fetchone()
                        require(
                            not existing
                            or existing[0] == device
                            or existing[0] not in self.peers
                        )
                    keep[key] = row
                    if mode == "off":
                        self.purge(key)
                    with db(self.registry) as c:
                        c.execute(
                            "INSERT OR REPLACE INTO libraries VALUES(?,?,?,?,?,?)",
                            (
                                key,
                                device,
                                sid,
                                author + " · " + row["name"],
                                mode,
                                bool(row["write"]),
                            ),
                        )
                self.remove(device, keep)
                peer.live = {
                    k: dict(sid=v["sid"], stamp=v["stamp"])
                    for k, v in keep.items()
                    if v["stamp"]
                }
                for key, row in keep.items():
                    if row["mode"] == "on" and row["sid"] not in peer.withdrawn:
                        await self.sync(peer, key, dict(sid=row["sid"], stamp=row["stamp"]),
                                        author + " · " + row["name"], row.get("issue"))
                peer.withdrawn.clear()
                await asyncio.sleep(2)
        finally:
            self.peers.pop(device, None)

    def library(self, key):
        with db(self.registry, True) as c:
            row = c.execute(
                "SELECT device,writable FROM libraries WHERE id=?", (key,)
            ).fetchone()
            require(row)
            control(self.home, "active", device=row[0])
            peer = self.peers.get(row[0])
            return peer, peer.live.get(key) if peer else None, row[1]

    async def query(self, key, args):
        peer, ref, _ = self.library(key)
        idx = Index(self.path(key)) if self.path(key).exists() else None
        stamp = idx.status()[0] if idx else ""
        if not ref and not stamp and idx and idx.partial():
            return await interactive(idx.query, args, False, None, True)
        if not ref or stamp == ref["stamp"]:
            require(stamp)
            return await interactive(idx.query, args)
        delta = ref.get("delta", False)
        try:
            if delta and stamp:
                # Only the manifest-confirmed unchanged subset is safe to
                # read concurrently with the live delta. Keep result order.
                hits, central = await asyncio.gather(
                    peer.call("query", args=args, **ref), interactive(idx.query, args, True)
                )
                if idx.status()[0] == ref["stamp"]:
                    return await interactive(idx.query, args)
                # Alternate the two ranked lists so a broad delta cannot bury all
                # unchanged matches. The client applies its cross-library rerank.
                hits = [
                    row
                    for i in range(max(len(hits), len(central)))
                    for group in (hits, central)
                    for row in group[i : i + 1]
                ]
            else:
                hits = await peer.call("query", args=args, **ref)
            return hits[: args.get("limit", 10)]
        except (ConnectionError, EOFError, OSError):
            require(stamp)
            return await interactive(idx.query, args)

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
            elif op == "peer_update":
                from peer_updates import Inbox
                require(not key and not scope.startswith("private:"))
                value = await offload(Inbox(self.home).receive, args)
            elif op == "manage":
                from center_storage import manage

                require(not key and not scope.startswith("private:"))
                value = await offload(manage, self, device, args)
            elif op == "original":
                from center_storage import read_original

                require(key)
                _, ref, _ = self.library(key)
                path = self.path(key)
                require(
                    path.is_file()
                    and (not ref or ref["stamp"] == Index(path).status()[0])
                )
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
                require(
                    key
                    and isinstance(keys, list)
                    and 0 < len(keys) <= 16
                    and key in keys
                )
                paths = {}
                for lib in keys:
                    _, ref, _ = self.library(lib)
                    path = self.path(lib)
                    require(path.is_file())
                    stamp = Index(path).status()[0]
                    require(stamp and (not ref or ref["stamp"] == stamp))
                    paths[lib] = path
                value = await interactive(traverse, paths, args["seeds"])
                for lib in keys:
                    self.library(lib)
            elif op == "notes":
                if key:
                    peer, ref, _ = self.library(key)
                    value = (
                        await peer.call(
                            "notes", sid=ref["sid"], stamp=ref["stamp"], args=args
                        )
                        if ref
                        else []
                    )
                else:
                    value = notes(self.home, scope, args)
            elif op == "contribute":
                target = args["target"]
                require(
                    await self.query(
                        target,
                        dict(
                            object_id=args["object_id"],
                            file_version=args["file_version"],
                        ),
                    )
                )
                if key:
                    peer, ref, write = self.library(key)
                    require(write and ref and key == target)
                    value = await peer.call(
                        "contribute",
                        sid=ref["sid"],
                        stamp=ref["stamp"],
                        author=author,
                        args=args,
                    )
                else:
                    require(writable)
                    value = contribute(self.home, scope, author, args)
            else:
                raise Problem("未知请求")
            if key and op in INTERACTIVE:
                self.library(key)
                grants(self.home, header[7:])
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
