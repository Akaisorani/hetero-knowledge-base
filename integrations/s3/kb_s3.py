"""Optional S3 deployment tool. Compute uses the existing kb executable."""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from native_objects import Client as NativeClient, ClientError as NativeError

if getattr(sys, "frozen", False):
    ClientError = NativeError
else:
    try:
        from botocore.exceptions import ClientError
    except ModuleNotFoundError:
        ClientError = NativeError

from index_cache import IndexCache

BLOCK = 8 * 1024 * 1024
MAX_MANIFEST = 64 * 1024 * 1024


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def check_digest(key):
    require(re.fullmatch("[0-9a-f]{64}", key), "expected SHA-256 snapshot or object ID")
    return key


def safe_name(name):
    require(
        name
        and not any(p in ("", ".", "..") for p in name.split("/"))
        and not any(x in name for x in ("\\", ":", "\x00")),
        "invalid snapshot path",
    )
    return name


def blocks(path):
    with path.open("rb") as source:
        while data := source.read(BLOCK):
            yield data


def inventory(backup, allow_sharded=False):
    """Only ordinary, fully enabled project workspaces. Never follow links out of a source."""
    with closing(
        sqlite3.connect((backup / "catalog.db").as_uri() + "?mode=ro", uri=True)
    ) as db:
        roots = {}
        for sid, kind, root, enabled in db.execute(
            "SELECT source_id,kind,root_uri,enabled FROM sources"
        ):
            if allow_sharded and kind == "sharded" and enabled:
                continue
            require(
                kind in ("filesystem", "filesystem_file") and enabled,
                "use a dedicated project with only enabled ordinary sources",
            )
            roots[sid] = Path(root).resolve(strict=True)
        require(roots, "empty project")
        rows = db.execute("""SELECT snapshot FROM knowledge_generations WHERE generation=(
            SELECT CAST(value AS INTEGER) FROM knowledge_state WHERE key='active_generation')""")
        snapshot = json.loads(rows.fetchone()[0])
    for f in snapshot["files"]:
        root = roots[f["source_id"]]
        path = Path(f["path"])
        files = {path: f["hash"]}
        for obj in f["objects"]:
            loc = obj["source"].get("visual") or {}
            if loc.get("type") == "external_subtitle":
                name = loc["name"]
                require(
                    Path(name).name == name and name.endswith((".srt", ".vtt")),
                    "invalid subtitle",
                )
                files[path.with_name(name)] = loc["sha256"]
        for file, sha in files.items():
            resolved = file.resolve(strict=True)
            require(
                not file.is_symlink()
                and resolved.is_file()
                and resolved.is_relative_to(root),
                "invalid original path",
            )
            yield resolved, check_digest(sha)


def oss_credentials():
    """Read only the named OSS credential, never an argument or config file."""
    import win32cred

    item = win32cred.CredRead("HeteroKB/Aliyun/OSS", win32cred.CRED_TYPE_GENERIC)
    keys = json.loads(item["CredentialBlob"].decode("utf-16le"))
    return dict(
        aws_access_key_id=keys["access_key_id"],
        aws_secret_access_key=keys["access_key_secret"],
    )


def storage_client(args, credentials=None):
    if getattr(sys, "frozen", False):
        return NativeClient(args, credentials)

    # Only the independent deployment CLI supports SDK credential discovery.
    import botocore.session
    from botocore.config import Config

    region = args.oss_region
    endpoint = args.endpoint
    require(
        region or not (args.oss_internal or args.oss_windows_credential),
        "OSS options require --oss-region",
    )
    if region:
        require(
            not endpoint and re.fullmatch(r"[a-z][a-z0-9-]{1,48}", region),
            "use a region ID without a custom endpoint",
        )
        require(
            re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", args.bucket),
            "expected an OSS bucket name",
        )
        suffix = "-internal" if args.oss_internal else ""
        host = f"oss-{region}{suffix}.aliyuncs.com"
        endpoint = "https://" + host
    elif endpoint:
        url = urlsplit(endpoint)
        require(
            url.scheme == "https"
            or (url.scheme == "http" and url.hostname in ("127.0.0.1", "::1")),
            "HTTPS required outside loopback",
        )
    client = botocore.session.get_session().create_client(
        "s3",
        endpoint_url=endpoint,
        region_name=region or getattr(args, "s3_region", None),
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "virtual" if region else "path"},
            ignore_configured_endpoint_urls=True,
            retries={"total_max_attempts": 1}
            if getattr(args, "no_retry", False)
            else None,
            **(
                dict(
                    request_checksum_calculation="when_required",
                    response_checksum_validation="when_required",
                )
                if region
                else {}
            ),
        ),
        **(oss_credentials() if args.oss_windows_credential else credentials or {}),
    )
    if region:

        def sign_oss(request, operation_name, **kwargs):
            url = urlsplit(request.url)
            require(
                url.scheme == "https" and url.netloc == f"{args.bucket}.{host}",
                "unexpected OSS destination",
            )
            # OSS rejects S3 If-None-Match on PUT. Preserve create-only writes.
            if operation_name == "PutObject":
                request.headers["x-oss-forbid-overwrite"] = "true"

        client.meta.events.register("before-sign.s3", sign_oss)
    elif endpoint and credentials:

        def keep_origin(request, **kwargs):
            dest = urlsplit(request.url)
            require(
                (dest.scheme, dest.netloc) == (url.scheme, url.netloc),
                "unexpected S3 destination",
            )

        client.meta.events.register("before-sign.s3", keep_origin)
    return client


