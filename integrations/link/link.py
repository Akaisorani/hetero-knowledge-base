"""Persistent rendezvous with independent TLS sessions. Only MCP and workspace enrollment cross the link."""
import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import hmac
import json
from pathlib import Path
import socket
import ssl
import struct
import os
import subprocess
import sys

async def offload(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(None, fn, *args)


_reads = ContextVar("federation_reads", default=None)


@contextmanager
def read_pool():
    # Relay socket waits, manifest exports and sync writes use the default
    # executor. Reserve separate capacity for local replica and origin reads.
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="hkb-read") as pool:
        token = _reads.set(pool)
        try:
            yield
        finally:
            _reads.reset(token)


async def interactive(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(_reads.get(), fn, *args)


MAX_FRAME = 4 * 1024 * 1024


class SessionClosed(EOFError):
    """Peer closed before the first byte of the next request."""


def exact(sock, size, *, header=False):
    buf = bytearray()
    while len(buf) < size:
        block = sock.recv(size - len(buf))
        if not block:
            if header and not buf:
                raise SessionClosed()
            raise asyncio.IncompleteReadError(bytes(buf), size)
        buf.extend(block)
    return bytes(buf)


def auth(config, nonce, role):
    route = config["route"]
    if config.get("automatic"):
        from network import sign
        return sign(config,nonce,role)
    key = bytes.fromhex(config["key"])
    mac = hmac.new(key, nonce + (route + "/" + role).encode(), hashlib.sha256)
    return f"{route} {role} {mac.hexdigest()}\n".encode()


def connect(config, directory, host):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if host else ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    if config.get("automatic"):
        if host:
            context.load_cert_chain(str(directory/"identity.pem"))
        else:
            # The server ID pins the SPKI. No credentials are sent before verify_pin.
            context.check_hostname=False
            context.verify_mode=ssl.CERT_NONE
    else:
        context.verify_mode = ssl.CERT_REQUIRED
        context.load_verify_locations(str(directory / "peer.pem"))
        context.load_cert_chain(str(directory / "identity.pem"))
    with socket.create_connection((config["gateway"], config["port"]), timeout=8) as sock:
        nonce = exact(sock, 32)
        sock.sendall(auth(config, nonce, config["role"] if host else config.get("slot","client")))
        sock.settimeout(35)
        if exact(sock, 3) != b"OK\n":
            raise ConnectionError()
        sock.settimeout(10)
        secure = context.wrap_socket(sock, server_side=host, server_hostname=None if host else "host.kb.invalid")
        if not host and config.get("automatic"):
            from network import verify_pin
            verify_pin(secure,config["route"])
        secure.settimeout(65)
        return secure


def encode(data):
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    if len(payload) > MAX_FRAME:
        raise ValueError("oversize")
    return struct.pack("!I", len(payload)) + payload


class Relay:
    def __init__(self, sock):
        self.sock = sock

    def read(self):
        size, = struct.unpack("!I", exact(self.sock, 4, header=True))
        if not 0 < size <= MAX_FRAME:
            raise ValueError("oversize")
        return json.loads(exact(self.sock, size))

    async def recv(self):
        try:
            return await offload(self.read)
        except asyncio.CancelledError:
            # Cancelling the Future does not interrupt its worker's blocking
            # SSL read on Linux. Wake it before the socket context is closed.
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            raise

    async def send(self, item):
        await offload(self.sock.sendall, encode(item))


def transport():
    """Standalone bundles carry just the transport next to their launcher."""
    name = "kb-transport.exe" if os.name == "nt" else "kb-transport"
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / name
    if Path(sys.argv[0]).name == "kb-link":
        here = Path(sys.argv[0]).resolve().parent
        return (here / "bin" if (here / "bin/kb").is_file() else here) / name
    import native
    root = Path(native.command_line("__replica")[0]).parent
    return (root / "bin" if (root / "bin/kb").is_file() else root) / name


class Pipe:
    """Bounded local IPC. A dropped connection never replays a request."""
    @classmethod
    async def start(cls, *args):
        return cls(await asyncio.create_subprocess_exec(
            str(transport()), *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ))

    def __init__(self, process):
        self.process = process

    async def close(self):
        proc = self.process
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 1.5)
        except asyncio.TimeoutError:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            await proc.stdout.read()
            await proc.wait()

    async def send(self, data):
        self.process.stdin.write(encode(data))
        await self.process.stdin.drain()

    async def _read(self):
        source = self.process.stdout
        try:
            header = await source.readexactly(4)
        except asyncio.IncompleteReadError as exc:
            if isinstance(self, Direct) and not exc.partial:
                if await asyncio.wait_for(self.process.wait(), 2) == 0:
                    raise SessionClosed() from exc
                raise ConnectionResetError("direct transport failed") from exc
            raise
        n, = struct.unpack("!I", header)
        if not 0 < n <= MAX_FRAME:
            raise ValueError("invalid direct frame")
        return json.loads(await source.readexactly(n))

    async def recv(self):
        return await asyncio.wait_for(self._read(), 65)


