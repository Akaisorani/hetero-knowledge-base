"""Offline stress of the real manifest codec, object reader and shard selector.

One million descriptors, one synthetic vector and one sparse term per logical
file. A disk object adapter and NumPy stand in for S3 transport, E5 and Lance.
This intentionally has no endpoint or credential options.
"""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
from statistics import mean, median
import subprocess
import sys
import tempfile
import time
import threading
from types import SimpleNamespace

os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
os.environ["OMP_NUM_THREADS"] = "1"
import numpy as np
import psutil
from botocore.exceptions import ClientError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integrations" / "s3"))
from kb_s3 import Bucket, MAX_MANIFEST, require  # noqa: E402
from tiered import split_originals, Originals, Directory, centers, packed, route  # noqa: E402
from shards import encode, bloom  # noqa: E402

N = 250
PER = 4000
DIM = 384
TESTS = 12
TOP = 5


class Disk:
    """Only a test namespace in a fresh private temp directory, no networking."""

    def __init__(self, root):
        self.root = root
        self.bytes = self.calls = 0

    def path(self, key):
        result = (self.root / key).resolve()
        require(result.is_relative_to(self.root), "object outside scratch")
        return result

    def head_object(self, *, Bucket, Key):
        path = self.path(Key)
        if not path.exists():
            raise ClientError(
                {"ResponseMetadata": {"HTTPStatusCode": 404}}, "HeadObject"
            )
        return dict(ContentLength=path.stat().st_size, Metadata=dict(sha256=path.name))

    def put_object(self, *, Bucket, Key, Body, **_):
        dest = self.path(Key)
        dest.parent.mkdir(exist_ok=True, parents=True)
        with dest.open("xb") as f:
            f.write(Body)

    def get_object(self, *, Bucket, Key):
        path = self.path(Key)
        size = path.stat().st_size
        self.calls += 1
        self.bytes += size
        return dict(ContentLength=size, Body=path.open("rb"))


def connect(root, probes=0):
    return Bucket(
        SimpleNamespace(
            bucket="offline",
            prefix="local",
            index_cache=None,
            oss_region=None,
            probes=probes,
        ),
        client=Disk(root),
    )


def norm(x):
    return x / np.linalg.norm(x, axis=-1, keepdims=True)


