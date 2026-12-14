"""Disposable S3 HTTP test. Requires moto[s3], flask-cors and botocore."""

import argparse
import hashlib
import json
import logging
import os
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

import botocore.session
from moto.server import ThreadedMotoServer


def check(kb, url, root, model, layout):
    env = dict(
        os.environ,
        AWS_ACCESS_KEY_ID="test",
        AWS_SECRET_ACCESS_KEY="test",
        AWS_DEFAULT_REGION="us-east-1",
        AWS_EC2_METADATA_DISABLED="true",
        PYTHONUTF8="1",
        NO_PROXY="127.0.0.1",
    )
    bucket = "kb-fixture"
    client = botocore.session.get_session().create_client(
        "s3",
        endpoint_url=url,
        region_name="us-east-1",
        aws_access_key_id="dummy",
        aws_secret_access_key="dummy",
    )
    client.create_bucket(Bucket=bucket)
    source = root / "documents"
    source.mkdir()
    original = b"MARBLE_231 project. Signoff is due on Thursday."
    (source / "decisions.md").write_bytes(original)
    (source / "notes.md").write_text("JET_577 test suite", encoding="utf8")
    ws = root / "data"

    def run(*args, fail=False):
        r = subprocess.run(
            args, env=env, encoding="utf8", capture_output=True, timeout=100
        )
        if fail:
            assert r.returncode, r.stdout
            return r.stderr
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)

    def s3(*args, **kw):
        return run(
            sys.executable,
            "-B",
            "integrations/s3/kb_s3.py",
            "--kb",
            kb,
            "--index-cache",
            root / "cache",
            "--bucket",
            bucket,
            "--endpoint",
            url,
            *args,
            **kw,
        )

    args = ["--model-dir", model] if model else ["--embedding", "test"]
    run(kb, "ingest", "--data-dir", ws, "--root", source, *args)
    local = run(
        kb, "search", "MARBLE_231", "--retrieval-mode", "lexical", "--data-dir", ws
    )["evidence"][0]
    (ws / ".agent-domain-context.txt").write_text(
        "DO_NOT_PUBLISH_PERSONAL_CONTEXT", encoding="utf8"
    )
    first = s3("publish", "--layout", layout, "--data-dir", ws)
    snap = first["snapshot"]
    assert first["originals"] == 2
    second = s3("publish", "--layout", layout, "--data-dir", ws)
    assert (
        second["reused"] >= 2 and second["uploaded"] == 0 and second["snapshot"] == snap
    )
    (source / "decisions.md").write_text("Edited after indexing", encoding="utf8")
    assert "rescan changed original" in s3(
        "publish", "--layout", layout, "--data-dir", ws, fail=True
    )
    assert (
        run(
            kb,
            "evidence",
            "--data-dir",
            ws,
            "--object-id",
            local["object_id"],
            "--file-version",
            "1",
        )["status"]
        == "stale"
    )
    source.rename(root / "publisher-only-files")
    ws.rename(root / "publisher-only-index")
    assert not ws.exists() and not source.exists()
    remote = s3("search", snap, "MARBLE_231", "--top-k", "1")
    assert remote["originals_read"] == 1, remote
    hit = remote["result"]["evidence"][0]
    assert hit["object_id"] == local["object_id"]
    ref = ["evidence", snap, hit["object_id"], str(hit["source"]["version"])]
    proof = s3(*ref)
    assert proof["index_cache_hits"] > 0
    if model:
        hybrid = s3(
            "search",
            snap,
            "MARBLE_231 project signoff",
            "--mode",
            "hybrid",
            "--top-k",
            "1",
        )
        assert hybrid["result"]["evidence"][0]["object_id"] == hit["object_id"]
    cached = next((root / "cache").glob("*.kb-block"))
    cached.write_bytes(b"bad cache")
    assert "Thursday" in s3(*ref)["result"]["text"]
    assert "Thursday" in proof["result"]["text"] and proof["originals_read"] == 1
    assert not s3("search", snap, "COBALT_900")["originals_read"]
    assert s3(*ref[:-1], "999")["result"]["status"] == "version_mismatch"
    keys = [item["Key"] for item in client.list_objects_v2(Bucket=bucket)["Contents"]]
    assert not any("decisions.md" in key for key in keys)
    manifest = client.get_object(Bucket=bucket, Key="heterokb/v1/snapshots/" + snap)[
        "Body"
    ].read()
    if layout == "compact":
        assert manifest.startswith(b"HKB2Z")
        doc = json.loads(zlib.decompress(manifest[5:]))
        names = {
            f[0]
            for group in doc["shards"]["base"]["indexes"].values()
            for f in group["files"]
        }
    else:
        names = set(json.loads(manifest)["index"])
    assert not {"agent-records.sqlite3", ".agent-domain-context.txt"}.intersection(
        names
    )
    key = "heterokb/v1/blocks/" + hashlib.sha256(original).hexdigest()
    client.put_object(Bucket=bucket, Key=key, Body=b"X" * len(original))
    assert "digest mismatch" in s3(*ref, fail=True)
    assert "JET_577" in str(s3("search", snap, "JET_577"))
    client.delete_object(Bucket=bucket, Key=key)
    assert "NoSuchKey" in s3(*ref, fail=True)
    client.put_object(Bucket=bucket, Key="heterokb/v1/snapshots/" + snap, Body=b"{}")
    assert "digest mismatch" in s3(*ref, fail=True)
    print(
        json.dumps(
            {
                "status": "PASS",
                "layout": layout,
                "originals": 2,
                "downloaded_for_one_hit": 1,
                "republished": second,
                "identity_preserved": True,
                "absent_or_corrupt_denied": True,
                "model": "E5" if model else "test",
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", type=Path, default=Path("target/debug/kb.exe"))
    parser.add_argument("--model", type=Path)
    parser.add_argument("--layout", choices=("full", "compact"), default="full")
    args = parser.parse_args()
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    server.start()
    try:
        host, port = server.get_host_and_port()
        with tempfile.TemporaryDirectory() as tmp:
            check(
                args.kb.resolve(),
                f"http://{host}:{port}",
                Path(tmp),
                args.model,
                args.layout,
            )
    finally:
        server.stop()
