"""Local search engines over a published replica. Only data crosses the wire."""

from collections import defaultdict
import native
import hashlib
import json
import os
import shutil

from federated_index import db
from hub import Problem, require
from replica_features import VISUAL
from replica_locks import locked

ASSETS = {
    "e5": "HKB_E5_MODEL",
    "fixed": "HKB_VISION_MODEL",
    "naflex": "HKB_NAFLEX_MODEL",
}


def purge(path):
    with locked(path):
        root = path.with_suffix(".engines")
        if root.exists():
            shutil.rmtree(root)


def embed(profile, text):
    return native.query_vector(profile, text, os.environ[ASSETS[profile]])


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


def build(c, profile, prefix, path, subset=None, *, call=None):
    dim = 384 if profile == "e5" else 768

    def batches():
        rows = []
        if subset:
            condition = "files.key IN (" + ",".join("?" for _ in subset) + ")"
            params = subset
        else:
            condition = "files.key>=? AND files.key<?"
            params = (prefix, prefix + "g")
        for oid, key, raw in c.execute(
            f"""SELECT oid,key,value FROM files CROSS JOIN refs USING(key)
                         WHERE {condition} ORDER BY files.key""", params,
        ):
            item = json.loads(raw)
            if profile in item:
                rows.append((oid, key, item[profile], None))
            elif (
                profile == "e5"
                and item["kind"] in ("chunk", "message")
                and item["excerpt"]
            ):
                rows.append((oid, key, None, item["excerpt"]))
            if len(rows) == 512:
                yield rows
                rows = []
        if rows:
            yield rows
        yield None

    temp = path.with_suffix(".building")
    if temp.exists():
        shutil.rmtree(temp)
    (call or native.call)(
        "build",
        path=str(temp.resolve()),
        dim=dim,
        model=os.environ.get("HKB_E5_MODEL"),
        frames=batches(),
    )
    temp.rename(path)


def nearest(c, root, stamp, profile, query, k, keys, delta=None):
    q = embed(profile, query)
    # Filtering a full exact scan down to a handful of changed files can
    # keep doubling take until every vector has crossed the worker pipe.
    # Build one bounded, content-addressed subset without evicting full shards.
    subset = sorted(delta) if delta and len(delta) <= 128 else None
    if subset:
        parts = {"": hashlib.sha256(json.dumps(subset).encode()).hexdigest()}
        directory = root / ("delta-" + profile)
    else:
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
            build(c, profile, prefix, path, subset)
        take = k
        while True:
            count, result = native.call(
                "nearest",
                path=str(path.resolve()),
                vector=q,
                take=take,
                exact=keys is not None,
            )
            found = [
                (d, oid, key) for d, oid, key in result if keys is None or keys(key)
            ]
            if len(found) >= k or take >= count:
                matches.extend(found[:k])
                break
            take = min(count, take * 2)
    hits = []
    for distance, oid, key in sorted(matches)[:k]:
        row = c.execute(
            "SELECT value FROM refs JOIN files USING(key) WHERE oid=? AND key=?",
            (oid, key),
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
            item.setdefault("retrieval", dict(relation="MATCH")).setdefault(
                "channels", []
            ).append(name)
    return [hits[oid] for oid in sorted(scores, key=scores.get, reverse=True)[:limit]]


def search(index, args, unchanged, delta, partial):
    mode = args["retrieval_mode"]
    query = args["query"]
    limit = args.get("limit", 10)
    require(
        mode
        in (
            "vector",
            "hybrid",
            "guided",
            "contextual",
            "prepared",
            "vision",
            "multimodal",
        )
    )
    require(isinstance(query, str) and 0 < len(query) <= 4096 and not partial)
    k = max(20, limit)
    groups = []
    try:
        with locked(index.path), db(index.path, True) as c:
            stamp = c.execute("SELECT stamp FROM state").fetchone()[0]
            root = index.path.with_suffix(".engines")
            root.mkdir(exist_ok=True, mode=0o700)
            keys = delta.__contains__ if delta is not None else None
            if unchanged and c.execute("SELECT 1 FROM pending LIMIT 1").fetchone():
                excluded = {
                    r[0]
                    for r in c.execute(
                        "SELECT key FROM files WHERE key NOT IN (SELECT key FROM pending)"
                    )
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
            if mode != "vision" and (
                mode != "multimodal" or os.environ.get("HKB_E5_MODEL")
            ):
                groups.append(("e5", nearest(c, root, stamp, "e5", query, k, keys, delta)))
            if mode in ("vision", "multimodal"):
                profiles = [p for p in VISUAL if os.environ.get(ASSETS[p])]
                require(profiles, "视觉模型不可用")
                for profile in profiles:
                    groups.append(
                        (profile, nearest(c, root, stamp, profile, query, k, keys, delta))
                    )
        return fuse(groups, limit)
    except Problem:
        raise
    except Exception as e:
        raise Problem("联邦检索引擎不可用") from e