def build(root):
    store = connect(root)
    rng = np.random.default_rng(81209)

    def noise(n):
        return norm(rng.standard_normal((n, DIM), dtype=np.float32))

    topics = noise(128)
    questions = norm(topics[:TESTS] + 0.8 * noise(TESTS))
    np.save(root / "questions.npy", questions)
    directory = Directory(store, {})
    directory.profile = dict(model="synthetic-384", local_model=None)
    entries = {}
    # Serialize one v2 entry at a time to measure the exact uncompressed
    # envelope size without attempting to load an oversized legacy snapshot.
    legacy = len(encode({"version": 2, "shards": {}}))
    for n in range(N):
        key = f"part-{n:04}"
        ids = [(n * 4 + i) % 128 for i in range(4)]
        topics_in_leaf = norm(topics[ids] + 0.55 * noise(4))
        vectors = norm(np.repeat(topics_in_leaf, PER // 4, axis=0) + 1.45 * noise(PER))
        representative = norm(vectors.reshape(4, -1, DIM)[:, :256].mean(axis=1))
        # A shared keyword may be present in unrelated documents.
        terms = np.where(
            rng.random(PER) < 0.3,
            np.repeat(ids, PER // 4),
            rng.integers(0, 128, size=PER),
        ).astype("<u4")
        body = vectors.astype("<f4").tobytes() + terms.tobytes()
        block = store.put(body)
        originals = {}
        for i in range(PER):
            raw = f"Simulated note {n * PER + i:09d}".encode()
            sha = hashlib.sha256(raw).hexdigest()
            originals[sha] = {"size": len(raw), "blocks": [sha]}
        # No original payloads: this simulator ends at ranking.
        item = dict(
            originals=originals,
            indexes={"synthetic": block},
            source=None,
            generation=1,
            fingerprint=block,
        )
        words = bloom((f"term_{t}",) for t in np.unique(terms))
        objids = bloom((k,) for k in originals)
        legacy += (
            len(encode({key: dict(item, terms=words, ids=objids)})) - 2 + int(n > 0)
        )
        directory.filters[key] = [words, objids]
        split_originals(store, item)
        entries[key] = dict(
            fingerprint=block,
            count=PER,
            centers=centers(representative),
            detail=store.put(packed(item), "snapshots"),
        )
    root_data = directory.finish(entries)
    sha = store.put(root_data, "snapshots")
    lookup = Originals(store)
    lookup.include(store.manifest(entries["part-0000"]["detail"]))
    for i in [0, 100, PER - 1]:
        expected = hashlib.sha256(f"Simulated note {i:09d}".encode()).hexdigest()
        assert lookup[expected]["blocks"] == [expected]
    (root / "pin").write_text(sha)
    return dict(
        files=N * PER,
        dimensions=DIM,
        shards=N,
        raw_index_bytes=len(body) * N,
        legacy_json_bytes=legacy,
        legacy_limit=MAX_MANIFEST,
        tiered_root_bytes=len(root_data),
        objects=sum(1 for f in (root / "local").rglob("*") if f.is_file()),
    )


def query(root, probes):
    store = connect(root, probes)
    process = psutil.Process()
    baseline = process.memory_info().rss
    stop = threading.Event()
    rss = []

    def monitor():
        while not stop.wait(0.005):
            rss.append(process.memory_info().rss)

    watcher = threading.Thread(target=monitor, daemon=True)
    watcher.start()
    timer = time.perf_counter()
    doc = store.manifest((root / "pin").read_text())
    load_ms = round((time.perf_counter() - timer) * 1000, 2)
    records = []
    for topic, q in enumerate(np.load(root / "questions.npy")):
        store.client.bytes = store.client.calls = 0
        timer = time.perf_counter()
        worker = SimpleNamespace(encode=lambda *_: q.tolist())
        selected, _ = route(store, doc, worker, "hybrid", "held out topic", [])
        best = []
        for entry in selected:
            manifest = store.manifest(entry["detail"])
            assert entry["count"] == PER
            data = store.get(manifest["indexes"]["synthetic"])
            matrix = np.frombuffer(data, dtype="<f4", count=PER * DIM).reshape(PER, DIM)
            keyword = np.frombuffer(data, dtype="<u4", offset=PER * DIM * 4)
            scores = 0.8 * (matrix @ q) + 0.2 * (keyword == topic)
            best.extend(
                (float(scores[i]), entry["fingerprint"] + str(i))
                for i in np.argpartition(scores, -TOP)[-TOP:]
            )
            best = sorted(best, reverse=True)[:TOP]
            del data, matrix, manifest
        records.append(
            dict(
                ms=round((time.perf_counter() - timer) * 1000, 2),
                download=store.client.bytes,
                requests=store.client.calls,
                shards=len(selected),
                hits=[k for _, k in best],
            )
        )
    stop.set()
    watcher.join()
    return dict(
        load_root_ms=load_ms,
        base_rss=baseline,
        peak_rss=max(rss + [process.memory_info().rss]),
        records=records,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--read", type=Path)
    parser.add_argument("--probes", type=int)
    args = parser.parse_args()
    require(__debug__ and not args.report.exists(), "choose a fresh report file")
    if args.read:
        result = query(args.read, args.probes)
    else:
        with tempfile.TemporaryDirectory(dir=".local", prefix="million-") as tmp:
            root = Path(tmp).resolve()
            result = build(root)
            result.update(
                backend="offline disk adapter",
                scorer="synthetic 0.8 cosine + 0.2 keyword",
                queries=TESTS,
                top_k=TOP,
                runs={},
            )
            print(result, flush=True)
            for count in (0, 4, 16, 64):
                path = root / f"query-{count}.json"
                subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        __file__,
                        "--read",
                        root,
                        "--probes",
                        str(count),
                        "--report",
                        path,
                    ],
                    check=True,
                )
                run = json.loads(path.read_text())
                records = run["records"]
                if not count:
                    reference = [r["hits"] for r in records]
                for i, r in enumerate(records):
                    hits = r.pop("hits")
                    r["overlap"] = len(set(hits) & set(reference[i])) / TOP
                    r["top1"] = hits[0] == reference[i][0]
                latency = sorted(r["ms"] for r in records)
                run.update(
                    p50=round(median(latency), 2),
                    p95=latency[math.ceil(0.95 * TESTS) - 1],
                    mean_download=mean(r["download"] for r in records),
                    mean_requests=mean(r["requests"] for r in records),
                    overlap_at_5=mean(r["overlap"] for r in records),
                    match_at_1=mean(r["top1"] for r in records),
                )
                result["runs"][str(count or N)] = run
                print(
                    count or N,
                    {k: v for k, v in run.items() if k != "records"},
                    flush=True,
                )
            result["status"] = "PASS"
    args.report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