class Direct(Pipe):
    """One Rust-owned ICE/DTLS/SCTP connection."""


async def negotiate(relay, args, host):
    # All SDP (including fingerprints) stays inside the authenticated TLS channel.
    binary = transport()
    offered = not args.relay_only and binary.is_file()
    await relay.send({"ice": offered})
    if not (await relay.recv())["ice"] or not offered:
        return relay
    direct = await Direct.start()
    try:
        await direct.send(dict(offer=await relay.recv() if host else None, stun=args.stun,
                               timeout_ms=max(0, int(1000 * args.ice_timeout))))
        desc = await asyncio.wait_for(direct.recv(), 15)
        await relay.send(desc)
        if not host:
            await direct.send(await relay.recv())
        selected = (await asyncio.wait_for(direct.recv(), 5 + args.ice_timeout))["ready"]
        await relay.send({"ready": selected})
        peer = await relay.recv()
        if selected and peer["ready"]:
            return direct
    except BaseException:
        await direct.close()
        raise
    await direct.close()
    return relay


async def serve_host(tunnel, port, directory=None, center=None):
    target = None
    try:
        while True:
            try:
                msg = await tunnel.recv()
            except SessionClosed:
                print("INFO session closed", type(tunnel).__name__, flush=True)
                return
            if msg == "ping":
                await tunnel.send("pong")
            elif center and msg.get("path")=="/v1/federation":
                if msg.get("method")=="ATTACH":
                    return await center.attach(tunnel,msg)
                await tunnel.send(await center.request(msg))
            else:
                if target is None:
                    target = await Pipe.start("forward")
                    await target.send({"port": port})
                await target.send(msg)
                response = await target.recv()
                if center and msg["path"]=="/v1/workspaces" and response["status"]==200:
                    listing=json.loads(response["body"])
                    listing["federation"]=1
                    response["body"]=json.dumps(listing)
                if center and msg["path"]=="/v1/info" and response["status"]==200:
                    from notices import VERSION
                    info=json.loads(response["body"])
                    info.update(engine_version=info.get("app_version"), app_version=VERSION)
                    response["body"]=json.dumps(info)
                if directory and msg["path"]=="/v1/info" and response["status"]==200:
                    path=directory.parent/"invite-binding.json"
                    if path.exists():
                        info=json.loads(response["body"])
                        info["invitation"]=json.loads(path.read_bytes())
                        response["body"]=json.dumps(info)
                await tunnel.send(response)
    finally:
        if target:
            await target.close()


