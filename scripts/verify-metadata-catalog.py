"""Synthetic large-file catalog and loopback-only publication checks."""

import argparse
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace

import h5py
from moto.server import ThreadedMotoServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integrations" / "s3"))
from metadata_catalog import build, LIMIT  # noqa: E402
from kb_s3 import Bucket  # noqa: E402


def check_snapshot(kb, workspace, cards, backup):
    os.environ.update(
        AWS_DEFAULT_REGION="us-east-1",
        AWS_EC2_METADATA_DISABLED="true",
        AWS_ACCESS_KEY_ID="test",
        AWS_SECRET_ACCESS_KEY="test",
        NO_PROXY="127.0.0.1",
    )
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    server.start()
    try:
        store = Bucket(
            SimpleNamespace(
                bucket="metadata-test",
                prefix="catalog",
                layout="tiered",
                oss_windows_credential=False,
                oss_internal=False,
                oss_region=None,
                index_cache=None,
                endpoint=f"http://127.0.0.1:{server.get_host_and_port()[1]}",
            )
        )
        try:
            client = store.client
            client.create_bucket(Bucket=store.bucket)
            result = store.publish(kb, workspace, backup)
            manifest = store.manifest(result["snapshot"])
            originals = {}
            for item in manifest["shards"].values():
                detail = store.manifest(item["detail"])
                assert not detail.get("original_pages")
                originals.update(detail["originals"])
            expected = {
                sha256(f.read_bytes()).hexdigest(): f.stat().st_size for f in cards
            }
            assert expected and expected == {k: v["size"] for k, v in originals.items()}
            page = client.list_objects_v2(Bucket=store.bucket)
            assert not page.get("IsTruncated")
            return dict(
                cards=len(expected),
                card_bytes=sum(expected.values()),
                objects=page["KeyCount"],
                stored_bytes=sum(item["Size"] for item in page["Contents"]),
            )
        finally:
            store.close()
    finally:
        server.stop()


def verify(tmp, kb, desktop):
    root = tmp / "fixture"
    root.mkdir()
    data = root / "REPORT_CANARY.h5ad"
    with h5py.File(data, "w") as f:
        f.create_dataset("X", shape=(2**19, 2**19), dtype="float32", chunks=(64, 64))
        f.create_group("obs").create_dataset("example_field", data=b"NO_PAYLOAD")
        f["var"] = h5py.ExternalLink("other.h5", "/secret")
        f["uns"] = h5py.SoftLink("/obs")
    with h5py.File(root / "sparse.h5", "w") as f:
        f.create_group("X").attrs["shape"] = [1234, 567]
    (root / "broken.h5").write_bytes(b"NO_PAYLOAD")
    (root / "private.csv").write_bytes(b"NO_PAYLOAD")
    (root / "secret.csv").write_bytes(b"NO_PAYLOAD")
    for n in range(24):
        (root / f"{n}.npz").write_bytes(b"NO_PAYLOAD")
    output = tmp / "output"
    result = build(root, output)
    cards = Path(result["directory"])
    assert result["files"] == 28 and result["cards"] == 5 and result["fallbacks"] == 1
    assert result["read_bytes"] <= 3 * LIMIT and result["structures"] == 2
    payload = "\n".join(p.read_text(encoding="utf8") for p in cards.glob("*.txt"))
    assert "NO_PAYLOAD" not in payload and "secret.csv" not in payload
    assert "524288 × 524288" in payload and "1234 × 567" in payload
    assert payload.count("example_field") == 1
    again = build(root, output)
    assert again["reused"] == 4 and again["read_bytes"] <= LIMIT
    with h5py.File(root / "sparse.h5", "r+") as f:
        f["X"].attrs["shape"] = [4444, 3333]
    (root / "broken.h5").unlink()
    (root / "10.npz").unlink()
    changed = build(root, output)
    assert changed["reused"] == 2 and changed["removed"] == 1
    assert "4444 × 3333" in "".join(
        p.read_text(encoding="utf8") for p in cards.glob("*.txt")
    )
    try:
        build(root, root / "invalid")
    except ValueError:
        pass
    else:
        raise AssertionError("overlapping output accepted")
    ws = tmp / "workspace"
    subprocess.run(
        [kb, "ingest", "--root", cards, "--embedding", "test", "--data-dir", ws],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    print(json.dumps(check_snapshot(kb, ws, cards.glob("*.txt"), tmp / "backup")))
    if desktop:
        subprocess.run(
            ["node", "apps/desktop/tests/first-library.cjs", "--metadata-only"],
            env=dict(
                os.environ,
                KB_TEST_HDF=str(data),
                KB_DESKTOP_EXE=str(desktop.resolve(strict=True)),
            ),
            check=True,
            timeout=150,
        )
    print(
        "PASS: logical 1 TiB, bounded reads, sparse shape, broken file, no linked data, incremental and snapshot checks"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", type=Path, default=Path("target/release/kb.exe"))
    parser.add_argument("--desktop", type=Path)
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("assertions required")
    with tempfile.TemporaryDirectory() as tmp:
        verify(Path(tmp), args.kb.resolve(strict=True), args.desktop)
