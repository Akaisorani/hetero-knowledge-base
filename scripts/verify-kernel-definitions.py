"""Frozen openGauss buffer-manager definition probes. Only the five pinned source
files are indexed. No build, execution or import of the downloaded code.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from urllib.request import urlopen


REF = "b819313c570b401168e282a20b1b1e0a68d21a95"
BASE = "https://raw.githubusercontent.com/opengauss-mirror/openGauss-server/" + REF + "/"
INPUTS = {
    "src/include/storage/buf/buf_internals.h": "f8af963b125b1aee99202816dcdb2f6f24f23a53cd0a430102bd5bd1e7728bb2",
    "src/include/storage/buf/bufmgr.h": "114f3b7cde87f02794bb9f1bd42e06eb77bde1d84c0f0cdca868b880438f931d",
    "src/gausskernel/storage/buffer/bufmgr.cpp": "10b19ab3c740cce6fbd74198e7e9089d81313019ae3d39c0c919e9ff1be66161",
    "src/gausskernel/storage/buffer/buf_table.cpp": "e5888b6ff66f62aa23dbab156130668bc7fafdbdb0231fdca932bbf3645dfadc",
    "src/gausskernel/storage/buffer/freelist.cpp": "0c60299cb5e64d674cdb2d029ca0fc9bd18cea75aceb4ce56e3e12fe803f9406",
}
# Inspect the exact definition lines, never just the file or its callers.
TARGETS = [
    ("BufMappingPartitionLock", "buf_internals.h", 171),
    ("BM_TAG_VALID", "buf_internals.h", 79),
    ("BufTableLookup", "buf_table.cpp", 96),
    ("BufTableHashCode", "buf_table.cpp", 83),
    ("StrategyGetBuffer", "freelist.cpp", 191),
    ("BufferAlloc", "bufmgr.cpp", 3928),
    ("BufferDesc", "buf_internals.h", 228),
    ("BUF_STATE_GET_USAGECOUNT", "buf_internals.h", 64),
    ("BufTableHashPartition", "buf_internals.h", 170),
    ("GetBufferDescriptor", "buf_internals.h", 275),
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inputs", type=Path, help="offline source root with src/ under it")
    mode.add_argument("--download", action="store_true", help="fetch pinned files into a temporary directory")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="kb-kernel-") as tmp:
        root = Path(tmp)
        source = root / "input"
        for relative, digest in INPUTS.items():
            if args.download:
                with urlopen(BASE + relative, timeout=30) as response:
                    data = response.read(512 * 1024)
            else:
                data = (args.inputs / relative).read_bytes()
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError(f"unexpected source {relative}")
            dest = source / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)

        def run(*cmd):
            return json.loads(subprocess.check_output(
                [args.kb.resolve(), *cmd, "--data-dir", root / "index"], timeout=120))

        report = run("ingest", "--root", source, "--embedding", "test")
        assert report["scan"]["indexed"] == len(INPUTS) and not report["scan"]["failed_paths"]
        ranks = []
        for term, filename, line in TARGETS:
            hits = run("search", term, "--retrieval-mode", "lexical", "--hops", "0", "--top-k", "5")["evidence"]
            rank = None
            for i, hit in enumerate(hits, 1):
                ref = hit["source"]
                path = Path(ref["path"])
                if path.name != filename or not ref["start_line"] <= line <= ref["end_line"]:
                    continue
                text = path.read_bytes()[ref["start_offset"]:ref["end_offset"]].decode("utf8")
                assert term in text and path.read_text(encoding="utf8").splitlines()[line-1].strip() in text
                rank = i
                break
            print(term, rank, flush=True)
            ranks.append(rank)
        print(json.dumps(dict(revision=REF, top1=ranks.count(1), top5=len(ranks)-ranks.count(None),
                              cases=len(ranks), objects=report["objects"])))
        if None in ranks:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
