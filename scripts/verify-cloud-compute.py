"""Small reproducible A/B. Default: loopback S3. --live-oss explicitly opts into real writes."""

import argparse
import asyncio
import hashlib
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import uvicorn
from botocore.exceptions import ClientError
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integrations" / "s3"))
from kb_s3 import Bucket, require, storage_client  # noqa: E402
from cloud_mcp import create_app  # noqa: E402
from index_cache import IndexCache  # noqa: E402

LIMIT = 8 * 1024 * 1024


def usage(path):
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


class Meter:
    """One shared SDK client, no automatic retries. Reserve two requests per owned key."""

    def __init__(self, config):
        self.client = storage_client(config)
        self.bucket = config.bucket
        self.prefix = config.prefix + "/"
        self.ops = Counter()
        self.upload = self.download = 0
        self.created = {}
        self.sizes = {}
        self.cleanup = False
        for name in (
            "head_object",
            "get_object",
            "put_object",
            "delete_object",
            "list_objects_v2",
        ):
            setattr(self, name, self.meter(name, getattr(self.client, name)))

    def meter(self, name, method):
        def call(**kw):
            target = kw.get("Key", kw.get("Prefix", ""))
            require(
                target.startswith(self.prefix) and kw["Bucket"] == self.bucket,
                "outside isolated test scope",
            )
            if not self.cleanup:
                require(
                    self.ops.total() + 2 * len(self.created) + 4 <= 256,
                    "request budget",
                )
                require(
                    name in ("head_object", "get_object", "put_object"),
                    "unsupported action",
                )
            if name == "put_object":
                require(self.upload + len(kw["Body"]) <= LIMIT, "upload budget")
                self.upload += len(kw["Body"])
            if name == "get_object":
                require(
                    target in self.sizes
                    and self.download + self.sizes[target] <= LIMIT,
                    "download budget",
                )
            self.ops[name] += 1
            result = method(**kw)
            if name == "put_object":
                self.created[target] = result.get("VersionId")
                self.sizes[target] = len(kw["Body"])
            if name == "get_object":
                self.download += result["ContentLength"]
            return result

        return call

    def clean(self):
        self.cleanup = True
        errors = []
        for key, version in reversed(list(self.created.items())):
            params = dict(Bucket=self.bucket, Key=key)
            if version:
                params["VersionId"] = version
            try:
                self.delete_object(**params)
                self.head_object(**params)
            except ClientError as e:
                if (
                    e.operation_name == "HeadObject"
                    and e.response["ResponseMetadata"]["HTTPStatusCode"] == 404
                ):
                    continue
            except Exception:
                pass
            errors.append(key)
        if errors:
            print("Check these test keys:", errors)
            raise RuntimeError("incomplete cleanup")
        result = self.list_objects_v2(Bucket=self.bucket, Prefix=self.prefix, MaxKeys=1)
        require(
            not result.get("Contents") and not result.get("IsTruncated"),
            "test prefix not empty",
        )
        return dict(
            removed=len(self.created),
            prefix_empty=True,
            requests=self.ops.total(),
            by_api=dict(self.ops),
            uploaded=self.upload,
            downloaded=self.download,
        )


@contextmanager
def serve(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(
                app, access_log=False, log_level="critical", proxy_headers=False
            )
        )
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            for _ in range(150):
                if server.started:
                    break
                time.sleep(0.05)
            require(server.started, "MCP did not start")
            yield f"http://127.0.0.1:{port}/mcp"
        finally:
            server.should_exit = True
            thread.join(5)


