"""Finish an Actions engine artifact on the signing machine (Python 3.12+).

Run stage-linux-runtime.py --out STAGE/bin, pack-link-linux.py, and
stage-linux-link.py --out STAGE --cache CACHE first.
Verify the result with verify-linux-package.py on Linux before publishing.
"""
import argparse
import hashlib
from pathlib import Path
import shutil
import tarfile

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("engine", type=Path)
parser.add_argument("stage", type=Path)
parser.add_argument("model", type=Path)
parser.add_argument("output", type=Path)
parser.add_argument("--arch", choices=("x86_64", "aarch64"), default="x86_64")
args = parser.parse_args()
root = args.stage


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


with tarfile.open(args.engine) as engine:
    engine.extractall(root, filter="data")
for name in ("kb", "kb-agent-bridge", "kb-center", "kb-transport", "libonnxruntime.so", "libpdfium.so"):
    if not (root / "bin" / name).is_file():
        raise ValueError(name)
(root / "model").mkdir(exist_ok=True)
for name in ("model.onnx", "tokenizer.json", "manifest.json", "LICENSE"):
    shutil.copyfile(args.model / name, root / "model" / name)
for name in ("kb-link", "dsh-heterokb.tgz", "python/bin/python3.12", "federation-packages/cryptography/__init__.py"):
    if not (root / name).is_file():
        raise ValueError(f"Missing full Linux runtime file {name}. Run stage-linux-link.py first.")
launch = Path(__file__).with_name("launch-linux.sh").read_text()
(root / "kb").write_text(launch, newline="\n")
bridge = "".join(line for line in launch.splitlines(keepends=True) if "kb-link" not in line)
(root / "kb-agent-bridge").write_text(bridge.replace('/bin/kb"', '/bin/kb-agent-bridge"'), newline="\n")
sums = root / "SHA256SUMS"
entries = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() and p != sums)
hashes = {name: digest(root / name) for name in entries}
if (hashes["model/model.onnx"] != "ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665"
        or hashes["model/tokenizer.json"] != "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39"):
    raise ValueError("Unexpected model")
sums.write_text("".join(f"{sha}  ./{name}\n" for name, sha in hashes.items()), newline="\n")
# Cross-platform assembly must never mix a cached x86_64 library into an Arm node.
machine = {"x86_64": 62, "aarch64": 183}[args.arch]
for name in entries:
    if not (name.startswith("bin/") or name == "python/bin/python3.12" or name.endswith(".so") or ".so." in name):
        continue
    with (root / name).open("rb") as f:
        header = f.read(20)
    if header[:6] != b"\x7fELF\x02\x01" or int.from_bytes(header[18:20], "little") != machine:
        raise ValueError(f"Expected a Linux {args.arch} ELF binary: {name}")
with tarfile.open(args.output, "x:gz", compresslevel=3) as archive:
    for name in entries + [sums.name]:
        path = root / name
        meta = tarfile.TarInfo(name)
        meta.size = path.stat().st_size
        meta.mode = 0o755 if name.startswith("bin/") or name in ("kb", "kb-link", "kb-agent-bridge", "python/bin/python3.12") else 0o644
        with path.open("rb") as file:
            archive.addfile(meta, file)
print(digest(args.output), args.output)
