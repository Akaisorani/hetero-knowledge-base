"""Run on sas207 via SSH under .publish.lock, in the releases directory."""
import base64
import hashlib
import json
from pathlib import Path
import re
import sys


def checked_sha(value):
    if not re.fullmatch("[a-f0-9]{64}", value):
        raise ValueError("Invalid release digest")
    return value


def packages(raw, android):
    doc = json.loads(raw)
    if android:
        return {checked_sha(doc["sha256"]) + ".apk": doc["bytes"]} if doc.get("code") else {}
    files = json.loads(base64.b64decode(doc["data"], validate=True))["files"]
    return {checked_sha(item["sha256"]): item["bytes"] for item in files.values()}


def switch(root, name, previous, digest):
    if name not in ("current.json", "updates.json"):
        raise ValueError("Unknown manifest")
    android = name == "current.json"
    live = root / name
    old = live.read_bytes() if live.exists() else None
    if (hashlib.sha256(old).hexdigest() if old is not None else "-") != previous:
        raise ValueError("Live manifest changed during upload")
    staged = root / (checked_sha(digest) + ".json")
    raw = staged.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Invalid staged manifest")
    new = packages(raw, android)
    if not new:
        raise ValueError("Empty release")
    # Only retire files from the replaced manifest. Other uploads may be staged.
    retired = packages(old, android).keys() - new.keys() if old is not None else set()
    if android:
        for paused in root.glob("paused-*.json"):
            retired.difference_update(packages(paused.read_bytes(), True))
    for filename, size in new.items():
        sha = filename[:64]
        path = root / (sha + ".part" if android else filename)
        if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
            raise ValueError(f"Missing or incomplete package {filename}")
        with path.open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != sha:
                raise ValueError(f"Invalid package {filename}")
        if android:
            path.chmod(0o644)
            path.replace(root / filename)
    staged.chmod(0o644)
    staged.replace(live)
    for filename in sorted(retired):
        try:
            (root / filename).unlink(missing_ok=True)
        except OSError as exc:
            print(f"Published, but cleanup failed for {filename}: {exc}", file=sys.stderr)


if __name__ == "__main__":
    switch(Path.cwd(), *sys.argv[1:])