class Bucket:
    def __init__(self, args, client=None):
        self.client = client or storage_client(args)
        self.create_only = {} if args.oss_region else {"IfNoneMatch": "*"}
        self.bucket = args.bucket
        self.prefix = safe_name(args.prefix) + "/"
        self.uploaded = 0
        self.reused = 0
        self.known = set()
        self.cache = (
            IndexCache(args.index_cache, args.cache_mib * 1024**2)
            if args.index_cache
            else None
        )
        self.layout = getattr(args, "layout", "compact")
        self.base = getattr(args, "base", None)
        self.probes = getattr(args, "probes", 0)
        self.adaptive = getattr(args, "adaptive", False)
        require(0 <= self.probes <= 4096, "invalid probe count")
        self.model_dir = getattr(args, "model_dir", None)
        self.worker = None
        self.pinned = (None, None)
        self.lock = threading.Lock()
        self.idle_seconds = getattr(args, "idle_seconds", 300)
        require(0 <= self.idle_seconds <= 86400, "invalid worker idle timeout")
        self.timer = None

    def _expire(self):
        with self.lock:
            if threading.current_thread() is self.timer and self.worker:
                self.worker.stop()
                self.timer = None

    def close(self):
        with self.lock:
            if self.timer:
                self.timer.cancel()
                self.timer = None
            if self.worker:
                self.worker.close()
                self.worker = None

    @property
    def hits(self):
        return self.cache.hits if self.cache else 0

    def index_block(self, key):
        return (
            self.cache.read(check_digest(key), self.get)
            if self.cache
            else self.get(key)
        )

    def put(self, data, group="blocks"):
        key = digest(data)
        path = self.prefix + group + "/" + key
        if path not in self.known:
            try:
                head = self.client.head_object(Bucket=self.bucket, Key=path)
                require(
                    head["ContentLength"] == len(data)
                    and head["Metadata"].get("sha256") == key,
                    "invalid existing object",
                )
                self.reused += 1
            except (ClientError, NativeError) as e:
                if e.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
                    raise
                self.client.put_object(
                    Bucket=self.bucket,
                    Key=path,
                    Body=data,
                    Metadata={"sha256": key},
                    **self.create_only,
                )
                self.uploaded += 1
            self.known.add(path)
        return key

    def get(self, key, group="blocks"):
        item = self.client.get_object(
            Bucket=self.bucket, Key=self.prefix + group + "/" + check_digest(key)
        )
        limit = BLOCK if group == "blocks" else MAX_MANIFEST
        with closing(item["Body"]) as body:
            require(item["ContentLength"] <= limit, "oversize object")
            data = body.read(limit + 1)
        require(digest(data) == key, "object digest mismatch")
        return data

    def upload_file(self, path, sha):
        result = []
        actual = hashlib.sha256()
        for data in blocks(path):
            actual.update(data)
            result.append(self.put(data))
        require(actual.hexdigest() == sha, "input changed during publication")
        return result

    def publish(self, kb, workspace, backup):
        subprocess.run(
            [kb, "backup", "--data-dir", workspace, "--backup-dir", backup],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        manifest = json.loads((backup / "backup-manifest.json").read_bytes())
        if self.layout in ("compact", "tiered"):
            from shards import publish

            return publish(self, backup, manifest, kb)
        require(
            not self.base and manifest["format"] == 1,
            "legacy layout requires a non-partitioned project and no base",
        )
        index = {}
        originals = {}
        for name in ("agent-records.sqlite3", ".agent-domain-context.txt"):
            manifest["files"].pop(name, None)
        for file, sha in inventory(backup):
            # Check before transmission as well as during the upload.
            with file.open("rb") as stream:
                require(
                    hashlib.file_digest(stream, "sha256").hexdigest() == sha,
                    "rescan changed original before publishing",
                )
            if sha not in originals:
                originals[sha] = {
                    "size": file.stat().st_size,
                    "blocks": self.upload_file(file, sha),
                }
        for name, sha in manifest["files"].items():
            index[name] = self.upload_file(backup / safe_name(name), sha)
        doc = json.dumps(
            {"version": 1, "backup": manifest, "index": index, "originals": originals},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        require(len(doc) <= MAX_MANIFEST, "snapshot manifest too large")
        key = self.put(doc, "snapshots")
        return {
            "snapshot": key,
            "originals": len(originals),
            "uploaded": self.uploaded,
            "reused": self.reused,
        }

    def materialize(self, kb, doc, folder):
        require(
            doc["version"] == 1 and doc["backup"]["format"] == 1, "unsupported snapshot"
        )
        backup = folder / "backup"
        require(
            doc["index"].keys() == doc["backup"]["files"].keys(), "index incomplete"
        )
        for name, parts in doc["index"].items():
            path = backup / safe_name(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                for key in parts:
                    stream.write(self.index_block(key))
        (backup / "backup-manifest.json").write_text(
            json.dumps(doc["backup"]), encoding="utf8"
        )
        target = folder / "compute"
        subprocess.run(
            [kb, "restore", "--backup-dir", backup, "--data-dir", target],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        (target / "readers.lock").touch()
        return target

    def manifest(self, snapshot, cached=False):
        if cached and self.cache:
            raw = self.cache.read(
                check_digest(snapshot),
                lambda key: self.get(key, "snapshots"),
                max_bytes=MAX_MANIFEST,
            )
        else:
            raw = self.get(snapshot, "snapshots")
        if raw.startswith((b"HKB2Z", b"HKB3Z")):
            from shards import inflate

            raw = inflate(raw[5:], MAX_MANIFEST)
        return json.loads(raw)

    def query(self, kb, snapshot, cmd, folder, *, exhaustive=False):
        pinned, doc = self.pinned
        if pinned != check_digest(snapshot):
            doc = self.manifest(snapshot)
            if doc["version"] == 3:
                self.pinned = (snapshot, doc)
        if doc["version"] == 3:
            from shards import query
            from resident import Resident

            if cmd[0] != "search":
                return query(self, kb, snapshot, cmd, folder, doc)
            with self.lock:
                if self.worker is None:
                    self.worker = Resident(kb)
                if self.timer:
                    self.timer.cancel()
                    self.timer = None
                try:
                    return query(
                        self,
                        kb,
                        snapshot,
                        cmd,
                        folder,
                        doc,
                        worker=self.worker,
                        exhaustive=exhaustive,
                    )
                finally:
                    if self.idle_seconds:
                        self.timer = threading.Timer(self.idle_seconds, self._expire)
                        self.timer.daemon = True
                        self.timer.start()
        if doc["version"] == 2:
            from shards import query

            return query(self, kb, snapshot, cmd, folder, doc)
        target = self.materialize(kb, doc, folder)
        return self.execute(kb, snapshot, cmd, target, doc["originals"])

    def execute(self, kb, snapshot, cmd, target, originals, count_leaves=1):
        # The CLI receives no S3 connection data in its arguments or snapshot.
        env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
        env["HETEROKB_ARCHIVE_VIEW"] = str(target)
        env.pop("HETEROKB_ARCHIVE_BATCH", None)
        if count_leaves > 1:
            env["HETEROKB_ARCHIVE_BATCH"] = str(count_leaves)
        count = 0
        with subprocess.Popen(
            [kb, *cmd, "--data-dir", target],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as proc:
            try:
                result, count = self.response(proc, originals)
                return {
                    "snapshot": snapshot,
                    "originals_read": count,
                    "index_cache_hits": self.hits,
                    "result": result,
                }
            except BaseException:
                proc.kill()
                raise

    def response(self, proc, originals, resident=False):
        count = 0
        line = proc.stdout.readline()
        while line.startswith(b"KB-OBJECT/1 "):
            sha = check_digest(line.split()[1].decode("ascii"))
            entry = originals[sha]
            size = entry["size"]
            proc.stdin.write(size.to_bytes(8, "little"))
            for key in entry["blocks"]:
                data = self.get(key)
                size -= len(data)
                require(size >= 0, "invalid object length")
                proc.stdin.write(data)
            require(size == 0, "truncated object")
            proc.stdin.flush()
            count += 1
            line = proc.stdout.readline()
        output = line
        if resident:
            require(line.endswith(b"\n"), "archive worker exited")
        else:
            proc.stdin.close()
            output += proc.stdout.read()
            require(proc.wait() == 0, "snapshot query failed")
        result = json.loads(output)
        require(
            not result.get("stale_sources")
            and not result.get("missing_objects")
            and result.get("status") != "stale",
            "incomplete cloud evidence",
        )
        require(
            count or not (result.get("evidence") or result.get("status") == "current"),
            "kb did not verify remote originals",
        )
        return result, count


def storage_options(parser):
    parser.add_argument("--kb", type=Path, required=True)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--endpoint")
    parser.add_argument(
        "--oss-region", help="Aliyun OSS region ID, for example cn-beijing"
    )
    parser.add_argument(
        "--oss-internal",
        action="store_true",
        help="Use the same-region OSS internal endpoint",
    )
    parser.add_argument(
        "--oss-windows-credential",
        action="store_true",
        help="Use Windows credential HeteroKB/Aliyun/OSS",
    )
    parser.add_argument(
        "--adaptive",
        action="store_true",
        help="Choose probes dynamically, expand ambiguous or incomplete requests",
    )
    parser.add_argument(
        "--probes",
        type=int,
        default=0,
        help="Tiered semantic shards to probe, plus identifier hits. 0 searches all",
    )
    parser.add_argument(
        "--model-dir", type=Path, help="Tiered compute node's local E5 directory"
    )
    parser.add_argument(
        "--idle-seconds",
        type=int,
        default=300,
        help="Release idle tiered worker after N seconds (0 keeps it resident)",
    )
    parser.add_argument("--index-cache", type=Path)
    parser.add_argument("--cache-mib", type=int, default=512)
    parser.add_argument("--prefix", default="heterokb/v1")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    storage_options(parser)
    sub = parser.add_subparsers(dest="action", required=True)
    publish = sub.add_parser("publish")
    publish.add_argument("--data-dir", type=Path, required=True)
    publish.add_argument(
        "--layout", choices=["tiered", "compact", "full"], default="tiered"
    )
    publish.add_argument(
        "--base", help="Reuse unchanged shards from this immutable snapshot"
    )
    search = sub.add_parser("search")
    search.add_argument("snapshot")
    search.add_argument("query")
    search.add_argument(
        "--mode", choices=["lexical", "hybrid", "vector"], default="lexical"
    )
    search.add_argument("--top-k", type=int, choices=range(1, 21), default=5)
    evidence = sub.add_parser("evidence")
    evidence.add_argument("snapshot")
    evidence.add_argument("object_id")
    evidence.add_argument("file_version", type=int)
    args = parser.parse_args()
    kb = args.kb.resolve(strict=True)
    if args.oss_windows_credential and (args.endpoint or not args.oss_region):
        parser.error(
            "Windows OSS credentials require --oss-region and cannot use --endpoint"
        )
    bucket = Bucket(args)
    with tempfile.TemporaryDirectory(prefix="kb-s3-") as tmp:
        folder = Path(tmp).resolve()
        if args.action == "publish":
            reply = bucket.publish(kb, args.data_dir, folder / "source")
        else:
            if args.action == "search":
                require(not args.query.startswith("-"), "invalid query")
                cmd = [
                    "search",
                    args.query,
                    "--retrieval-mode",
                    args.mode,
                    "--hops",
                    "0",
                    "--limit",
                    str(args.top_k),
                    "--top-k",
                    str(args.top_k),
                ]
            else:
                require(
                    not args.object_id.startswith("-") and args.file_version > 0,
                    "invalid reference",
                )
                cmd = [
                    "evidence",
                    "--object-id",
                    args.object_id,
                    "--file-version",
                    str(args.file_version),
                ]
            try:
                reply = bucket.query(kb, args.snapshot, cmd, folder)
            finally:
                bucket.close()
        print(json.dumps(reply, ensure_ascii=False))


if __name__ == "__main__":
    main()