async def verify_mcp(url, path, token, snapshot, concurrent=False, tiered=False,rotate=None):
    async with httpx.AsyncClient(trust_env=False, timeout=60) as http:
        assert (await http.post(url, json={})).status_code == 401
        http.headers["Authorization"] = "Bearer " + token
        assert (
            await http.post(url, headers={"Origin": "https://example.org"}, json={})
        ).status_code == 403
        async with streamable_http_client(
            url, http_client=http, terminate_on_close=False
        ) as (rx, tx, _):
            async with ClientSession(rx, tx) as session:
                await session.initialize()
                tools = await session.list_tools()
                assert {t.name for t in tools.tools} == {
                    "search_knowledge",
                    "get_evidence",
                }
                search = await session.call_tool(
                    "search_knowledge", {"query": "SHIP_821", "top_k": 1}
                )
                assert search.structuredContent, search.content
                row = search.structuredContent["citations"][0]
                assert row["snapshot"] == snapshot and "三人" in row["excerpt"]
                ref = {k: row[k] for k in ("snapshot", "file_version", "object_id")}
                read = await session.call_tool("get_evidence", ref)
                assert read.structuredContent, read.content
                assert (
                    "三人" in read.structuredContent["text"]
                    and read.structuredContent["file_hash"] == row["file_hash"]
                )
                if tiered:
                    for full in [False, True]:
                        search = await session.call_tool(
                            "search_knowledge",
                            {
                                "query": "SHIP_821 飞船复核",
                                "retrieval_mode": "hybrid",
                                "top_k": 3,
                                "exhaustive": full,
                            },
                        )
                        data = search.structuredContent
                        assert data and data["shards_total"] == 3
                        assert data["approximate"] is (not full)
                        assert (data["shards_read"] == 3) is full
                        assert row["file_hash"] in [
                            r["file_hash"] for r in data["citations"]
                        ]
                if concurrent:
                    replies = await asyncio.gather(
                        session.call_tool("get_evidence", ref),
                        session.call_tool("search_knowledge", {"query": "SHIP_821"}),
                    )
                    assert all(not r.isError for r in replies)
                    assert (
                        replies[0].structuredContent["text"]
                        == read.structuredContent["text"]
                    )
                    assert replies[1].structuredContent["citations"][0] == row
                assert (
                    await session.call_tool(
                        "get_evidence", dict(ref, snapshot="0" * 64)
                    )
                ).isError
                if rotate:
                    new_version=rotate()
                    assert (await session.call_tool("get_evidence",ref)).isError
                    hit=await session.call_tool("search_knowledge",{"query":"SHIP_821"})
                    row2=hit.structuredContent["citations"][0]
                    assert row2["snapshot"]==new_version and "四人" in row2["excerpt"]
                assert (await session.call_tool("apply_knowledge_change", {})).isError
        path.write_text("", encoding="ascii")
        assert (await http.post(url, json={})).status_code == 401


