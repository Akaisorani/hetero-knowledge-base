"""Offline-only collection of an exclusive HeteroKB prefix, and atomic local activation."""

import argparse
import json
import os
from pathlib import Path
import re
import tempfile
from datetime import datetime, timezone
from kb_s3 import Bucket, check_digest, digest, require, storage_options
from shards import encode


def activate(store, snapshot, path):
    root = store.manifest(check_digest(snapshot))
    require(root.get("version") == 3 and root.get("shards"), "expected a tiered root")
    if path.exists():
        require(not path.is_symlink() and path.stat().st_size <= 66, "invalid pointer")
        check_digest(path.read_text("ascii").strip())
    # Check the published metadata graph before swapping. Original bytes are verified on read.
    for group in root["pages"]:
        page = store.manifest(group["sha"])
        require(set(page) == set(group["keys"]), "invalid filters")
    for item in root["shards"].values():
        label = store.manifest(item["detail"])
        require(label["fingerprint"] == item["fingerprint"], "invalid shard")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(snapshot.encode("ascii"))
        f.flush()
        os.fsync(f.fileno())
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def inventory(store):
    found = {}
    params = dict(Bucket=store.bucket, Prefix=store.prefix)
    while True:
        page = store.client.list_objects_v2(**params)
        for obj in page.get("Contents", []):
            name = obj["Key"].removeprefix(store.prefix)
            require(
                re.fullmatch(r"(snapshots|blocks)/[0-9a-f]{64}", name),
                "not an exclusive HeteroKB prefix",
            )
            found[name] = (obj["Size"], obj["ETag"], obj["LastModified"].isoformat())
        if not page.get("IsTruncated"):
            return found
        params["ContinuationToken"] = page["NextContinuationToken"]


def collect(store, drop, active, confirm=None):
    """Keep all roots by default. Fail closed on incomplete or mixed layouts."""
    index = inventory(store)
    roots = {}
    live = set()
    for k in index:
        if not k.startswith("snapshots/"):
            continue
        sha = k.split("/")[1]
        doc = store.manifest(sha)
        if isinstance(doc.get("version"), int):
            require(
                doc["version"] == 3 and doc.get("shards"),
                "mixed layouts: collection refused",
            )
            roots[sha] = doc
    require(
        check_digest(active) in roots
        and active not in drop
        and set(drop) <= roots.keys(),
        "invalid active or retired versions",
    )

    def mark(key, kind="snapshots"):
        path = kind + "/" + check_digest(key)
        require(path in index, "incomplete retained snapshot")
        live.add(path)

    for k, root in roots.items():
        if k in drop:
            continue
        mark(k)
        for group in root["pages"]:
            mark(group["sha"])
        for entry in root["shards"].values():
            mark(entry["detail"])
            shard = store.manifest(entry["detail"])
            require(entry["fingerprint"] == shard["fingerprint"], "shard mismatch")
            for part in shard["indexes"].values():
                for block in part["parts"]:
                    mark(block, "blocks")
            for _, _, sha in shard.get("original_pages", []):
                mark(sha)
                for original in store.manifest(sha).values():
                    for block in original["blocks"]:
                        mark(block, "blocks")
            for original in shard["originals"].values():
                for block in original["blocks"]:
                    mark(block, "blocks")
    now = datetime.now(timezone.utc)
    expired = {"snapshots/" + s for s in drop}
    # Retire roots first. A crash can only leave unreferenced blocks behind.
    targets = sorted(expired) + sorted(
        k
        for k in index.keys() - live - expired
        if (now - datetime.fromisoformat(index[k][2])).total_seconds() >= 86400
    )
    signature = digest(encode([store.bucket, store.prefix, active, index, targets]))
    if confirm:
        require(
            confirm == signature and inventory(store) == index,
            "plan changed: review again",
        )
        for k in targets:
            path = store.prefix + k
            head = store.client.head_object(Bucket=store.bucket, Key=path)
            require(
                head.get("Metadata", {}).get("sha256") == k.split("/")[1]
                and head["ETag"] == index[k][1],
                "unexpected object",
            )
            store.client.delete_object(Bucket=store.bucket, Key=path)
    return dict(
        plan=signature,
        roots=sorted(roots),
        retire=sorted(expired),
        objects=len(targets),
        bytes=sum(index[k][0] for k in targets),
        deleted=len(targets) if confirm else 0,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    storage_options(parser)
    parser.add_argument("--snapshot-file", type=Path, required=True)
    op = parser.add_subparsers(dest="op", required=True)
    op.add_parser("activate").add_argument("snapshot")
    gc = op.add_parser("collect")
    gc.add_argument("--retire", action="append", default=[])
    gc.add_argument("--confirm-plan")
    gc.add_argument("--exclusive-offline", action="store_true")
    args = parser.parse_args()
    bucket = Bucket(args)
    if args.op == "activate":
        activate(bucket, args.snapshot, args.snapshot_file)
        print(args.snapshot)
    else:
        require(
            not args.confirm_plan or args.exclusive_offline,
            "stop writers and readers before deletion",
        )
        current = args.snapshot_file.read_text("ascii").strip()
        print(json.dumps(collect(bucket, args.retire, current, args.confirm_plan)))
