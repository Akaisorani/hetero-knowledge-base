"""Stable releases. Only the offline publisher holds the manifest signing key."""
import argparse
import base64
import hashlib
import http.client
import json
import logging
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from urllib.parse import urlsplit, urljoin

from notices import VERSION, bundle, linux_kind, require, version

PUBLIC = bytes.fromhex("cba7727aff7ffc8272972a073411a00ae00e3afc2c59295e680df32ccc07fdfc")
PIN = "e1be896af7761861c4220b7b94fb81caa56a40614954736d3233098f4ff6355b"
HOST = "hkb.akaisora.tech"
REPO = "https://github.com/Akaisorani/hetero-knowledge-base/releases/"
SOURCES = ("sas207", "github")
CONNECT_TIMEOUT = 8
DOWNLOAD_TIMEOUT = 30
log = logging.getLogger("hkb.update")
FILES = {
    "windows": "heterokb-windows-x64-{}-online-setup.exe",
    "linux": "heterokb-linux-x86_64-{}.tar.gz",
    "linux-aarch64": "heterokb-linux-aarch64-{}.tar.gz",
    "client": "heterokb-agent-linux.tar.gz",
}


def verify(raw, kind):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    require(len(raw) <= 16384)
    envelope = json.loads(raw)
    payload = base64.b64decode(envelope["data"], validate=True)
    Ed25519PublicKey.from_public_bytes(PUBLIC).verify(
        base64.b64decode(envelope["signature"], validate=True), payload)
    doc = json.loads(payload)
    require(doc["product"] == "heterokb" and doc["schema"] == 1)
    number = doc["version"]
    version(number)
    asset = doc["files"][kind]
    require(re.fullmatch("[a-f0-9]{64}", asset["sha256"]))
    require(type(asset["bytes"]) is int and 0 < asset["bytes"] <= 2_000_000_000)
    require(asset["file"] == FILES[kind].format(number))
    return {**asset, "version": number, "newer": version(number) > version(VERSION)}


def proxy_for(host):
    # A lone NO_PROXY must not hide the Windows manual proxy.
    env = urllib.request.getproxies_environment()
    if urllib.request.proxy_bypass_environment(host + ":443", env):
        return "no_proxy", None
    for key in ("https", "http", "all"):
        if env.get(key):
            return key + "_proxy", env[key]
    if sys.platform == "win32":
        proxy = urllib.request.getproxies_registry().get("https")
        if proxy:
            if urllib.request.proxy_bypass_registry(host):
                return "windows-bypass", None
            return "windows", proxy
    return "direct", None


class UpdateConnection(http.client.HTTPSConnection):
    # http.client combines TCP, CONNECT and TLS in connect(). Track the
    # tunnel boundary even on Python versions without proxy response headers.
    stage = "TCP"

    def _tunnel(self):
        self.stage = "CONNECT"
        super()._tunnel()
        self.stage = "CONNECT-200/TLS"


def connection(host, proxy, tls):
    if not proxy:
        return UpdateConnection(host, timeout=CONNECT_TIMEOUT, context=tls)
    address = urlsplit(proxy if "://" in proxy else "http://" + proxy)
    require(address.scheme == "http" and address.hostname and address.username is None
            and address.path in ("", "/") and not address.query and not address.fragment
            and address.port != 0)
    conn = UpdateConnection(address.hostname, address.port or 80, timeout=CONNECT_TIMEOUT, context=tls)
    conn.set_tunnel(host, 443, headers={"Host": host + ":443"})
    return conn


def reason(exc):
    # Never echo a proxy URL, signed redirect, HTTP reason phrase or local path.
    if isinstance(exc, socket.gaierror):
        return "DNS"
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, ssl.SSLCertVerificationError):
        return f"certificate-{getattr(exc, 'verify_code', 'invalid')}"
    if isinstance(exc, ssl.SSLError) and getattr(exc, "reason", None):
        return exc.reason
    if isinstance(exc, OSError):
        match = re.match(r"Tunnel connection failed: (\d{3})\b", str(exc))
        if match:
            return "HTTP-" + match[1]
        if exc.errno:
            return f"{type(exc).__name__}-{exc.errno}"
    return type(exc).__name__


class SizeMismatch(ValueError):
    pass


class SHA256Mismatch(ValueError):
    pass


def save_package(response, asset, destination):
    digest = hashlib.sha256()
    size = 0
    with destination.open("wb") as out:
        while block := response.read(262144):
            size += len(block)
            if size > asset["bytes"]:
                raise SizeMismatch
            digest.update(block)
            out.write(block)
    if size != asset["bytes"]:
        raise SizeMismatch
    if digest.hexdigest() != asset["sha256"]:
        raise SHA256Mismatch