def exercise(args, root, config, meter):
    kb = args.kb.resolve(strict=True)
    model = "test"
    if args.model:
        model = root / "model"
        model.mkdir()
        for name in ("model.onnx", "tokenizer.json", "manifest.json"):
            shutil.copyfile(args.model / name, model / name)

    def run(*cmd):
        proc = subprocess.run(
            [kb, *cmd], capture_output=True, encoding="utf8", timeout=180
        )
        require(proc.returncode == 0, proc.stderr[-400:])
        return json.loads(proc.stdout)

    def bucket(layout, base=None):
        current = SimpleNamespace(
            **vars(config),
            layout=layout,
            base=base,
            index_cache=root / ("cache-" + layout),
            cache_mib=4,
        )
        current.prefix += "/" + layout
        store = Bucket(current, client=meter)
        return store

    src = root / "documents"
    src.mkdir()
    texts = [
        "SHIP_821 飞船项目发布规定。测试报告必须经过两人复核，每次发布前保留复核记录。",
        "LAMP_432 美术馆新展灯光在周五闭馆后调试。",
        "LAKE_322 湖畔市集南门九点开放，商家从东侧入场。",
        "HALL_122 音乐厅座位预订安排和票价。",
        "FARM_891 雨季前应检查农场的排水渠。",
        "CAKE_550 周日的烘焙课程教授蛋糕装饰。",
    ]
    for i, text in enumerate(texts):
        (src / f"entry-{i}.md").write_text(text, encoding="utf8")
    old, new = root / "full", root / "compact"
    model_args = ["--model-dir", model] if args.model else ["--embedding", "test"]
    run("ingest", "--root", src, "--data-dir", old, *model_args)
    sid = run(
        "large-source", "register", new, src, "md", model, "--files-per-part", "2"
    )["source_id"]
    scan = run("large-source", "scan", new, sid)
    require(
        scan["published"] == 3 and scan["files"] == len(texts), "fixture scan failed"
    )
    report = {}

    def measure(label, fn):
        start = time.monotonic()
        before = (meter.ops.total(), meter.upload, meter.download)
        result = fn()
        report[label] = dict(
            ms=round((time.monotonic() - start) * 1000, 1),
            requests=meter.ops.total() - before[0],
            upload=meter.upload - before[1],
            download=meter.download - before[2],
        )
        return result

    def publish(label, layout, base=None):
        store = bucket(layout, base)
        result = measure(label, lambda: store.publish(kb, root / layout, root / label))
        for k in ("uploaded", "unchanged_shards", "changed_shards", "removed_shards"):
            if k in result:
                report[label][k] = result[k]
        return result["snapshot"]

    v1 = publish("full_initial", "full")
    v2 = publish("compact_initial", "compact")
    assert (
        publish("identical", "compact", v2) == v2 and not report["identical"]["upload"]
    )
    (src / "entry-0.md").write_text(texts[0].replace("两人", "三人"), encoding="utf8")
    run("ingest", "--root", src, "--data-dir", old, *model_args)
    assert (
        run("large-source", "scan", new, sid, "--refresh")["report"]["read_files"] == 1
    )
    updated = publish("compact_update", "compact", v2)
    assert updated != v2 and report["compact_update"]["unchanged_shards"] == 2
    publish("full_update", "full")
    if not args.live_oss:
        # Separate loopback-only meter; the public-cloud test budget stays unchanged.
        local = SimpleNamespace(**vars(config))
        local.prefix += "-tiered"
        local.index_cache = root / "cache-tiered"
        local.cache_mib = 4
        local.layout = "tiered"
        local.probes = 1
        tiered_meter = Meter(local)
        tiered_store = Bucket(local, client=tiered_meter)
        tiered_snap = tiered_store.publish(kb, new, root / "tiered")["snapshot"]
        (src/"entry-0.md").write_text(texts[0].replace("两人","四人"),encoding="utf8")
        run("large-source","scan",new,sid,"--refresh")
        tiered_store.base=tiered_snap
        rotated=tiered_store.publish(kb,new,root/"tiered-next")["snapshot"]
    for folder in (src, old, new):
        folder.rename(root / ("detached-" + folder.name))

    def query(layout, snap, label, cmd):
        store = bucket(layout)
        cache = root / ("cache-" + layout)
        peak = 0
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            folder = Path(tmp)
            execute = store.execute

            def observed(*a, **kw):
                nonlocal peak
                peak = max(peak, usage(folder) + usage(cache))
                return execute(*a, **kw)

            store.execute = observed
            reply = measure(label, lambda: store.query(kb, snap, cmd, folder))
            report[label].update(
                peak_staged_bytes=peak,
                cache_bytes=usage(cache),
                shards=reply.get("shards_read", 1),
                cache_hits=reply["index_cache_hits"],
                originals=reply["originals_read"],
            )
            return reply["result"]

    def search(q, mode="lexical"):
        return [
            "search",
            q,
            "--retrieval-mode",
            mode,
            "--top-k",
            "1",
            "--limit",
            "1",
            "--hops",
            "0",
        ]

    def evidence(row):
        return [
            "evidence",
            "--object-id",
            row["object_id"],
            "--file-version",
            str(row["source"]["version"]),
        ]

    for layout, snap in (("full", v1), ("compact", v2)):
        for phase in ("cold", "warm", "hybrid", "hybrid_warm"):
            cmd = (
                search("飞船项目测试报告由几人复核", "hybrid")
                if phase.startswith("hybrid")
                else search("SHIP_821")
            )
            result = query(layout, snap, layout + "_" + phase, cmd)
            row = result["evidence"][0]
            assert "两人" in row["excerpt"] and result["test_embedding"] == (
                not args.model
            )
            if layout == "compact":
                assert row["source"]["source_id"] == sid
                assert report["compact_" + phase]["shards"] == (
                    3 if phase.startswith("hybrid") else 1
                )
        proof = query(layout, snap, layout + "_read", evidence(row))
        assert proof["status"] == "current" and proof["text"].strip() == texts[0]
        assert proof["source"]["file_hash"] == row["source"]["file_hash"]
    assert not query("compact", updated, "miss", search("ABSENT_123"))["evidence"]
    assert report["miss"]["shards"] == 0
    if not args.live_oss:
        assert query("compact", updated, "chinese", search("飞船"))["evidence"]
        assert report["chinese"]["shards"] == 1
        assert query("compact", updated, "stale", evidence(row))["status"] != "current"
    token = secrets.token_urlsafe(32)
    tokens = root / "readers"
    tokens.write_text(hashlib.sha256(token.encode()).hexdigest(), encoding="ascii")
    with serve(create_app(bucket("compact"), kb, updated, tokens)) as url:
        measure(
            "mcp",
            lambda: asyncio.run(
                verify_mcp(url, tokens, token, updated, concurrent=not args.live_oss)
            ),
        )
    if not args.live_oss:
        tokens.write_text(hashlib.sha256(token.encode()).hexdigest(), encoding="ascii")
        try:
            from cloud_admin import activate
            pin=root/"current"
            activate(tiered_store,tiered_snap,pin)
            def rotate():
                activate(tiered_store,rotated,pin)
                return rotated
            with serve(create_app(tiered_store, kb, pin, tokens)) as url:
                asyncio.run(
                    verify_mcp(
                        url, tokens, token, tiered_snap, concurrent=True, tiered=True,rotate=rotate
                    )
                )
            assert tiered_store.worker.starts == 1
        finally:
            tiered_store.close()
            report["tiered_mcp"] = tiered_meter.clean()
        print(
            "PASS: tiered MCP approximate + exhaustive + pinned read + revocation",
            flush=True,
        )
    report["mcp"]["verified"] = True
    return report


