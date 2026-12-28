"""Opt-in transfer of signed HKB Linux releases over an existing center grant.

Peers can offer the official manifest and sequential bytes, never an executable
command, a URL, an installation directory, or an installation policy.
"""
import base64
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time

from hub import Hub, Problem, center_call, require, service_state
import updates

BLOCK = 512 * 1024
MODES = ("off", "check", "download", "auto")
_LOCK = threading.Lock()


def write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def verified(raw, kind):
    try:
        return updates.verify(raw, kind)
    except Exception as exc:
        raise Problem("更新清单签名、平台或内容无效") from exc


class Inbox:
    def __init__(self, home):
        self.root = home / "peer-updates"
        self.policy = self.root / "policy"
        self.manifest = self.root / "updates.json"
        self.package = self.root / "package"
        self.part = self.root / "partial"
        self.failed = self.root / "failed"
        self.backup = self.root / "previous"

    def mode(self):
        if self.policy.is_file():
            mode = self.policy.read_text().strip()
            if mode in MODES:
                return mode
        return "off"

    def configure(self, mode):
        require(mode in MODES)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        write(self.policy, mode.encode())
        self.failed.unlink(missing_ok=True)

    def current(self, kind):
        if self.manifest.is_file():
            return verified(self.manifest.read_bytes(), kind)
        return None

    def status(self, kind):
        mode = self.mode()
        info = dict(mode=mode, current=updates.VERSION, kind=kind)
        if self.backup.exists():
            info["backup"] = self.backup.read_text()
        item = self.current(kind)
        if item:
            info.update(version=item["version"], bytes=item["bytes"])
            info["state"] = ("current" if not item["newer"] else "install_failed" if self.failed.exists()
                             else "ready" if self.package.exists() else "receiving" if self.part.exists()
                             else "available")
            if self.part.exists():
                info["received"] = self.part.stat().st_size
        return info

    def receive(self, args):
        if not sys.platform.startswith("linux") or self.mode() == "off":
            return {"mode":"off"}
        _, kind = updates.bundle()
        require(kind in ("linux", "linux-aarch64"))
        with _LOCK:
            mode = self.mode()
            require(mode != "off")
            step = args["step"]
            if step == "status":
                return dict(mode=mode, kind=kind, current=updates.VERSION)
            item = self.current(kind)
            if step == "manifest":
                require(isinstance(args["raw"], str) and len(args["raw"]) <= 22000)
                raw = base64.b64decode(args["raw"], validate=True)
                candidate = verified(raw, kind)
                if not candidate["newer"]:
                    return {"state":"current"}
                if item and candidate["sha256"] != item["sha256"]:
                    require(updates.version(candidate["version"]) > updates.version(item["version"]))
                if not item or candidate["sha256"] != item["sha256"]:
                    self.part.unlink(missing_ok=True)
                    self.package.unlink(missing_ok=True)
                    self.failed.unlink(missing_ok=True)
                    write(self.manifest, raw)
                if mode == "check" or self.package.exists():
                    return {"state":"ready" if self.package.exists() else "available"}
                offset = self.part.stat().st_size if self.part.exists() else 0
                require(shutil.disk_usage(self.root).free >= candidate["bytes"] - offset + 64*1024*1024)
                if offset == candidate["bytes"]:
                    return self.finish(candidate)
                return {"offset":offset}
            require(step == "block" and mode in ("download", "auto") and item and item["newer"])
            require(args["sha256"] == item["sha256"] and not self.package.exists())
            offset = self.part.stat().st_size if self.part.exists() else 0
            require(type(args["offset"]) is int and args["offset"] == offset < item["bytes"])
            require(isinstance(args["data"], str) and len(args["data"]) <= 4*((BLOCK+2)//3))
            block = base64.b64decode(args["data"], validate=True)
            require(len(block) == min(BLOCK, item["bytes"] - offset))
            with self.part.open("ab") as out:
                out.write(block)
            if offset + len(block) == item["bytes"]:
                return self.finish(item)
            return {"offset":offset + len(block)}

    def finish(self, item):
        if not updates.matches(self.part, item):
            self.part.unlink(missing_ok=True)
            raise Problem("中转包校验失败")
        os.replace(self.part, self.package)
        return {"state":"ready"}

    def pending(self):
        # Reserve one attempt before shutting down. A stale or unreadable
        # inbox must never put the running service into a restart loop.
        with _LOCK:
            try:
                if not self.package.exists() or self.failed.exists() or self.mode() != "auto":
                    return False
                root, kind = updates.bundle()
                if kind not in ("linux", "linux-aarch64") or Path(sys.argv[0]).resolve() != root / "kb-link":
                    return False
                item = self.current(kind)
                if not item or not item["newer"]:
                    return False
                write(self.failed, item["sha256"].encode())
                return True
            except (Problem, OSError, ValueError):
                return False

    def install(self, automatic=False):
        root, kind = updates.bundle()
        with _LOCK:
            if automatic and (not self.failed.exists() or self.mode() != "auto"):
                return
            require(self.mode() in ("download","auto"))
            item = self.current(kind)
            require(item and item["newer"] and kind in ("linux","linux-aarch64"), "无可安装的新版本")
            if automatic:
                require(self.failed.read_text() == item["sha256"])
            else:
                write(self.failed, item["sha256"].encode())
            if not updates.matches(self.package, item):
                self.package.unlink(missing_ok=True)
                raise Problem("更新包不完整或校验失败")
            backup = updates.install_linux(root, self.package, kind, item["version"])
            write(self.backup, os.fsencode(backup))
            self.package.unlink(missing_ok=True)
            self.failed.unlink(missing_ok=True)
            return backup


def relay_one(src, choice, cache, active):
    from network import using_gateway

    def send(**args):
        require(active(), "已取消中转")
        return center_call(src, "peer_update", args)

    peer = send(step="status")
    if peer.get("mode") not in ("check","download","auto"):
        return "disabled"
    kind = peer["kind"]
    require(kind in ("linux","linux-aarch64"))
    for source in updates.sources(choice):
        try:
            raw = updates.transfer(source)
            item = dict(verified(raw, kind), source=source)
            break
        except Exception:
            continue
    else:
        raise Problem("无法取得有效的更新清单")
    response = send(step="manifest",raw=base64.b64encode(raw).decode())
    if "offset" not in response or peer["mode"] == "check":
        return response.get("state")
    cache = cache / kind
    cache.mkdir(parents=True, mode=0o700, exist_ok=True)
    for abandoned in cache.glob(".hkb-part-*"):
        try:
            abandoned.unlink(missing_ok=True)
        except PermissionError:
            pass  # still open in another desktop
    package = updates.download(item, choice, cache)
    # Retain at most one verified version per architecture.
    for old in cache.glob("heterokb-linux-*.tar.gz"):
        if old != package:
            old.unlink(missing_ok=True)
    offset = response["offset"]
    require(type(offset) is int and 0 <= offset < item["bytes"])
    with package.open("rb") as f:
        f.seek(offset)
        while offset < item["bytes"]:
            block = f.read(BLOCK)
            require(block)
            reply = send(step="block", sha256=item["sha256"], offset=offset,
                         data=base64.b64encode(block).decode())
            offset += len(block)
            if offset < item["bytes"]:
                require(reply["offset"] == offset)
                # Leave the majority of a fallback gateway's shared 16 MiB
                # minute budget for interactive calls. Direct LAN is unmetered.
                if using_gateway(src["url"]):
                    time.sleep(7)
            else:
                require(reply.get("state") == "ready")
    return "ready"


def relay(home, choice):
    # One extra process per desktop, never on the normal search or sync queue.
    due = {}
    while True:
        hosts = {}
        try:
            for device, src in Hub(home,home).sources.items():
                if (src.get("center") and not src.get("personal") and not src.get("agent_only")
                        and src["url"].startswith("kb://")):
                    hosts.setdefault(src["host_id"], (device,src))
        except Exception:
            time.sleep(10)
            continue
        for host, (device,src) in hosts.items():
            if due.get(device, 0) > time.monotonic():
                continue
            try:
                def active():
                    return Hub(home,home).sources.get(device) == src
                status = relay_one(src, choice, home/"relay-cache", active)
                delay = 60 if status == "disabled" else 21600
            except Exception:
                delay = 10
            due[device] = time.monotonic()+delay
        time.sleep(15)


def restart(inbox):
    import native
    import network
    network.shutdown()
    for worker in (native.replica, native.control, native.storage, native.sync):
        worker.close()
    launcher = Path(sys.argv[0]).resolve()
    cwd = Path.cwd()
    try:
        previous = inbox.install(automatic=True)
        if previous:
            if cwd.is_relative_to(launcher.parent):
                os.chdir(cwd if cwd.is_dir() else launcher.parent)
            print("HKB updated. Previous installation:", previous, flush=True)
    except Exception as exc:
        # Reopen the previous working bundle. Suppress further automatic
        # attempts until the operator re-enables them or a newer release arrives.
        print("HKB update failed:", type(exc).__name__, file=sys.stderr, flush=True)
    os.execv(launcher, [str(launcher), *sys.argv[1:]])


def command(args):
    if args.relay:
        return relay(args.home, args.source)
    root, kind = updates.bundle()
    require(sys.platform.startswith("linux") and kind in ("linux","linux-aarch64"),
            "中转接收需在 Linux 完整节点上配置")
    inbox = Inbox(args.home)
    if args.peers in MODES:
        inbox.configure(args.peers)
    elif args.peers == "install":
        require(not service_state(args.home), "请先停止服务再手动安装")
        inbox.install()
    print(json.dumps(inbox.status(kind), ensure_ascii=False, indent=2))
