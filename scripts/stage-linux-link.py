"""Stage the full Linux node's private CPython and pinned wheels, on Windows or Linux."""

import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from urllib.request import urlopen
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
PYTHON = "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.12.16%2B20261215-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"
PYTHON_SHA = "482ab7e324d42b0701f9ae88a8a86e9591b84a9a89d69e91d760796474609aad"
LOCK = ROOT / "integrations/link/linux-x86_64-wheels.sha256"


def verify(path, expected):
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected:
            raise ValueError(f"Unexpected digest for {path.name}")


def stage(root, cache, offline):
    wheels = cache / "wheels"
    wheels.mkdir(exist_ok=True, parents=True)
    archive = cache / "python.tar.gz"
    if not archive.exists() and not offline:
        with urlopen(PYTHON, timeout=120) as remote, archive.open("xb") as f:
            shutil.copyfileobj(remote, f)
    verify(archive, PYTHON_SHA)
    pins = [line.split() for line in LOCK.read_text().splitlines()]
    if not offline and any(not (wheels / name).exists() for _, name in pins):
        requirements = cache / "linux-link.txt"
        requirements.write_text(
            "".join(
                f"{name.split('-')[0]}=={name.split('-')[1]} --hash=sha256:{sha}\n" for sha, name in pins
            )
        )
        platforms = [f"--platform=manylinux_2_{n}_x86_64" for n in range(17, 40)]
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "download",
                "--dest",
                wheels,
                "--no-deps",
                "--require-hashes",
                "--only-binary=:all:",
                "--implementation=cp",
                "--python-version=3.12",
                "--abi=cp312",
                "--abi=abi3",
                "--abi=none",
                "--platform=manylinux2014_x86_64",
                *platforms,
                "-r",
                requirements,
            ],
            check=True,
        )
    for sha, name in pins:
        verify(wheels / name, sha)
    # No symlinks or bytecode. The updater checks every file and rejects extra files.
    with tarfile.open(archive) as src:
        for entry in src:
            name = entry.name
            if not entry.isfile() or "/site-packages/" in name or name.endswith(".pyc"):
                continue
            if name.startswith("python/lib/") or name == "python/bin/python3.12":
                src.extract(entry, root, filter="data")
    (root / "python/bin/python3.12").chmod(0o755)
    dest = root / "federation-packages"
    dest.mkdir()
    for _, name in pins:
        with ZipFile(wheels / name) as z:
            members = z.namelist()
            if any(".data/" in f for f in members):
                raise ValueError("Wheel requires an installation scheme: " + name)
            z.extractall(dest, members=members)
    # Prefix the zipapp with a launcher. argv[0] remains kb-link for update and install.
    target = root / "kb-link"
    with target.open("xb") as stream:
        stream.write(
            b'#!/bin/sh\nset -eu\nbase=$(CDPATH="" cd -- "$(dirname "$0")" && pwd)\nexec "$base/python/bin/python3.12" -I -B -S "$0" "$@"\n'
        )
        stream.write((ROOT / "target/link-linux/kb-link").read_bytes())
    target.chmod(0o755)
    shutil.copyfile(ROOT / "target/link-linux/dsh-heterokb.tgz", root / "dsh-heterokb.tgz")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    stage(args.out, args.cache, args.offline)
