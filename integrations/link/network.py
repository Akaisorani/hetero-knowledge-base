"""Server-ID discovery, pinned endpoint transport and managed knowledge service."""
import asyncio
import contextlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from gateway import Gateway, route_id, short_id
from hub import binding, service_state
from link import offload, Relay, Direct, connect, negotiate, control
from setup_link import identity

DEFAULT = "hkb.akaisora.tech:38763"


def point(key):
    return key.public_bytes(serialization.Encoding.X962,serialization.PublicFormat.CompressedPoint)


def sign(cfg, nonce, role):
    if role=="client":
        proof="connect"
    else:
        key=cfg["private"]
        sig=key.sign(b"heterokb-link-2"+nonce+role.encode(),ec.ECDSA(hashes.SHA256()))
        proof=point(key.public_key()).hex()+"."+sig.hex()
    return f"{cfg['route']} {role} {proof}\n".encode()


def verify_pin(sock, route):
    from cryptography.hazmat.backends import default_backend
    cert=x509.load_der_x509_certificate(sock.getpeercert(True),default_backend())
    if route_id(point(cert.public_key())) != route:
        sock.close()
        raise ssl.SSLError("Server ID mismatch")


def coordinates(address):
    name,sep,port=(address or DEFAULT).strip().partition(":")
    if not re.fullmatch(r"[a-zA-Z0-9.-]{1,253}",name) or (sep and not 1<=int(port)<=65535):
        raise ValueError("gateway")
    return name, int(port or 38763)


def resolve(alias,gateway):
    # No secrets in this lookup. The result is untrusted until the client
    # verifies both the TLS key and the invite binding inside the channel.
    with socket.create_connection(coordinates(gateway),timeout=8) as sock:
        from link import exact
        exact(sock,32)
        sock.sendall(f"{alias} resolve v1\n".encode())
        with sock.makefile("rb") as stream:
            route=stream.readline(32).strip().decode("ascii")
        if not re.fullmatch("[A-Z2-7]{26}",route) or short_id(route)!=alias:
            raise ValueError("unknown server")
        return route


def endpoint_id(code, gateway=""):
    code=code.upper().replace("-","").replace(" ","")
    if re.fullmatch("[0-9]{12}",code):
        code=resolve(code,gateway)
    if not re.fullmatch("[A-Z2-7]{26}", code):
        raise ValueError("server id")
    host,port=coordinates(gateway)
    return f"kb://{host}:{port}/{code}"


def options(directory=None,port=0):
    return SimpleNamespace(directory=directory,port=port,relay_only=False,stun=None,ice_timeout=2.5)


class Session:
    """Each native call is scoped to a single server. Lost writes are never replayed."""
    IDLE = 40
    CONNECT_TIMEOUT = None

    def __init__(self, url):
        origin=urlsplit(url)
        self.cfg=dict(automatic=True,role="client",route=origin.path[1:],gateway=origin.hostname,port=origin.port)
        self.pipe=None
        self.idle=None
        self.lock=asyncio.Lock()

    async def expire(self, last_use):
        async with self.lock:
            if self.pipe and self.last_use == last_use:
                await self.close()

    async def send(self, message):
        async with self.lock:
            try:
                if self.idle:
                    self.idle.cancel()
                if self.pipe and (time.monotonic()-self.last_use >= self.IDLE or
                                  isinstance(self.pipe,Direct) and self.pipe.process.returncode is not None):
                    await self.close()
                if not self.pipe:
                    async with asyncio.timeout(self.CONNECT_TIMEOUT):
                        sock=await offload(connect,self.cfg,None,False)
                    try:
                        self.pipe=await negotiate(Relay(sock),options(),False)
                        if isinstance(self.pipe,Direct):
                            sock.close()
                    except BaseException:
                        sock.close()
                        raise
                await self.pipe.send(message)
                response=await self.pipe.recv()
                self.last_use=time.monotonic()
                # A busy helper may never exit, even if one server has gone idle.
                self.idle=asyncio.get_running_loop().call_later(
                    self.IDLE, lambda used=self.last_use: asyncio.create_task(self.expire(used)))
                return response
            except BaseException:
                await self.close()
                raise

    async def close(self):
        if self.idle:
            self.idle.cancel()
            self.idle=None
        pipe,self.pipe=self.pipe,None
        if isinstance(pipe,Direct):
            await pipe.close()
        elif pipe:
            pipe.sock.close()


_loop=None
_thread=None
_guard=threading.Lock()
_sessions={}
_read_slots={}


def using_gateway(url):
    session = _sessions.get(url)
    return session is not None and isinstance(session.pipe, Relay)


