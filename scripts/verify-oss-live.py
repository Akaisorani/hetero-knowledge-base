"""Explicit live OSS smoke test. Writes to one new prefix and removes only its own PUTs."""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from botocore.exceptions import ClientError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integrations" / "s3"))
from kb_s3 import Bucket, require  # noqa: E402


def verify(args, root):
    kb = args.kb.resolve(strict=True)
    args.prefix = "heterokb-tests/" + uuid.uuid4().hex
    args.endpoint = None
    args.index_cache = root / "cache"
    args.cache_mib = 8
    client = Bucket(args)
    writes = {}
    used = 0
    report = {"prefix": args.prefix}
    print("Test prefix:", args.prefix, flush=True)

    def run(*cmd):
        r = subprocess.run(
            [kb, *cmd], check=True, capture_output=True, encoding="utf8", timeout=120
        )
        return json.loads(r.stdout)

    def publish(folder):
        nonlocal used
        store = Bucket(args)
        create = store.client.put_object

        def guarded_put(**params):
            nonlocal used
            name = params["Key"]
            require(
                name.startswith(args.prefix + "/") and params["Bucket"] == args.bucket,
                "unexpected key",
            )
            size = len(params["Body"])
            require(
                used + size <= 8 * 1024**2 and len(writes) < 32,
                "live test budget exceeded",
            )
            reply = create(**params)
            writes[name] = reply.get("VersionId")
            used += size
            return reply

        store.client.put_object = guarded_put
        return store.publish(kb, ws, root / folder)

    def query(cmd, store):
        with tempfile.TemporaryDirectory(dir=root) as work:
            return store.query(kb, snapshot, cmd, Path(work))

    source = root / "documents"
    source.mkdir()
    original = "HKB_SUN_913 合成项目。发布前由两位成员复核测试报告。"
    (source / "release.md").write_text(original, encoding="utf8")
    (source / "venue.md").write_text(
        "HKB_MOON_427 合成场馆。周五开放展厅。", encoding="utf8"
    )
    ws = root / "index"
    model = root / "model"
    model.mkdir()
    for name in ("model.onnx", "tokenizer.json", "manifest.json"):
        shutil.copyfile(args.model / name, model / name)
    run("ingest", "--root", source, "--data-dir", ws, "--model-dir", model)
    search = [
        "search",
        "HKB_SUN_913",
        "--retrieval-mode",
        "lexical",
        "--top-k",
        "1",
        "--limit",
        "1",
        "--hops",
        "0",
    ]
    baseline = run(*search, "--data-dir", ws)
    require(
        not baseline["test_embedding"] and baseline["embedding_dimensions"] == 384,
        "real E5 required",
    )
    obj = baseline["evidence"][0]
    try:
        start = time.monotonic()
        first = publish("first")
        snapshot = first["snapshot"]
        report.update(
            uploaded_bytes=used,
            objects=first["uploaded"],
            publish_s=round(time.monotonic() - start, 3),
        )
        require(
            first["originals"] == 2 and len(writes) == first["uploaded"],
            "unexpected publication",
        )
        again = publish("again")
        require(
            again["snapshot"] == snapshot and not again["uploaded"],
            "publication not reusable",
        )
        report.update(republished_new=again["uploaded"], reused=again["reused"])
        source.rename(root / "publisher-documents")
        ws.rename(root / "publisher-index")
        require(not source.exists() and not ws.exists(), "publisher still accessible")
        start = time.monotonic()
        remote = query(search, client)
        hit = remote["result"]["evidence"][0]
        require(
            hit["object_id"] == obj["object_id"] and remote["originals_read"] == 1,
            "unexpected lexical result",
        )
        report.update(
            lexical_top1=True,
            lexical_originals_read=remote["originals_read"],
            cold_search_s=round(time.monotonic() - start, 3),
        )
        start = time.monotonic()
        hybrid = query(
            [
                "search",
                "谁需要在发布前复核测试报告",
                "--retrieval-mode",
                "hybrid",
                "--top-k",
                "1",
                "--limit",
                "1",
                "--hops",
                "0",
            ],
            Bucket(args),
        )
        require(
            hybrid["result"]["evidence"][0]["object_id"] == hit["object_id"],
            "hybrid top-1 mismatch",
        )
        report.update(
            hybrid_top1=True,
            warm_hybrid_s=round(time.monotonic() - start, 3),
            index_cache_hits=hybrid["index_cache_hits"],
        )
        ref = [
            "evidence",
            "--object-id",
            hit["object_id"],
            "--file-version",
            str(hit["source"]["version"]),
        ]
        start = time.monotonic()
        proof = query(ref, Bucket(args))["result"]
        require(
            proof["status"] == "current"
            and original in proof["text"]
            and proof["source"]["file_hash"] == obj["source"]["file_hash"],
            "evidence failed",
        )
        report.update(verified=True, readback_s=round(time.monotonic() - start, 3))
        ref[-1] = "999"
        mismatch = query(ref, Bucket(args))
        require(
            mismatch["result"]["status"] == "version_mismatch"
            and mismatch["originals_read"] == 0,
            "old version accepted",
        )
        report.update(wrong_version_rejected=True)
    finally:
        failed = []
        for key, version in reversed(list(writes.items())):
            params = {"Bucket": args.bucket, "Key": key}
            if version:
                params["VersionId"] = version
            try:
                client.client.delete_object(**params)
                try:
                    client.client.head_object(**params)
                except ClientError as e:
                    if e.response["ResponseMetadata"]["HTTPStatusCode"] == 404:
                        continue
            except Exception:
                pass
            failed.append(key)
        report.update(cleaned=len(writes) - len(failed), cleanup_failed=failed)
        print(json.dumps(report), flush=True)
        require(not failed, "cleanup incomplete")
    print("PASS")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", type=Path, default=Path("target/release/kb.exe"))
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--oss-region", required=True)
    parser.add_argument("--oss-internal", action="store_true")
    parser.add_argument("--oss-windows-credential", action="store_true")
    parser.add_argument(
        "--scratch",
        type=Path,
        required=True,
        help="Use a non-personal path, present in the synthetic index",
    )
    args = parser.parse_args()
    try:
        with tempfile.TemporaryDirectory(
            dir=args.scratch.resolve(strict=True), prefix="kb-live-"
        ) as temporary:
            verify(args, Path(temporary))
    except ClientError as error:
        print(
            "OSS error",
            error.operation_name,
            error.response["ResponseMetadata"]["HTTPStatusCode"],
            error.response["Error"]["Code"],
        )
        sys.exit(1)
