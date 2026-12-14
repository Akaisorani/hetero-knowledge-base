"""Loopback-only multi-batch ranking, deletion and failure isolation checks."""

import argparse
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from moto.server import ThreadedMotoServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integrations" / "s3"))
from kb_s3 import Bucket, require  # noqa: E402


def verify(root, kb, endpoint, layout):
    def run(*cmd):
        result = subprocess.run(
            [kb, *cmd], capture_output=True, encoding="utf8", timeout=120
        )
        require(not result.returncode, result.stderr[-400:])
        return json.loads(result.stdout)

    config = SimpleNamespace(
        bucket="local-cloud",
        prefix="shards",
        layout=layout,
        oss_windows_credential=False,
        oss_internal=False,
        oss_region=None,
        endpoint=endpoint,
        index_cache=None,
    )
    store = Bucket(config)
    client = store.client
    client.create_bucket(Bucket=config.bucket)
    ws = root / "workspace"
    src = root / "src"
    src.mkdir()
    for n in range(10):
        (src / f"part-{n}.md").write_text(
            f"Review API_{n} design {n}.", encoding="utf8"
        )
    sid = run(
        "large-source", "register", ws, src, "md", "test", "--files-per-part", "1"
    )["source_id"]
    run("large-source", "scan", ws, sid, "--steps", "1")
    try:
        store.publish(kb, ws, root / "partial")
    except ValueError as e:
        assert "scan" in str(e) or "partition" in str(e)
    else:
        raise AssertionError("published partial scan")
    run("large-source", "scan", ws, sid)
    first = store.publish(kb, ws, root / "initial")
    assert first["shards"] == 10
    snap = first["snapshot"]

    def search(snapshot, word, mode="lexical", k=4, local=False):
        cmd = [
            "search",
            word,
            "--retrieval-mode",
            mode,
            "--hops",
            "0",
            "--limit",
            str(k),
            "--top-k",
            str(k),
        ]
        if local:
            return run(*cmd, "--data-dir", ws)["evidence"]
        response = store.query(kb, snapshot, cmd, root)
        if not store.probes and (mode != "lexical" or word == "review"):
            assert response["shards_read"] == 10
        return response["result"]["evidence"]

    for word, mode in (
        ("review", "lexical"),
        ("API_9", "vector"),
        ("review API_9", "hybrid"),
    ):
        direct = search(snap, word, mode, local=True)
        remote = search(snap, word, mode)
        assert len(remote) == 4 and [r["object_id"] for r in direct] == [
            r["object_id"] for r in remote
        ]
        assert all(r["source"]["source_id"] == sid for r in remote)
    hit = search(snap, "API_9")[0]
    (src / "part-9.md").unlink()
    run("large-source", "scan", ws, sid, "--refresh")
    config.base = snap
    update = Bucket(config).publish(kb, ws, root / "after-delete")
    assert update["removed_shards"] == 1 and update["unchanged_shards"] == 9
    src.rename(root / "old-src")
    ws.rename(root / "old-ws")
    assert not search(update["snapshot"], "API_9")
    ref = [
        "evidence",
        "--object-id",
        hit["object_id"],
        "--file-version",
        str(hit["source"]["version"]),
    ]

    def status(version):
        return store.query(kb, version, ref, root)["result"]["status"]

    assert status(snap) == "current" and status(update["snapshot"]) == "missing"

    # Damage the last batch in this private loopback emulator only.
    item = list(store.manifest(snap)["shards"].values())[-1]
    if layout == "tiered":
        assert store.worker.starts == 1
        store.idle_seconds = 0.1
        search(snap, "API_9")
        for _ in range(100):
            if store.worker.proc is None:
                break
            time.sleep(0.02)
        assert store.worker.proc is None
        store.idle_seconds = 300
        # Make a known non-matching leaf win the semantic score, then require
        # the lexical gate to add the matching leaf in a separate candidate.
        from tiered import route
        from copy import deepcopy

        doc = deepcopy(store.manifest(snap))
        first = next(iter(doc["shards"].values()))
        original = store.manifest(first["detail"])["originals"]
        target = "API_9" if hit["source"]["file_hash"] not in original else "API_0"
        first["centers"] = []
        store.probes = 1
        fake = SimpleNamespace(encode=lambda *args: [0.0] * 64)
        candidates, approx = route(store, doc, fake, "hybrid", target, [])
        assert approx and len(candidates) >= 2
        assert route(store, doc, fake, "vector", target, [])[0] == [first]
        store.probes = 2
        assert any(
            "API_9" in r["excerpt"] for r in search(snap, "API_9", "hybrid", k=10)
        )
        assert store.worker.starts == 2
        store.probes = 0
        item = store.manifest(item["detail"])
    key = store.prefix + "blocks/" + item["indexes"]["catalog"]["parts"][0]
    client.put_object(Bucket=config.bucket, Key=key, Body=b"bad")
    try:
        search(snap, "review")
    except ValueError as e:
        assert "digest mismatch" in str(e)
    else:
        raise AssertionError("partial ranking returned after damage")
    store.close()
    print(
        "PASS: ten shards, three rankings, removal, pinned citations, incomplete scan and corruption rejected"
    )


if __name__ == "__main__":
    require(__debug__, "assertions required")
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", type=Path, default=Path("target/release/kb.exe"))
    parser.add_argument("--layout", choices=["compact", "tiered"], default="tiered")
    args = parser.parse_args()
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
        with tempfile.TemporaryDirectory() as tmp:
            verify(
                Path(tmp),
                args.kb.resolve(strict=True),
                "http://127.0.0.1:" + str(server.get_host_and_port()[1]),
                args.layout,
            )
    finally:
        server.stop()
