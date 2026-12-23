"""Stable releases. Only the offline publisher holds the manifest signing key."""
import argparse
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import re
import ssl
import sys
import tarfile
import tempfile
import time
from urllib.parse import urlsplit, urljoin

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

VERSION = "1.6.0"
PUBLIC = bytes.fromhex("cba7727aff7ffc8272972a073411a00ae00e3afc2c59295e680df32ccc07fdfc")
PIN = "e1be896af7761861c4220b7b94fb81caa56a40614954736d3233098f4ff6355b"
HOST = "hkb.akaisora.tech"
REPO = "https://github.com/Akaisorani/hetero-knowledge-base/releases/"
SOURCES = ("sas207", "github")
FILES = {
    "windows": "heterokb-windows-x64-{}-online-setup.exe",
    "linux": "heterokb-linux-x86_64-{}.tar.gz",
    "client": "heterokb-agent-linux.tar.gz",
}


def require(ok):
    if not ok:
        raise ValueError("Invalid update")


def version(text):
    require(re.fullmatch(r"(0|[1-9]\d{0,5})(\.(0|[1-9]\d{0,5})){2}", text, re.ASCII))
    return tuple(map(int, text.split(".")))


def verify(raw, kind):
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


def transfer(source, asset=None, destination=None):
    if source == "sas207":
        url = "https://" + HOST + "/desktop/" + (asset["sha256"] if asset else "updates.json")
    else:
        url = REPO + ("download/v" + asset["version"] + "/" + asset["file"]
                      if asset else "latest/download/updates.json")
    for _ in range(6):
        loc = urlsplit(url)
        allowed = {HOST} if source == "sas207" else {
            "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}
        require(loc.scheme == "https" and loc.hostname in allowed and loc.port in (None, 443))
        tls = ssl.create_default_context()
        if source == "sas207":
            # Private certificate. Pin the public key before sending any HTTP request.
            tls.check_hostname = False
            tls.verify_mode = ssl.CERT_NONE
        conn = http.client.HTTPSConnection(loc.hostname, context=tls, timeout=30 if asset else 7)
        try:
            conn.connect()
            if source == "sas207":
                cert = x509.load_der_x509_certificate(conn.sock.getpeercert(True))
                key = cert.public_key().public_bytes(serialization.Encoding.DER,
                                                     serialization.PublicFormat.SubjectPublicKeyInfo)
                require(hashlib.sha256(key).hexdigest() == PIN)
            conn.request("GET", loc.path + ("?" + loc.query if loc.query else ""),
                         headers={"User-Agent": "HeteroKB-Updater", "Accept-Encoding": "identity"})
            response = conn.getresponse()
            if response.status in (301, 302, 303, 307, 308) and source == "github":
                url = urljoin(url, response.getheader("Location"))
                continue
            require(response.status == 200)
            if not asset:
                return response.read(16385)
            digest = hashlib.sha256()
            size = 0
            with destination.open("wb") as out:
                while True:
                    block = response.read(262144)
                    if not block:
                        break
                    size += len(block)
                    require(size <= asset["bytes"])
                    digest.update(block)
                    out.write(block)
            require(size == asset["bytes"] and digest.hexdigest() == asset["sha256"])
            return
        finally:
            conn.close()
    raise ValueError("Redirect limit")


def sources(choice):
    return SOURCES if choice == "auto" else (choice,)


def check(kind, choice):
    for source in sources(choice):
        try:
            return dict(verify(transfer(source), kind), source=source)
        except Exception:
            continue
    raise RuntimeError("Update check failed")


def download(item, choice, directory):
    for source in sorted(sources(choice), key=lambda s: s != item["source"]):
        tmp = tempfile.NamedTemporaryFile(dir=directory, delete=False)
        tmp.close()
        path = Path(tmp.name)
        try:
            transfer(source, item, path)
            target = directory / item["file"]
            os.replace(path, target)
            return target
        except Exception:
            path.unlink(missing_ok=True)
    raise RuntimeError("Download or verification failed")


def install_linux(root, archive, kind):
    """Exchange dedicated bundle directories in one filesystem operation."""
    import ctypes
    import fcntl
    import shutil
    import subprocess
    require(root.is_absolute() and root.parent != root and root != Path.home())
    require(root.stat().st_uid == os.geteuid())
    if kind == "linux":
        require(platform.machine() == "x86_64" and (root / "SHA256SUMS").is_file())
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
            if kind == "linux":
                subprocess.run(["sha256sum", "--quiet", "-c", "SHA256SUMS"], cwd=stage, check=True)
                subprocess.run([stage / "kb", "--version"], check=True, timeout=30, stdout=subprocess.DEVNULL)
            stage.chmod(root.stat().st_mode & 0o777)
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.renameat2(-100, os.fsencode(stage), -100, os.fsencode(root), 2):
                raise OSError(ctypes.get_errno(), "Cannot atomically switch versions")
            stage = None
            return previous
        finally:
            if stage:
                shutil.rmtree(stage)


def bundle():
    root = Path(sys.argv[0]).resolve().parent
    return root, ("windows" if os.name == "nt" else
                  "linux" if (root / "bin/kb").is_file() else "client")


def notify():
    """Only interactive human invocations and the service log receive notices."""
    try:
        _, kind = bundle()
        cache = Path.home() / ".cache/heterokb"
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = cache / ("check-" + kind + ".json")
        if path.is_file() and 0 <= time.time() - path.stat().st_mtime < 21600:
            item = json.loads(path.read_bytes())
        else:
            item = check(kind, "auto")
            path.write_text(json.dumps(item))
        if version(item["version"]) > version(VERSION):
            print("Hetero KB " + item["version"] + " 可用 / available: kb-link update", file=sys.stderr)
    except Exception:
        pass


def run(argv):
    if argv == ["--notice"]:
        return notify()
    parser = argparse.ArgumentParser(prog="kb-link update")
    parser.add_argument("--source", choices=("auto", *SOURCES), default="auto")
    parser.add_argument("--check", action="store_true", help="Check without installing")
    parser.add_argument("--expect", help="Only install this exact version")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    root, kind = bundle()
    try:
        item = check(kind, args.source)
        result = dict(item, current=VERSION)
        if not args.check and item["newer"]:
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
        elif result.get("backup"):
            print("Updated to", item["version"], "· restart running services. Backup:", result["backup"])
        else:
            print(VERSION, "→", item["version"], item["source"],
                  "· kb-link update" if item["newer"] else "· up to date")
    except Exception:
        sys.exit("检查或安装更新失败，请核对网络、独立安装目录和权限 / Update failed; check network and dedicated installation directory.")