async def parallel_read(url, msg):
    # Each tunnel has ordered frames and no request IDs. Lease whole tunnels,
    # never interleave two exchanges on one pipe. Give quick sequential calls
    # a chance to reuse the primary before negotiating an extra connection.
    if url not in _read_slots:
        _read_slots[url] = set(), asyncio.Event()
    active, released = _read_slots[url]
    deadline = time.monotonic() + .1
    while True:
        # Prefer the primary or an already open tunnel. Expired auxiliary
        # tunnels should not force new handshakes on the next quick search.
        available = [key for key in (url, (url,1), (url,2), (url,3)) if key not in active]
        key = next((k for k in available if k == url or k in _sessions and _sessions[k].pipe), None)
        if key is not None:
            break
        remaining = deadline - time.monotonic()
        if available and remaining <= 0:
            key = available[0]
            if key not in _sessions:
                extra = _sessions[key] = Session(url)
                extra.IDLE = 8
                extra.CONNECT_TIMEOUT = 4
            break
        released.clear()
        try:
            async with asyncio.timeout(remaining if available else None):
                await released.wait()
        except TimeoutError:
            pass
    active.add(key)
    try:
        try:
            return await _sessions[key].send(msg)
        except (TimeoutError, ConnectionRefusedError):
            if key == url:
                raise
            # A gateway may have no spare session capacity. Keep using the
            # established channel for this read under the original deadline.
            return await _sessions[url].send(msg)
    finally:
        active.remove(key)
        released.set()


async def exchange(url, msg):
    if url not in _sessions:
        _sessions[url]=Session(url)
    # A cached channel may have been closed by a sleeping device. Replay safe reads only.
    read_only = msg["method"] == "GET"
    parallel = False
    if msg["method"] == "POST" and msg["body"]:
        if msg["path"] == "/mcp":
            tool = json.loads(msg["body"]).get("params", {}).get("name")
            read_only = tool in {"search_knowledge", "get_evidence", "recall_memories"}
            parallel = read_only
        elif msg["path"] == "/v1/federation":
            # The center also uses POST for discovery and versioned evidence.
            req = json.loads(msg["body"])
            parallel = req.get("op") in {"query", "traverse", "notes"}
            read_only = req.get("op") in {"list", "query", "traverse", "notes", "original"} or (
                req.get("op") == "manage" and (req.get("args") or {}).get("action") == "status")
    try:
        send = parallel_read(url,msg) if parallel else _sessions[url].send(msg)
        return await asyncio.wait_for(send,45)
    except (EOFError,ssl.SSLEOFError,ConnectionResetError,BrokenPipeError):
        if not read_only:
            raise
        return await asyncio.wait_for(_sessions[url].send(msg),20)


def request(url,path,headers,body):
    global _loop, _thread
    msg=dict(method="GET" if body is None else "POST",path=path,
             headers={k.lower():v for k,v in headers.items() if k.lower()!="content-type"},
             body="" if body is None else json.dumps(body))
    if sys.platform.startswith("linux"):
        from session_pool import request as pooled
        reply = pooled(url, msg)
        if reply is not None:
            return reply
    with _guard:
        if _loop is None:
            _loop=asyncio.new_event_loop()
            _thread=threading.Thread(target=_loop.run_forever,daemon=True)
            _thread.start()
    future = asyncio.run_coroutine_threadsafe(exchange(url, msg), _loop)
    try:
        return future.result(50)
    except TimeoutError:
        # Never leave a request waiting on the session lock past the caller's deadline.
        future.cancel()
        raise


async def close_all():
    await asyncio.gather(*(item.close() for item in list(_sessions.values())),return_exceptions=True)
    _sessions.clear()
    _read_slots.clear()
    await asyncio.sleep(0)
    remaining=asyncio.all_tasks()-{asyncio.current_task()}
    if remaining:
        await asyncio.wait(remaining,timeout=.4)


def shutdown():
    global _loop, _thread
    if _loop:
        with contextlib.suppress(Exception):
            asyncio.run_coroutine_threadsafe(close_all(),_loop).result(3)
        _loop.call_soon_threadsafe(_loop.stop)
        _thread.join(2)
        if not _thread.is_alive():
            _loop.close()
            _loop=_thread=None


def local_ip():
    try:
        with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 80))
            addr=sock.getsockname()[0]
            if ipaddress.ip_address(addr).is_private:
                return addr
    except OSError:
        pass
    return "127.0.0.1"


async def publish_status(status, result):
    # Windows readers can briefly hold a non-delete-sharing handle. Losing a
    # heartbeat must never tear down live client connections.
    temp=status.with_suffix(".tmp")
    try:
        temp.write_text(json.dumps(result),encoding="utf8")
        for delay in (0,.015,.05,.15):
            if delay:
                await asyncio.sleep(delay)
            try:
                os.replace(temp,status)
                return True
            except PermissionError:
                continue
    except OSError:
        pass
    return False


def configure_models(home, runtime):
    """Follow the desktop's online, bundled and preserved model locations."""
    models = home / "models"
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        models = Path(os.environ["LOCALAPPDATA"]) / "com.heterokb.desktop/models"
    candidates = {
        "HKB_E5_MODEL": (models / "e5-614241f6", runtime / "model", models / "legacy-e5-614241f6"),
        "HKB_VISION_MODEL": (runtime / "vision-model", runtime / "siglip2-ba1f3b0", models / "siglip2-ba1f3b0"),
        "HKB_NAFLEX_MODEL": (runtime / "siglip2-naflex-int8", models / "siglip2-naflex-int8"),
    }
    for key, folders in candidates.items():
        if key == "HKB_VISION_MODEL" and (models / "vision.disabled").exists():
            continue
        for folder in folders:
            if (folder / "tokenizer.json").is_file() and (key != "HKB_E5_MODEL" or (folder / "model.onnx").is_file()):
                os.environ.setdefault(key, str(folder))
                break


