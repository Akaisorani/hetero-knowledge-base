"""Sign locally, stage by hash, or finish a stable GitHub and sas207 release."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import runpy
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


def promote(candidate, session, number, directory, expected):
    """Only expose a complete release for the checked-out tag. Safe to retry."""
    api = candidate["API"]
    require = candidate["require"]
    tag = "v" + updates.VERSION

    def get(path):
        response = session.get(api + path, timeout=30, allow_redirects=False)
        require(response.status_code == 200, f"GET {path}: HTTP {response.status_code}")
        return response.json()

    target = get("/git/ref/tags/" + tag)["object"]
    if target["type"] == "tag":
        target = get("/git/tags/" + target["sha"])["object"]
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    require(target["type"] == "commit" and target["sha"] == head, f"HEAD differs from {tag}")
    route = f"/releases/{number}"
    release = get(route)
    require(release["tag_name"] == tag and not release["prerelease"], "Wrong tag or prerelease")
    assets = {item["name"]: item for item in release["assets"]}
    require(assets.keys() == expected.keys(), "Incomplete or unexpected GitHub release files")
    for name, sha in expected.items():
        candidate["Draft"].check(assets[name], directory / name, sha)

    latest = get("/releases/latest")
    if latest["id"] != number:
        require(updates.version(latest["tag_name"].removeprefix("v")) < updates.version(updates.VERSION),
                "Refusing to replace a newer or conflicting GitHub release")
        response = session.patch(api + route, json={"draft": False, "make_latest": "true"},
                                 timeout=60, allow_redirects=False)
        require(response.status_code == 200, f"Publish failed: HTTP {response.status_code}")
        latest = get("/releases/latest")
    require(latest["id"] == number and latest["tag_name"] == tag, f"GitHub Latest is not {tag}")


def publish(directory, raw, files, promote_github=None):
    old = remote("if test -f updates.json; then cat updates.json; fi")
    if old != raw:
        if old and updates.version(updates.verify(old, "windows")["version"]) >= updates.version(updates.VERSION):
            raise ValueError("Increase desktop version before publishing")
        for item in files.values():
            stage(directory / item["file"], item["sha256"])
        sha = hashlib.sha256(raw).hexdigest()
        subprocess.run(["scp", str(directory / "updates.json"), f"sas207:{REMOTE}/{sha}.json"], check=True)
    if promote_github:
        promote_github()
    if old != raw:
        previous = hashlib.sha256(old).hexdigest() if old else "-"
        subprocess.run(["ssh", "sas207", f"cd {REMOTE} && flock -x .publish.lock "
                        f"python3 - updates.json {previous} {sha}"],
                       input=Path(__file__).with_name("switch_update.py").read_bytes(), check=True)
    if promote_github:
        for source in updates.SOURCES:
            if updates.transfer(source) != raw:
                raise ValueError(f"{source} is not serving the verified updates.json. Retry --release.")
            print(f"{source} verified {updates.VERSION}", flush=True)


def release(directory, number, session=None):
    candidate = runpy.run_path(str(ROOT / "scripts/release-candidate.py"))
    candidate["versions"]()
    if session is None:
        session = candidate["github_session"]()
    expected = candidate["check_assets"](directory)
    raw = (directory / "updates.json").read_bytes()
    candidate["require"](hashlib.sha256(raw).hexdigest() == expected["updates.json"], "Manifest changed")
    files = {kind: updates.verify(raw, kind) for kind in updates.FILES}
    publish(directory, raw, files, lambda: promote(candidate, session, number, directory, expected))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--stage", choices=list(updates.FILES), action="append",
                      help="Stage only these assets, without changing the live version")
    mode.add_argument("--publish", action="store_true", help="Publish sas207 only")
    mode.add_argument("--release", type=int, metavar="ID",
                      help="Publish a complete signed release to GitHub Latest and sas207, then check both")
    args = parser.parse_args()
    if args.release is not None:
        if args.release <= 0:
            parser.error("--release needs a positive GitHub release ID")
        return release(args.directory, args.release)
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
    if args.publish:
        publish(args.directory, raw, files)


if __name__ == "__main__":
    main()
