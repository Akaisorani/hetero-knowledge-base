"""Sign stable desktop updates locally. Stage by hash, switch the manifest last."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "integrations/link"))
import updates
from hub import protect

REMOTE = "/opt/heterokb-updates/releases"


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def remote(command):
    return subprocess.check_output(["ssh", "sas207", f"cd {REMOTE} && {command}"])


def stage(path, sha):
    if remote(f"if test -f {sha}; then sha256sum {sha}; fi").startswith(sha.encode()):
        return
    subprocess.run(["scp", str(path), f"sas207:{REMOTE}/{sha}.part"], check=True)
    remote(f"echo '{sha}  {sha}.part' | sha256sum -c - && chmod 644 {sha}.part && mv {sha}.part {sha}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--stage", choices=list(updates.FILES), action="append",
                      help="Stage only these assets, without changing the live version")
    mode.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    files = {}
    for kind in args.stage or updates.FILES:
        name = updates.FILES[kind].format(updates.VERSION)
        path = args.directory / name
        sha = digest(path)
        files[kind] = dict(file=name, bytes=path.stat().st_size, sha256=sha)
        print(kind, sha, flush=True)
        if args.stage:
            stage(path, sha)
    if args.stage:
        return
    if os.name != "nt":
        parser.error("Signing requires the Windows account that owns the DPAPI key")
    key = Ed25519PrivateKey.from_private_bytes(
        protect((ROOT / ".local/update-signing.dpapi").read_bytes(), decrypt=True))
    payload = json.dumps(dict(product="heterokb", schema=1, version=updates.VERSION, files=files),
                         sort_keys=True, separators=(",", ":")).encode()
    raw = json.dumps(dict(data=base64.b64encode(payload).decode(),
                          signature=base64.b64encode(key.sign(payload)).decode())).encode()
    for kind in files:
        updates.verify(raw, kind)
    manifest = args.directory / "updates.json"
    manifest.write_bytes(raw)
    if not args.publish:
        return
    old = remote("if test -f updates.json; then cat updates.json; fi")
    if old == raw:
        return
    if old and not updates.version(updates.verify(old, "windows")["version"]) < updates.version(updates.VERSION):
        raise ValueError("Increase desktop version before publishing")
    for item in files.values():
        stage(args.directory / item["file"], item["sha256"])
    sha = digest(manifest)
    subprocess.run(["scp", str(manifest), f"sas207:{REMOTE}/{sha}.json"], check=True)
    guard = (f"echo '{hashlib.sha256(old).hexdigest()}  updates.json' | sha256sum -c -"
             if old else "test ! -e updates.json")
    remote(f"(flock -x 9 && {guard} && echo '{sha}  {sha}.json' | sha256sum -c - && "
           f"chmod 644 {sha}.json && mv {sha}.json updates.json) 9>.publish.lock")


if __name__ == "__main__":
    main()
