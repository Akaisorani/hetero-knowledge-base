"""Persistent rendezvous with independent TLS sessions. Only MCP and workspace enrollment cross the link."""
import argparse
import asyncio
import hashlib
import hmac
import json
from pathlib import Path
import socket
import ssl
import struct

# The portable Linux zipapp only needs the encrypted relay client.
try:
    from aiohttp import web, ClientSession, ClientTimeout
except ModuleNotFoundError:
    web = None


async def offload(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(None, fn, *args)


MAX_FRAME = 4 * 1024 * 1024
MAX_BODY = 1024 * 1024
ALLOWED = {("POST", "/mcp"), ("GET", "/mcp"), ("GET", "/v1/workspaces"),
           ("GET", "/v1/info"), ("POST", "/v1/enroll"), ("POST", "/v1/transfer"),
           ("POST", "/v1/admin")}
HEADERS = {"authorization", "mcp-protocol-version", "x-heterokb-host", "x-heterokb-version", "accept"}


def exact(sock, size):
    buf = bytearray()
    while len(buf) < size:
        block = sock.recv(size - len(buf))
        if not block:
            raise EOFError()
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
        size, = struct.unpack("!I", exact(self.sock, 4))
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


class Direct:
    def __init__(self, pc):
        self.pc = pc
        self.ready = asyncio.Event()
        self.queue = asyncio.Queue(2)
        self.buffer = bytearray()

    def attach(self, channel):
        self.channel = channel
        channel.on("open", self.ready.set)
        channel.on("message", self.feed)
        channel.on("close", self.closed)
        if channel.readyState == "open":
            self.ready.set()

    def closed(self):
        if not self.queue.full():
            self.queue.put_nowait(None)

    async def close(self):
        # The ICE monitor can already have begun closing this connection.
        # Never strand the managed host on a second close after a peer exits.
        try:
            await asyncio.wait_for(self.pc.close(),1.5)
        except asyncio.TimeoutError:
            pass

    def feed(self, data):
        if not isinstance(data, bytes) or len(self.buffer) + len(data) > MAX_FRAME + 4:
            self.channel.close()
            return
        self.buffer.extend(data)
        if len(self.buffer) >= 4:
            n, = struct.unpack("!I", self.buffer[:4])
            if len(self.buffer) == n + 4 and not self.queue.full():
                self.queue.put_nowait(bytes(self.buffer[4:]))
                self.buffer.clear()
            elif len(self.buffer) >= n + 4 or n > MAX_FRAME:
                self.channel.close()

    async def send(self, data):
        payload = encode(data)
        for i in range(0, len(payload), 16384):
            while self.channel.bufferedAmount > 262144:
                if self.channel.readyState != "open":
                    raise ConnectionError()
                await asyncio.sleep(0.01)
            self.channel.send(payload[i:i + 16384])

    async def recv(self):
        data=await asyncio.wait_for(self.queue.get(), 65)
        if data is None:
            raise EOFError()
        return json.loads(data)


async def negotiate(relay, args, host):
    # Authenticate signaling (including the DTLS fingerprints) before exchanging candidates.
    await relay.send({"ice": not args.relay_only})
    if not (await relay.recv())["ice"] or args.relay_only:
        return relay
    from aiortc import RTCPeerConnection, RTCConfiguration, RTCIceServer, RTCSessionDescription
    servers = [RTCIceServer(args.stun)] if args.stun else []
    pc = RTCPeerConnection(RTCConfiguration(iceServers=servers))
    direct = Direct(pc)
    try:
        if host:
            pc.on("datachannel", direct.attach)
            await pc.setRemoteDescription(RTCSessionDescription(**await relay.recv()))
            await pc.setLocalDescription(await pc.createAnswer())
        else:
            direct.attach(pc.createDataChannel("kb"))
            await pc.setLocalDescription(await pc.createOffer())
        await relay.send(vars(pc.localDescription))
        if not host:
            await pc.setRemoteDescription(RTCSessionDescription(**await relay.recv()))
        try:
            await asyncio.wait_for(direct.ready.wait(), args.ice_timeout)
        except asyncio.TimeoutError:
            pass
        selected = direct.ready.is_set()
        await relay.send({"ready": selected})
        peer = await relay.recv()
        if selected and peer["ready"]:
            return direct
    except BaseException:
        await pc.close()
        raise
    await pc.close()
    return relay


async def forward(session, port, item):
    method, path = item["method"], item["path"]
    headers = item["headers"]
    body = item["body"].encode()
    if (method, path) not in ALLOWED or set(headers) - HEADERS or len(body) > MAX_BODY:
        raise ValueError()
    headers["content-type"] = "application/json"
    async with session.request(method, f"http://127.0.0.1:{port}{path}", headers=headers, data=body,
                               allow_redirects=False) as response:
        data = bytearray()
        async for block in response.content.iter_chunked(65536):
            data.extend(block)
            if len(data) > MAX_BODY * 2:
                raise ValueError()
        return {"status": response.status, "body": data.decode()}


async def serve_host(tunnel, port, directory=None, center=None):
    async with ClientSession(timeout=ClientTimeout(total=45), trust_env=False) as session:
        while True:
            msg = await tunnel.recv()
            if msg == "ping":
                await tunnel.send("pong")
            elif center and msg.get("path")=="/v1/federation":
                if msg.get("method")=="ATTACH":
                    return await center.attach(tunnel,msg)
                await tunnel.send(await center.request(msg))
            else:
                response=await forward(session, port, msg)
                if center and msg["path"]=="/v1/workspaces" and response["status"]==200:
                    listing=json.loads(response["body"])
                    listing["federation"]=1
                    response["body"]=json.dumps(listing)
                if center and msg["path"]=="/v1/info" and response["status"]==200:
                    from updates import VERSION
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


class Client:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.tunnel = None
        self.failed = asyncio.Event()

    async def exchange(self, item):
        async with self.lock:
            if not self.tunnel:
                raise web.HTTPServiceUnavailable()
            try:
                await self.tunnel.send(item)
                return await self.tunnel.recv()
            except BaseException:
                # Never retry a write whose outcome is unknown.
                self.tunnel = None
                self.failed.set()
                raise

    async def handle(self, request):
        if "Origin" in request.headers or request.host != "127.0.0.1:" + str(request.transport.get_extra_info("sockname")[1]):
            raise web.HTTPForbidden()
        if (request.method, request.raw_path) not in ALLOWED:
            raise web.HTTPNotFound()
        headers = {k.lower(): v for k, v in request.headers.items() if k.lower() in HEADERS}
        try:
            msg = await self.exchange(dict(method=request.method, path=request.raw_path,
                                           headers=headers, body=(await request.read()).decode()))
        except web.HTTPException:
            raise
        except Exception:
            raise web.HTTPBadGateway() from None
        return web.Response(status=msg["status"], text=msg["body"], content_type="application/json",
                            headers={"Cache-Control": "no-store"})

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
            print("host", type(tunnel).__name__, "ready", flush=True)
            await serve_host(tunnel, args.port,args.directory if cfg.get("automatic") else None,getattr(args,"center",None))
    except Exception as exc:
        print("session disconnected", type(exc).__name__, flush=True)
    finally:
        if isinstance(tunnel, Direct):
            await tunnel.close()


async def control(cfg, args):
    active = set()
    delay = 1
    while True:
        writer = None
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(
                cfg["gateway"], cfg["port"], limit=256), 10)
            writer.write(auth(cfg, await asyncio.wait_for(reader.readexactly(32), 8), "control"))
            if await asyncio.wait_for(reader.readline(), 8) != b"OK\n":
                raise ConnectionError()
            delay = 1
            if cfg.get("automatic"):
                cfg["online"]=True
            while True:
                writer.write(b"ping\n")
                await writer.drain()
                until = asyncio.get_running_loop().time() + 12
                pong = False
                while (left := until - asyncio.get_running_loop().time()) > 0:
                    try:
                        line = await asyncio.wait_for(reader.readline(), left)
                    except asyncio.TimeoutError:
                        break
                    if not line:
                        raise ConnectionError()
                    if line == b"pong\n":
                        pong = True
                    elif line.startswith(b"host") and len(active) < 16:
                        task = asyncio.create_task(session(dict(cfg, role=line.decode().strip()), args))
                        active.add(task)
                        task.add_done_callback(active.discard)
                if not pong:
                    raise TimeoutError()
        except asyncio.CancelledError:
            children=list(active)
            for task in children:
                task.cancel()
            await asyncio.gather(*children,return_exceptions=True)
            raise
        except Exception as exc:
            print("control disconnected", type(exc).__name__, flush=True)
        finally:
            cfg["online"]=False
            if writer:
                writer.close()
        await asyncio.sleep(delay)
        delay = min(15, delay*2)


async def run(args):
    cfg = json.loads((args.directory / "route.json").read_text())
    host = cfg["role"] == "host"
    args.stun = args.stun or cfg.get("stun")
    if not args.relay_only:
        import aiortc  # fail early if the optional ICE dependency is missing
    if host:
        return await control(cfg, args)
    if not host:
        client = Client()
        app = web.Application(client_max_size=MAX_BODY)
        app.router.add_route("*", "/{tail:.*}", client.handle)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", args.port).start()
    delay = 1
    while True:
        tunnel = None
        try:
            with await offload(connect, cfg, args.directory, host) as sock:
                tunnel = await negotiate(Relay(sock), args, host)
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
