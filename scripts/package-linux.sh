#!/bin/sh
# Build the headless bundle on glibc x86_64 or AArch64. Requires Rust 1.91, CMake,
# a C/C++ compiler, OpenSSL headers, protobuf compiler and Python 3.11+.
set -eu
cd "$(dirname "$0")/.."
test "$(uname -s)" = Linux
arch=$(uname -m)
case "$arch" in x86_64|aarch64) ;; *) echo "Unsupported CPU: $arch" >&2; exit 1;; esac
: "${KB_MODEL_DIR:?Set KB_MODEL_DIR to the pinned multilingual-e5-small model directory}"
out=${1:-.local/releases/heterokb-linux-$arch}
test ! -e "$out" || { echo "Choose a new output directory" >&2; exit 1; }
cache=${KB_DOWNLOAD_CACHE:-.local/downloads}
export CMAKE_TOOLCHAIN_FILE="$PWD/cmake/windows-embedded.cmake"
export LBUG_BUILD_FROM_SOURCE=1 LBUG_SHARED=1
export CMAKE_BUILD_PARALLEL_LEVEL=${CMAKE_BUILD_PARALLEL_LEVEL:-2}
export CARGO_BUILD_JOBS=${CARGO_BUILD_JOBS:-3}
export RUSTUP_TOOLCHAIN=${RUSTUP_TOOLCHAIN:-1.91.0}
offline=
if test "${KB_OFFLINE:-0}" = 1; then offline=--offline; fi
cargo build --locked $offline -p kb-cli -p kb-agent-bridge
mkdir -p "$(dirname "$out")"
stage=$(mktemp -d "$(dirname "$out")/.kb-package-XXXXXX")
trap 'test ! -d "$stage" || echo "Unpublished package files: $stage" >&2' EXIT
mkdir -p "$stage/bin" "$stage/model"
python3 scripts/stage-linux-runtime.py --arch "$arch" --out "$stage/bin" --cache "$cache" $offline
target=${CARGO_TARGET_DIR:-target}/debug
cargo build --locked $offline -p kb-center -p kb-transport
cp "$target/kb" "$target/kb-agent-bridge" "$target/kb-center" "$target/kb-transport" "$stage/bin/"
ladybug=$(find "$target/build" -type f -name 'liblbug.so*' -print -quit)
test -n "$ladybug"
soname=$(readelf -d "$ladybug" | awk -F '[][]' '/SONAME/ {print $2}')
case "$soname" in ''|*/*) echo "Missing Ladybug SONAME" >&2; exit 1;; esac
cp "$ladybug" "$stage/bin/$soname"
for file in model.onnx tokenizer.json manifest.json LICENSE; do cp "$KB_MODEL_DIR/$file" "$stage/model/"; done
(cd "$stage/model" && echo 'ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665  model.onnx
0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39  tokenizer.json' | sha256sum -c -)
cp scripts/launch-linux.sh "$stage/kb"
chmod +x "$stage/kb"
python3 scripts/pack-link-linux.py
python3 scripts/stage-linux-link.py --arch "$arch" --out "$stage" --cache "$cache/link" $offline
# Local profiles also need the bridge with the same loader path as the engine.
sed '/kb-link/d; s|/bin/kb"|/bin/kb-agent-bridge"|' "$stage/kb" > "$stage/kb-agent-bridge"
chmod +x "$stage/kb-link" "$stage/kb-agent-bridge"
"$stage/kb-link" --help >/dev/null
deps=$(LD_LIBRARY_PATH="$stage/bin" ldd "$stage/bin/kb")
if printf '%s\n' "$deps" | grep -q 'not found'; then printf '%s\n' "$deps" >&2; exit 1; fi
readelf -d "$stage/bin/kb" | awk -F '[][]' '/NEEDED/ {print $2}' > "$stage/native-dependencies.txt"
"$stage/kb" --version
python3 - "$stage/kb" <<'PY'
import json, pathlib, subprocess, sys, tempfile
with tempfile.TemporaryDirectory(prefix="kb-package-check-") as tmp:
    base = pathlib.Path(tmp)
    docs, work = base / "docs", base / "work"
    docs.mkdir()
    (docs / "check.txt").write_text("Linux package check.", encoding="utf-8")
    subprocess.run([sys.argv[1], "ingest", "--embedding", "test", "--root", docs, "--data-dir", work],
                   stdout=subprocess.DEVNULL, check=True)
    listed = json.loads(subprocess.check_output([sys.argv[1], "sources", "--data-dir", work]))
    assert len(listed["sources"]) == 1 and listed["sources"][0]["enabled"]
PY
(cd "$stage" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS)
mv "$stage" "$out"
printf 'Published %s\n' "$out"
