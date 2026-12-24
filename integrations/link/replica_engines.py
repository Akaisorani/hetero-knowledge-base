"""Local search engines over a published replica. Only data crosses the wire."""

from collections import defaultdict
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import threading

from federated_index import db
from hub import Problem, require
from replica_features import VISUAL, vector

ASSETS = {
    "e5": (
        "HKB_E5_MODEL",
        "model.onnx",
        "ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665",
        "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
    ),
    "fixed": (
        "HKB_VISION_MODEL",
        "text_model_quantized.onnx",
        "3a0603d3a00c05a80a6ded4743c16aaac7b1e62cdcc7e362e7ce418659b96400",
        "cb9140fae3ac5122c972d37adf83e1248471a38147ad76f8215c8872c6fd8322",
    ),
    "naflex": (
        "HKB_NAFLEX_MODEL",
        "text_model_int8.onnx",
        "e44087163914b7c4ea536fdb457983c04586de53d990f934056245f769fc1316",
        "58a1696e79c9d97937389ed116f552a15c84811d7b8023918b86f4bc5775b1b0",
    ),
}
# Serialize model loads, derived index publication and withdrawal. SQLite readers
# hold a consistent snapshot even if the next generation commits concurrently.
LOCK = threading.RLock()


def purge(path):
    with LOCK:
        root = path.with_suffix(".engines")
        if root.exists():
            shutil.rmtree(root)


@lru_cache(maxsize=2)
def encoder(profile, folder):
    import onnxruntime as ort
    from tokenizers import Tokenizer

    _, name, sha, toksha = ASSETS[profile]
    model = folder / name
    if not model.is_file():
        model = folder / "onnx" / name
    files = [(model, sha), (folder / "tokenizer.json", toksha)]
    if profile == "naflex":
        files.append(
            (
                model.with_suffix(".onnx_data"),
                "07a9bd04bab8bff9c7962b40a929742267ea898c68eb0b5ac91af1974816333e",
            )
        )
    for path, expected in files:
        with path.open("rb") as f:
            check = hashlib.sha256()
            for chunk in iter(lambda: f.read(1 << 20), b""):
                check.update(chunk)
            require(check.hexdigest() == expected, "模型校验失败")
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 1
    opts.inter_op_num_threads = 1
    opts.enable_cpu_mem_arena = False
    tok = Tokenizer.from_file(str(folder / "tokenizer.json"))
    tok.no_padding()
    tok.no_truncation()
    return tok, ort.InferenceSession(str(model), opts, providers=["CPUExecutionProvider"])


def embed(profile, text, passage=False):
    import numpy as np

    tok, model = encoder(profile, Path(os.environ[ASSETS[profile][0]]))
    names = {x.name for x in model.get_inputs()}
    if profile == "e5":
        prefix = tok.encode("passage: " if passage else "query: ", add_special_tokens=False).ids
        tokens = tok.encode(text, add_special_tokens=False).ids
        vec = np.zeros(384, dtype=np.float32)
        for i in range(0, max(1, len(tokens)), 416):
            ids = np.array([[0, *prefix, *tokens[i : i + 480], 2]], dtype=np.int64)
            inputs = dict(input_ids=ids, attention_mask=np.ones_like(ids))
            if "token_type_ids" in names:
                inputs["token_type_ids"] = np.zeros_like(ids)
            vec += model.run(None, inputs)[0][0].mean(axis=0)
            if i + 480 >= len(tokens):
                break
    else:
        ids = tok.encode(text.lower(), add_special_tokens=False).ids[:63] + [1]
        inputs = dict(input_ids=np.array([ids + [0] * (64 - len(ids))], dtype=np.int64))
        if "attention_mask" in names:
            inputs["attention_mask"] = np.array([[1] * len(ids) + [0] * (64 - len(ids))], dtype=np.int64)
        vec = model.run(["pooler_output" if profile == "fixed" else "embeddings"], inputs)[0].reshape(-1)
    norm = np.linalg.norm(vec)
    require(np.isfinite(norm) and norm > 0)
    return vec / norm


def shards(c, root, stamp):
    # Stable content-addressed partitions. Only changed partitions need a rebuild.
    manifest = root / "shards.json"
    if manifest.exists():
        cached = json.loads(manifest.read_bytes())
        if cached["stamp"] == stamp:
            return cached["parts"]
    count = c.execute("SELECT count(*) FROM files").fetchone()[0]
    n = 2 if count > 500000 else 1 if count > 10000 else 0
    parts = defaultdict(hashlib.sha256)
    for (key,) in c.execute("SELECT key FROM files ORDER BY key"):
        parts[key[:n]].update(key.encode("ascii"))
    ids = {p: h.hexdigest() for p, h in parts.items()}
    temp = root / "shards.tmp"
    temp.write_text(json.dumps(dict(stamp=stamp, parts=ids)), encoding="ascii")
    temp.replace(manifest)
    return ids