class Client:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.tunnel = None
        self.failed = asyncio.Event()

    async def exchange(self, item):
        async with self.lock:
            if not self.tunnel:
                return {"status": 503, "body": ""}
            try:
                await self.tunnel.send(item)
                return await self.tunnel.recv()
            except BaseException:
                # Never retry a write whose outcome is unknown.
                self.tunnel = None
                self.failed.set()
                raise

    async def proxy(self, pipe):
        while True:
            request = await pipe._read()
            try:
                response = await self.exchange(request)
            except Exception:
                response = {"status": 502, "body": ""}
            await pipe.send(response)

    async def run(self, tunnel):
        self.failed.clear()
        self.tunnel = tunnel
        try:
            while True:
                try:
                    await asyncio.wait_for(self.failed.wait(), 15)
                    raise ConnectionError()
                except asyncio.TimeoutError:
                    if await self.exchange("ping") != "pong":
                        raise ConnectionError()
        finally:
            self.tunnel = None


async def session(cfg, args):
    tunnel = None
    try:
        with await offload(connect, cfg, args.directory, True) as sock:
            tunnel = await negotiate(Relay(sock), args, True)
            if isinstance(tunnel, Direct):
                sock.close()
            print("INFO host", type(tunnel).__name__, "ready", flush=True)
            await serve_host(tunnel, args.port,args.directory if cfg.get("automatic") else None,getattr(args,"center",None))
    except asyncio.IncompleteReadError as exc:
        print("WARN session disconnected: truncated frame", len(exc.partial), "of", exc.expected, "bytes", flush=True)
    except Exception as exc:
        print("WARN session disconnected", type(exc).__name__, flush=True)
    finally:
        if isinstance(tunnel, Direct):
            await tunnel.close()


async def control(cfg, args):
    active = set()
    while True:
        worker = await Pipe.start("control")
        try:
            await worker.send({"host": cfg["gateway"], "port": cfg["port"]})
            while True:
                event = await worker._read()
                if "nonce" in event:
                    nonce = bytes(event["nonce"])
                    proof = auth(cfg, nonce, "control").decode("ascii")
                    await worker.send({"nonce": event["nonce"], "proof": proof})
                elif "online" in event:
                    cfg["online"] = event["online"]
                elif len(active) < 16:
                    task = asyncio.create_task(session(dict(cfg, role=event["role"]), args))
                    active.add(task)
                    task.add_done_callback(active.discard)
        except (EOFError, OSError):
            # A worker crash is distinct from gateway reconnects, handled in Rust.
            pass
        finally:
            cfg["online"] = False
            children = list(active)
            for task in children:
                task.cancel()
            await asyncio.gather(*children, return_exceptions=True)
            await worker.close()
        await asyncio.sleep(1)


async def run(args):
    cfg = json.loads((args.directory / "route.json").read_text())
    host = cfg["role"] == "host"
    args.stun = args.stun or cfg.get("stun")
    if host:
        return await control(cfg, args)
    client = Client()
    proxy = await Pipe.start("proxy")
    tasks = []
    try:
        await proxy.send({"port": args.port})
        await proxy.recv()  # Bound and ready, or fail before connecting.
        tasks = [asyncio.create_task(client.proxy(proxy)),
                 asyncio.create_task(reconnect(client, cfg, args))]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await proxy.close()


async def reconnect(client, cfg, args):
    delay = 1
    while True:
        tunnel = None
        try:
            with await offload(connect, cfg, args.directory, False) as sock:
                tunnel = await negotiate(Relay(sock), args, False)
                if isinstance(tunnel, Direct):
                    sock.close()
                print(cfg["role"], type(tunnel).__name__, "ready", flush=True)
                delay = 1
                await client.run(tunnel)
        except Exception as exc:
            print("link disconnected", type(exc).__name__, flush=True)
        finally:
            if isinstance(tunnel, Direct):
                await tunnel.close()
        await asyncio.sleep(delay)
        delay = min(delay * 2, 15)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--port", type=int, required=True, help="host KB port or client loopback port")
    parser.add_argument("--relay-only", action="store_true")
    parser.add_argument("--stun", help="stun:hostname:port for cross-NAT ICE candidates")
    parser.add_argument("--ice-timeout", type=float, default=5)
    asyncio.run(run(parser.parse_args()))
