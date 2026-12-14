"""V3 immutable root -> shard descriptors, with separate paged lexical/ID filters."""

import base64
import json
import math
import re
import struct
import subprocess
import zlib

from kb_s3 import MAX_MANIFEST, require
from shards import encode, matches, db


def packed(value):
    raw = encode(value)
    require(len(raw) <= MAX_MANIFEST, "metadata page too large")
    data = b"HKB3Z" + zlib.compress(raw, 3)
    require(len(data) <= MAX_MANIFEST, "packed page too large")
    return data


def centers(vectors):
    return [
        base64.b64encode(struct.pack(f"<{len(row)}e", *row)).decode("ascii")
        for row in vectors
    ]


def score(vectors, query):
    # Empty leaves are conservatively visited, never dropped on a missing profile.
    if not vectors:
        return float("inf")
    fmt = struct.Struct(f"<{len(query)}e")
    return max(
        sum(
            a * b for a, b in zip(query, fmt.unpack(base64.b64decode(v, validate=True)))
        )
        for v in vectors
    )


def split_originals(store, item):
    # Route a verification request by digest range. Small leaves stay inline.
    originals = item["originals"]
    if len(originals) <= 512:
        return
    ordered = sorted(originals)
    pages = []
    for pos in range(0, len(ordered), 512):
        keys = ordered[pos : pos + 512]
        page = {k: originals[k] for k in keys}
        pages.append([keys[0], keys[-1], store.put(packed(page), "snapshots")])
    item["originals"] = {}
    item["original_pages"] = pages


class Originals(dict):
    def __init__(self, store):
        super().__init__()
        self.store = store
        self.pages = []

    def include(self, item):
        self.update(item["originals"])
        self.pages.extend(item.get("original_pages", []))

    def __missing__(self, key):
        for low, high, sha in self.pages:
            if low <= key <= high:
                entry = self.store.manifest(sha, cached=True).get(key)
                if entry:
                    self[key] = entry
                    return entry
        raise KeyError("unknown original digest")


class Directory:
    def __init__(self, store, previous):
        self.store = store
        self.previous = previous
        self.profile = previous.get("profile")
        self.filters = {}

    def add(self, key, kb, folder, gen, item):
        with db(folder / "catalog.db") as cat:
            record = cat.execute(
                "SELECT value FROM knowledge_state WHERE key=?",
                (f"search-header:{gen}",),
            ).fetchone()
            require(record, "missing shard model header")
            model, local, empty = json.loads(record[0])
        identity = {"model": model, "local_model": local}
        if self.profile is None:
            self.profile = identity
        require(self.profile["model"] == model, "mixed models cannot be routed")
        vectors = (
            []
            if empty
            else json.loads(
                subprocess.check_output(
                    [
                        kb,
                        "__archive-profile",
                        folder / f"generations/g{gen}/vectors",
                        model,
                    ],
                    timeout=180,
                )
            )
        )
        self.filters[key] = [item.pop("terms"), item.pop("ids")]
        count = len(item["originals"])
        split_originals(self.store, item)
        return dict(
            fingerprint=item["fingerprint"],
            count=count,
            centers=centers(vectors),
            detail=self.store.put(packed(item), "snapshots"),
        )

    def finish(self, entries):
        # Stable pages. Only changed pages need an old copy when applying a delta.
        old_pages = self.previous.get("pages", [])
        owners = {k: page for page in old_pages for k in page["keys"]}
        pages = []
        keys = sorted(entries)
        for off in range(0, len(keys), 64):
            part = keys[off : off + 64]
            first = owners.get(part[0])
            if first and first["keys"] == part and not self.filters.keys() & set(part):
                pages.append(first)
                continue
            contents = {}
            loaded = {}
            for k in part:
                if k in self.filters:
                    contents[k] = self.filters.pop(k)
                else:
                    sha = owners[k]["sha"]
                    if sha not in loaded:
                        loaded[sha] = self.store.manifest(sha)
                    contents[k] = loaded[sha][k]
            pages.append(
                dict(keys=part, sha=self.store.put(packed(contents), "snapshots"))
            )
        return packed(
            dict(version=3, profile=self.profile, shards=entries, pages=pages)
        )


def route(store, doc, worker, mode, question, terms, *, exhaustive=False):
    entries = doc["shards"]
    keys = list(entries)
    approx = False
    if mode in ("vector", "hybrid"):
        profile = doc["profile"]
        if store.model_dir and profile["local_model"]:
            profile = dict(
                profile,
                local_model=dict(
                    profile["local_model"],
                    directory=str(store.model_dir.resolve(strict=True)),
                ),
            )
        vector = worker.encode(profile, question, store)
        adaptive = getattr(store, "adaptive", False)
        budget = store.probes or (
            max(2, math.ceil(math.sqrt(len(keys)))) if adaptive else 0
        )
        if exhaustive or not budget or budget >= len(keys):
            return list(entries.values()), False
        # Multi-fact questions may need low scoring leaves. Never narrow these automatically.
        if adaptive and (
            re.search(
                r"分别|同时|对比|比较|哪些|汇总|所有|跨群|变更|前后|追溯|以及|和|与|及|、|\b(?:all|both|compare|and|versus|changes)\b",
                question,
                re.I,
            )
            or len(set(re.findall(r"[a-zA-Z]+[_-]\w*\d+", question, re.ASCII))) > 1
        ):
            return list(entries.values()), False
        scores = {k: score(entries[k]["centers"], vector) for k in keys}
        ranked = sorted(keys, key=lambda k: (-scores[k], k))
        if adaptive:
            # Include ties and near neighbours of the best centroid, without arbitrary cuts.
            threshold = scores[ranked[0]] - 0.035
            budget = max(budget, sum(v >= threshold for v in scores.values()))
        selected = set(ranked[:budget])
        # Preserve selective identifiers (ticket IDs, constants, version codes).
        terms = (
            [
                w
                for w in re.findall(r"[a-z0-9_]+", question.lower())
                if len(w) >= 3 and ("_" in w or any(c.isdigit() for c in w))
            ]
            if mode == "hybrid"
            else []
        )
        approx = True
    else:
        if not terms:
            return list(entries.values()), False
        selected = set()
    if terms:
        for page in doc["pages"]:
            if selected.issuperset(page["keys"]):
                continue
            filters = store.manifest(page["sha"], cached=True)
            for key in page["keys"]:
                if key not in selected and matches(
                    filters[key][int(mode is None)], terms
                ):
                    selected.add(key)
    return [entries[k] for k in keys if k in selected], approx and len(selected) < len(
        entries
    )