def build(c, profile, prefix, path):
    import lance
    import numpy as np
    import pyarrow as pa

    dim = 384 if profile == "e5" else 768
    schema = pa.schema(
        [("oid", pa.string()), ("key", pa.string()), ("vector", pa.list_(pa.float32(), dim))]
    )

    def batches():
        rows = []
        for oid, key, raw in c.execute(
            """SELECT oid,key,value FROM files CROSS JOIN refs USING(key)
                         WHERE files.key>=? AND files.key<? ORDER BY files.key""",
            (prefix, prefix + "g"),
        ):
            item = json.loads(raw)
            if profile in item:
                vec = np.frombuffer(vector(item[profile], dim), dtype="<f4")
            elif profile == "e5" and item["kind"] in ("chunk", "message") and item["excerpt"]:
                vec = embed(profile, item["excerpt"], True)
            else:
                continue
            rows.append(dict(oid=oid, key=key, vector=vec))
            if len(rows) == 1024:
                yield pa.RecordBatch.from_pylist(rows, schema=schema)
                rows = []
        if rows:
            yield pa.RecordBatch.from_pylist(rows, schema=schema)

    temp = path.with_suffix(".building")
    if temp.exists():
        shutil.rmtree(temp)
    dataset = lance.write_dataset(pa.RecordBatchReader.from_batches(schema, batches()), str(temp))
    count = dataset.count_rows()
    if count >= 2048:
        dataset.create_index("vector", "IVF_FLAT", metric="cosine", num_partitions=math.isqrt(count))
    del dataset
    temp.rename(path)


def nearest(c, root, stamp, profile, query, k, keys):
    import lance

    q = embed(profile, query)
    parts = shards(c, root, stamp)
    directory = root / profile
    directory.mkdir(exist_ok=True)
    valid = set(parts.values())
    for old in directory.glob("*.lance"):
        if old.stem not in valid:
            shutil.rmtree(old)
    matches = []
    for prefix, part in parts.items():
        path = directory / (part + ".lance")
        if not path.exists():
            build(c, profile, prefix, path)
        ds = lance.dataset(str(path))
        count = ds.count_rows()
        if not count:
            continue
        take = min(count, k)
        while True:
            params = dict(
                column="vector", q=q, k=take, metric="cosine", use_index=keys is None and count >= 2048
            )
            if params["use_index"]:
                params["nprobes"] = max(16, math.isqrt(count) // 4)
            result = ds.to_table(columns=["oid", "key", "_distance"], nearest=params)
            found = [
                (r["_distance"], r["oid"], r["key"])
                for r in result.to_pylist()
                if keys is None or keys(r["key"])
            ]
            if len(found) >= k or take >= count:
                matches.extend(found[:k])
                break
            take = min(count, take * 2)
    hits = []
    for distance, oid, key in sorted(matches)[:k]:
        row = c.execute(
            "SELECT value FROM refs JOIN files USING(key) WHERE oid=? AND key=?", (oid, key)
        ).fetchone()
        if row:
            item = public(json.loads(row[0]))
            item["retrieval"] = dict(
                relation="VECTOR_MATCH" if profile == "e5" else "VISUAL_MATCH",
                profile=profile,
                similarity=1 - distance,
            )
            hits.append(item)
    return hits


def public(item):
    for field in ("e5", "model", "links", "fixed", "naflex"):
        item.pop(field, None)
    item["excerpt"] = item["excerpt"][:1800]
    return item


def fuse(groups, limit):
    scores = defaultdict(float)
    hits = {}
    for name, rows in groups:
        for i, row in enumerate(rows):
            oid = row["object_id"]
            scores[oid] += 1 / (61 + i)
            if oid in hits and "retrieval" in row:
                hits[oid]["retrieval"].update(row["retrieval"])
            item = hits.setdefault(oid, row)
            item.setdefault("retrieval", dict(relation="MATCH")).setdefault("channels", []).append(name)
    return [hits[oid] for oid in sorted(scores, key=scores.get, reverse=True)[:limit]]


def search(index, args, unchanged, delta, partial):
    mode = args["retrieval_mode"]
    query = args["query"]
    limit = args.get("limit", 10)
    require(mode in ("vector", "hybrid", "guided", "contextual", "prepared", "vision", "multimodal"))
    require(isinstance(query, str) and 0 < len(query) <= 4096 and not partial)
    k = max(20, limit)
    groups = []
    try:
        with LOCK, db(index.path, True, worker=True) as c:
            stamp = c.execute("SELECT stamp FROM state").fetchone()[0]
            root = index.path.with_suffix(".engines")
            root.mkdir(exist_ok=True, mode=0o700)
            keys = delta.__contains__ if delta is not None else None
            if unchanged and c.execute("SELECT 1 FROM pending LIMIT 1").fetchone():
                excluded = {
                    r[0]
                    for r in c.execute("SELECT key FROM files WHERE key NOT IN (SELECT key FROM pending)")
                }

                def keys(key):
                    return key not in excluded

            if mode not in ("vector", "vision"):
                groups.append(
                    (
                        "lexical",
                        index.query(
                            dict(args, retrieval_mode="lexical", limit=k),
                            unchanged,
                            delta,
                            partial,
                            connection=c,
                        ),
                    )
                )
            if mode != "vision" and (mode != "multimodal" or os.environ.get("HKB_E5_MODEL")):
                groups.append(("e5", nearest(c, root, stamp, "e5", query, k, keys)))
            if mode in ("vision", "multimodal"):
                profiles = [p for p in VISUAL if os.environ.get(ASSETS[p][0])]
                require(profiles, "视觉模型不可用")
                for profile in profiles:
                    groups.append((profile, nearest(c, root, stamp, profile, query, k, keys)))
        return fuse(groups, limit)
    except Problem:
        raise
    except Exception as e:
        raise Problem("联邦检索引擎不可用") from e