async def service(home,runtime,public,lan_port,managed=False,lan=True):
    from replica_store import guard
    from link import read_pool
    with guard(home), read_pool():
        return await _serve(home,runtime,public,lan_port,managed,lan)


def start_prebuilder(center):
    from federated_index import db
    from replica_warm import Prebuilder
    with db(center.registry, True) as c:
        paths = [center.path(key) for key, in c.execute("SELECT id FROM libraries WHERE mode!='off'")]
    center.prebuilder = Prebuilder()
    for path in paths:
        if path.is_file():
            center.prebuilder.schedule(path)


async def _serve(home,runtime,public,lan_port,managed,lan):
    home.mkdir(parents=True,exist_ok=True,mode=0o700)
    folder=home/"server-identity"
    if not folder.exists():
        identity(folder,"host")
    pem=(folder/"identity.pem").read_bytes()
    private=serialization.load_pem_private_key(pem[pem.index(b"-----BEGIN PRIVATE KEY"):],password=None)
    server_id=route_id(point(private.public_key()))
    origin,port=coordinates(public)
    import native
    native.configure(runtime)
    engine=runtime/("kb.exe" if os.name=="nt" else "kb")
    state=home/"mcp-server/access"
    child=await asyncio.create_subprocess_exec(str(engine),"remote","serve","--state",str(state),
                    "--listen","127.0.0.1:0","--lifetime","stdin",stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,
                    creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    tasks=[]
    listener=None
    center=None
    status=home/"sharing-status.json"
    stop=asyncio.Event()
    inbox = None
    if sys.platform.startswith("linux"):
        from peer_updates import Inbox
        inbox = Inbox(home)
    loop=asyncio.get_running_loop()
    if managed:
        def watch():
            try:
                # A synchronous ReadFile on the managed stdin pipe blocks
                # native DLL initialization. Poll for data or
                # parent disconnect without pinning the handle in a read.
                if os.name=="nt":
                    import _winapi
                    import msvcrt
                    handle=msvcrt.get_osfhandle(sys.stdin.fileno())
                    while not _winapi.PeekNamedPipe(handle,0)[0]:
                        time.sleep(.2)
                else:
                    os.read(sys.stdin.fileno(),1)
            except OSError:
                pass
            finally:
                loop.call_soon_threadsafe(stop.set)
        threading.Thread(target=watch,daemon=True).start()
    try:
        line=await asyncio.wait_for(child.stderr.readline(),20)
        apiport=int(line.strip().rsplit(b":",1)[-1])
        async def drain():
            while await child.stderr.read(4096):
                pass
        tasks.append(asyncio.create_task(drain()))
        args=options(folder,apiport)
        from federation import Center, maintain
        configure_models(home, runtime)
        center=args.center=Center(home)
        args.center.runtime=runtime
        start_prebuilder(center)
        from center_storage import scheduler
        tasks.append(asyncio.create_task(scheduler(args.center)))
        tasks.append(asyncio.create_task(maintain(home)))
        def start(address,n):
            cfg=dict(automatic=True,route=server_id,private=private,role="host",gateway=address,port=n,online=False)
            tasks.append(asyncio.create_task(control(cfg,args)))
            return cfg
        master=start(origin,port)
        addr=local_ip()
        local=None
        if lan:
            try:
                listener=await asyncio.start_server(Gateway({},True).handle,addr,lan_port,limit=4096)
                local=start(addr,listener.sockets[0].getsockname()[1])
            except OSError:
                pass
        last=None
        while child.returncode is None and not stop.is_set():
            if inbox and inbox.package.exists() and await offload(inbox.pending):
                # Return only after the normal shutdown path has drained the
                # server, closed the database workers and released listeners.
                return inbox
            result=dict(server_id=server_id,alias=short_id(server_id),online=master["online"],gateway=public,
                        lan=f"{addr}:{local['port']}" if local and local["online"] and addr!="127.0.0.1" else "",
                        updated=time.time(),pid=os.getpid())
            await publish_status(status,result)
            if not managed and (result["online"],result["lan"])!=last:
                print("Server ID",short_id(server_id),"Gateway",public if master["online"] else "connecting","LAN",result["lan"],flush=True)
                last=result["online"],result["lan"]
            await asyncio.sleep(1)
    finally:
        if listener:
            listener.close()
        with contextlib.suppress(OSError):
            status.unlink(missing_ok=True)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
        # Finish active peer cleanup before asyncio.run tears down the event loop.
        pending=asyncio.all_tasks()-{asyncio.current_task()}
        if pending:
            await asyncio.wait(pending,timeout=.5)
        if center is not None and center.prebuilder:
            await offload(center.prebuilder.close)
        child.stdin.close()
        if child.returncode is None:
            await asyncio.wait_for(child.wait(),5)