def cache_test(root):
    cache = IndexCache(root / "unit-cache", 16)
    items = {
        hashlib.sha256(data).hexdigest(): data
        for data in [b"A" * 8, b"B" * 8, b"C" * 8]
    }
    a, b, c = items
    for key in (a, b, a, c):
        assert cache.read(key, items.get) == items[key]
        time.sleep(0.02)
    assert cache.hits == 1 and cache.evictions == 1 and usage(cache.root) == 16
    assert not (cache.root / (b + ".kb-block")).exists()
    (cache.root / (a + ".kb-block")).write_bytes(b"invalid")
    assert cache.read(a, items.get) == items[a] and cache.repairs == 1
    IndexCache(cache.root, 0)
    assert usage(cache.root) == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", type=Path, default=Path("target/release/kb.exe"))
    parser.add_argument("--model", type=Path)
    parser.add_argument("--live-oss", action="store_true")
    parser.add_argument("--bucket")
    parser.add_argument("--oss-region")
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    require(__debug__, "do not disable test assertions")
    if args.live_oss:
        require(
            args.bucket and args.oss_region and args.model,
            "specify test bucket, region and model",
        )
    server = None
    config = SimpleNamespace(
        prefix="heterokb-tests/" + uuid.uuid4().hex,
        oss_windows_credential=args.live_oss,
        oss_region=args.oss_region if args.live_oss else None,
        oss_internal=False,
        endpoint=None,
        bucket=args.bucket if args.live_oss else "kb-shared-test",
        no_retry=True,
    )
    if not args.live_oss:
        from moto.server import ThreadedMotoServer

        logging.getLogger("werkzeug").setLevel(logging.ERROR)
        os.environ.update(
            AWS_DEFAULT_REGION="us-east-1",
            AWS_EC2_METADATA_DISABLED="true",
            AWS_ACCESS_KEY_ID="test",
            AWS_SECRET_ACCESS_KEY="test",
            NO_PROXY="127.0.0.1",
        )
        server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
        server.start()
        config.endpoint = "http://127.0.0.1:" + str(server.get_host_and_port()[1])
    try:
        meter = Meter(config)
        if server:
            meter.client.create_bucket(Bucket=config.bucket)
        print("Test prefix:", config.prefix, flush=True)
        with tempfile.TemporaryDirectory(
            dir=args.scratch.resolve(strict=True), prefix="kb-cloud-"
        ) as tmp:
            cache_test(Path(tmp))
            report = {
                "model": "E5" if args.model else "test",
                "backend": "OSS" if args.live_oss else "Moto",
                "files": 6,
                "partitions": 3,
            }
            try:
                report["metrics"] = exercise(args, Path(tmp), config, meter)
            finally:
                report["transfer"] = meter.clean()
                print(report["transfer"], flush=True)
            report["status"] = "PASS"
            if args.report:
                with args.report.open("x", encoding="utf8") as f:
                    json.dump(report, f, indent=2)
                    f.write("\n")
            print("PASS", flush=True)
    finally:
        if server:
            server.stop()


if __name__ == "__main__":
    main()