def transfer(source, asset=None, destination=None):
    if source == "sas207":
        url = "https://" + HOST + "/desktop/" + (asset["sha256"] if asset else "updates.json")
    else:
        url = REPO + ("download/v" + asset["version"] + "/" + asset["file"]
                      if asset else "latest/download/updates.json")
    kind = "package" if asset else "manifest"
    for _ in range(6):
        loc = urlsplit(url)
        allowed = {HOST} if source == "sas207" else {
            "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}
        if not (loc.scheme == "https" and loc.hostname in allowed and loc.port in (None, 443)
                and loc.username is None):
            log.info("%s %s redirect rejected", source, kind)
            raise ValueError("Invalid update URL")
        host = loc.hostname
        start = time.monotonic()
        route, stage, conn = "unknown", "proxy-config", None
        try:
            route, proxy = proxy_for(host)
            tls = ssl.create_default_context()
            if source == "sas207":
                # Private certificate. Pin the public key before sending any HTTP request.
                tls.check_hostname = False
                tls.verify_mode = ssl.CERT_NONE
            conn = connection(host, proxy, tls)
            stage = "connect"
            conn.connect()
            log.debug("%s %s %s:443 via=%s %s%s %.2fs", source, kind, host, route,
                      "CONNECT-200 " if proxy else "", conn.sock.version(), time.monotonic() - start)
            if source == "sas207":
                from cryptography import x509
                from cryptography.hazmat.primitives import serialization
                stage = "SPKI"
                cert = x509.load_der_x509_certificate(conn.sock.getpeercert(True))
                key = cert.public_key().public_bytes(serialization.Encoding.DER,
                                                     serialization.PublicFormat.SubjectPublicKeyInfo)
                require(hashlib.sha256(key).hexdigest() == PIN)
            stage = "HTTP"
            conn.sock.settimeout(DOWNLOAD_TIMEOUT if asset else CONNECT_TIMEOUT)
            conn.request("GET", loc.path + ("?" + loc.query if loc.query else ""),
                         headers={"Host": host, "User-Agent": "HeteroKB-Updater", "Accept-Encoding": "identity"})
            response = conn.getresponse()
            stage = f"HTTP-{response.status}"
            log.debug("%s %s %s %s", source, kind, host, stage)
            if response.status in (301, 302, 303, 307, 308) and source == "github":
                location = response.getheader("Location")
                require(location)
                url = urljoin(url, location)
                continue
            require(response.status == 200)
            stage = "read"
            if not asset:
                return response.read(16385)
            stage = "download"
            save_package(response, asset, destination)
            log.debug("%s package SHA256 OK %.2fs", source, time.monotonic() - start)
            return
        except Exception as exc:
            if stage == "connect":
                stage = conn.stage
                if not proxy and conn.sock is not None:
                    stage = "TLS"
            log.info("%s %s %s:443 via=%s %s %s %.2fs", source, kind, host, route,
                     stage, reason(exc), time.monotonic() - start)
            raise
        finally:
            if conn:
                conn.close()
    log.info("%s %s redirect limit", source, kind)
    raise ValueError("Redirect limit")


def sources(choice):
    return SOURCES if choice == "auto" else (choice,)


def check(kind, choice):
    for source in sources(choice):
        try:
            raw = transfer(source)
        except Exception:
            continue
        try:
            return dict(verify(raw, kind), source=source)
        except Exception as exc:
            log.info("%s manifest verification %s", source, reason(exc))
    raise RuntimeError("Update check failed")


def matches(path, item):
    """A cached name alone is never evidence of a verified package."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size != item["bytes"]:
            return False
        digest = hashlib.sha256()
        with path.open("rb") as src:
            for block in iter(lambda: src.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest() == item["sha256"]
    except OSError:
        return False


def download(item, choice, directory):
    target = directory / item["file"]
    if matches(target, item):
        return target
    for source in sorted(sources(choice), key=lambda s: s != item["source"]):
        tmp = tempfile.NamedTemporaryFile(dir=directory, prefix=".hkb-part-", delete=False)
        tmp.close()
        path = Path(tmp.name)
        try:
            transfer(source, item, path)
            os.replace(path, target)
            return target
        except Exception:
            path.unlink(missing_ok=True)
    raise RuntimeError("Download or verification failed")


def install_linux(root, archive, kind, expected_version=None):
    """Exchange dedicated bundle directories in one filesystem operation."""
    import ctypes
    import fcntl
    import shutil
    require(root.is_absolute() and root.parent != root and root != Path.home())
    require(root.stat().st_uid == os.geteuid())
    if kind != "client":
        require(kind == linux_kind() and (root / "SHA256SUMS").is_file())
        known = {line.split("  ./", 1)[1] for line in
                 (root / "SHA256SUMS").read_text().splitlines() if "  ./" in line}
        known.add("SHA256SUMS")
    else:
        known = {"kb-link", "dsh-heterokb.tgz"}
    with (root / "kb-link").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Keep unrelated files, credentials and user data out of the swap.
        for p in root.rglob("*"):
            require(not p.is_symlink() and (p.is_dir() or str(p.relative_to(root)) in known))
        stage = Path(tempfile.mkdtemp(prefix=".hkb-next-", dir=root.parent))
        previous = stage
        try:
            with tarfile.open(archive, "r:gz") as bundle:
                total = 0
                for entry in bundle:
                    name = Path(entry.name)
                    require(not name.is_absolute() and ".." not in name.parts)
                    if entry.isdir():
                        continue
                    require(entry.isfile() and name.parts and entry.size >= 0)
                    total += entry.size
                    require(total < 4_000_000_000)
                    file = stage / name
                    file.parent.mkdir(parents=True, exist_ok=True)
                    with bundle.extractfile(entry) as src, file.open("xb") as out:
                        shutil.copyfileobj(src, out)
                    file.chmod(0o755 if entry.mode & 0o111 else 0o644)
            require((stage / "dsh-heterokb.tgz").is_file())
            subprocess.run([stage / "kb-link", "--help"], check=True, stdout=subprocess.DEVNULL, timeout=20)
            if kind != "client":
                subprocess.run(["sha256sum", "--quiet", "-c", "SHA256SUMS"], cwd=stage, check=True)
                engine = subprocess.check_output([stage / "kb", "--version"], timeout=30, text=True)
                if expected_version:
                    link = subprocess.check_output([stage / "kb-link", "--version"], timeout=30, text=True)
                    require(link.strip() == "HKB Link " + expected_version and engine.strip() == "kb " + expected_version)
            stage.chmod(root.stat().st_mode & 0o777)
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.renameat2(-100, os.fsencode(stage), -100, os.fsencode(root), 2):
                raise OSError(ctypes.get_errno(), "Cannot atomically switch versions")
            stage = None
            return previous
        finally:
            if stage:
                shutil.rmtree(stage)


def run(argv):
    parser = argparse.ArgumentParser(prog="kb-link update")
    parser.add_argument("--source", choices=("auto", *SOURCES), default="auto")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Check without installing")
    mode.add_argument("--verify-download", action="store_true",
                      help="Download and verify the full stable package in temporary storage without installing")
    parser.add_argument("--verbose", action="store_true", help="Show update connection stages on stderr")
    parser.add_argument("--expect", help="Only install this exact version")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--home", type=Path, default=Path(os.getenv("LOCALAPPDATA", str(Path.home()/".local/share")))/"com.heterokb.desktop")
    peer = parser.add_mutually_exclusive_group()
    peer.add_argument("--peers", choices=("off","check","download","auto","status","install"),
                      help="Linux center: configure or inspect signed updates from connected desktops")
    peer.add_argument("--relay", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.peers or args.relay:
        if args.expect or args.check or args.verify_download:
            parser.error("do not combine peer mode with direct update flags")
        from peer_updates import command
        try:
            return command(args)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            sys.exit("中转更新失败，请检查版本、目录权限和剩余空间")
    if args.verify_download and args.expect is not None:
        parser.error("--verify-download cannot be used with --expect")
    logging.basicConfig(format="HKB update %(message)s")
    log.setLevel(logging.DEBUG if args.verbose else logging.INFO)
    try:
        root, kind = bundle()
        item = check(kind, args.source)
        result = dict(item, current=VERSION)
        if args.verify_download:
            with tempfile.TemporaryDirectory(prefix="hkb-update-check-") as directory:
                download(item, args.source, Path(directory))
            result["download_verified"] = True
        elif not args.check and item["newer"]:
            if args.expect and args.expect != item["version"]:
                raise ValueError("Release changed")
            if kind == "windows":
                require(args.expect and args.json)
                directory = Path(os.environ["LOCALAPPDATA"]) / "com.heterokb.desktop/updates"
                directory.mkdir(parents=True, exist_ok=True)
                download(item, args.source, directory)
            else:
                require(sys.platform.startswith("linux") and Path(sys.argv[0]).resolve() == root / "kb-link")
                with tempfile.TemporaryDirectory() as directory:
                    path = download(item, args.source, Path(directory))
                    result["backup"] = str(install_linux(root, path, kind))
        if args.json:
            print(json.dumps(result))
        elif args.verify_download:
            print("Verified", item["file"], item["bytes"], "bytes, SHA256", item["sha256"])
        elif result.get("backup"):
            print("Updated to", item["version"], "· restart running services. Backup:", result["backup"])
        else:
            print(VERSION, "→", item["version"], item["source"],
                  "· kb-link update" if item["newer"] else "· up to date")
    except Exception:
        sys.exit("检查或安装更新失败，请核对网络、独立安装目录和权限 / Update failed; check network and dedicated installation directory.")

