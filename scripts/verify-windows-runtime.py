"""Compare a release engine and extracted NSIS runtimes on one synthetic library."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tarfile
from tempfile import TemporaryDirectory


def digest(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify(engine, bundles):
    root = Path(__file__).resolve().parents[1]
    version = json.loads((root / "apps/desktop/tauri.conf.json").read_bytes())["version"]
    plugin = json.loads((root / "integrations/dsh/package.json").read_bytes())
    hashes = {name: digest(engine / name) for name in ("kb.exe", "kb-agent-bridge.exe", "kb-center.exe", "onnxruntime.dll", "onnxruntime_providers_shared.dll")}
    # A CPU-only NaFlex query needs 8-bit MatMulNBits. Do not silently stage
    # a previous runtime from the desktop development output.
    assert hashes["onnxruntime.dll"] == "bf0927ca8efb68ad67f6cad3851641dc78e21a687a3fd959ae262d3252e9fa0a"
    transport = digest(engine / "kb-transport.exe")
    for bundle in bundles:
        runtime = bundle / "runtime"
        assert (bundle / "kb-desktop.exe").is_file()
        for name, expected in hashes.items():
            assert digest(runtime / name) == expected, (bundle, name)
        assert digest(runtime / "link/kb-transport.exe") == transport, bundle
        for name in ("link/kb-link.exe", "cloud/kb-storage.exe"):
            assert (runtime / name).is_file(), (bundle, name)
        archive = runtime / f"{plugin['name']}-{plugin['version']}.tgz"
        assert list(runtime.glob("dsh-heterokb-*.tgz")) == [archive]
        with tarfile.open(archive) as package:
            assert json.load(package.extractfile("package/package.json")) == plugin

    with TemporaryDirectory() as tmp:
        base = Path(tmp)
        source = base / "source"
        source.mkdir()
        marker = "INTEGRATION_CANARY"
        original = source / "decision.md"
        original.write_text(f"{marker} allows three attempts.", encoding="utf8")

        def call(cli, *args):
            return json.loads(subprocess.check_output(
                [cli, *args, "--data-dir", base / "workspace"], cwd=base, timeout=120
            ))

        call(engine / "kb.exe", "ingest", "--root", source, "--embedding", "test")
        references = set()
        for directory in [engine, *(b / "runtime" for b in bundles)]:
            cli = directory / "kb.exe"
            assert subprocess.check_output([cli, "--version"], text=True, cwd=base).strip() == f"kb {version}"
            result = call(cli, "search", marker, "--retrieval-mode", "hybrid", "--top-k", "1", "--limit", "1")
            hit, = result["evidence"]
            obj, rev = hit["object_id"], hit["source"]["version"]
            item = call(cli, "evidence", "--object-id", obj, "--file-version", str(rev))
            assert item["status"] == "current" and marker in item["text"]
            assert item["source"]["file_hash"] == digest(original)
            references.add((result["generation"], obj, rev))
        assert len(references) == 1, references
        print("PASS", version, hashes, references)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", type=Path, help="release directory containing kb.exe")
    parser.add_argument("bundles", type=Path, nargs="+", help="extracted NSIS directories")
    args = parser.parse_args()
    verify(args.engine.resolve(), [p.resolve() for p in args.bundles])
