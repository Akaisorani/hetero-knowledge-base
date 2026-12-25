"""Small single-node OSS reader for HeteroKB v2/v3 snapshots and private records."""

import hashlib
import heapq
import hmac
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import native
from kb_s3 import Bucket, check_digest, digest, require
from native_objects import Client as storage_client, ClientError
from cloud_tiers import MIB, RESERVE, Tiers
from shards import db, unpack
from tiered import Originals


def tokens(text):
    words = []
    for part in re.findall(r"[a-z0-9_]+|[\u3400-\u4dbf\u4e00-\u9fff]+", text.lower()):
        if part.isascii():
            words.append(part)
        else:
            for i, char in enumerate(part):
                if i:
                    words.append(part[i - 1 : i + 1])
                words.append(char)
    return list(dict.fromkeys(words))


def ranks(folder, query, vector, limit):
    terms = tokens(query)[:64]
    scores = {}
    if terms:
        with db(folder / "lexical.sqlite") as lex:
            expr = " OR ".join('"' + t + '"' for t in terms)
            for i, (oid,) in enumerate(
                lex.execute(
                    "SELECT id FROM chunks WHERE chunks MATCH ? ORDER BY rank LIMIT ?",
                    (expr, limit),
                )
            ):
                scores[oid] = 1 / (61 + i)
    if vector is not None:
        path = folder / "vectors/chunks.lance"
        if path.is_dir():
            _, ids = native.replica.call(
                "archive_nearest", path=str(path.resolve()), vector=vector, take=limit
            )
            for i, oid in enumerate(ids):
                scores[oid] = scores.get(oid, 0) + 1 / (61 + i)
    return heapq.nlargest(limit, scores.items(), key=lambda item: item[1])


class Cloud:
    def __init__(self, root, config, secret, host):
        self.root = root
        self.model = Path(config.get("model", "/opt/heterokb-model"))
        self.options = dict(
            oss_region=config["region"],
            oss_internal=True,
            endpoint=None,
            bucket=config["bucket"],
            oss_windows_credential=False,
        )
        self.client = storage_client(
            SimpleNamespace(**self.options), config["credentials"]
        )
        self.archive = self.store("hkb-server/" + host + "/memory", cache=False)
        self.cache = self.store("hkb-server/" + host + "/cache").cache
        self.key = AESGCM(secret)
        self.index_key = hmac.digest(secret, b"term index", "sha256")
        self.tiers = None

    def attach(self, db):
        self.tiers = Tiers(db, self)
        self.trim()
        return self.tiers

    def release(self):
        native.replica.close()

    def store(self, prefix, cache=True):
        require(re.fullmatch(r"[\w./-]{1,240}", prefix), "invalid prefix")
        return Bucket(
            SimpleNamespace(
                **self.options,
                prefix=prefix,
                index_cache=self.root / "cache" if cache else None,
                cache_mib=8192,
            ),
            self.client,
        )

    def trim(self, force=False):
        state = self.tiers.status()
        capacity = min(state["cache_mib"] * MIB, max(0, state["free_bytes"] - RESERVE))
        if force or capacity != self.cache.capacity:
            self.cache.capacity = 0 if force else capacity
            with self.cache.lock():
                self.cache.trim(0)

    def terms(self, text):
        # No titles or body fragments in the local search index.
        return " ".join(
            hmac.digest(self.index_key, t.encode(), "sha256")[:8].hex()
            for t in tokens(text)
        )

    def put(self, scope, data):
        nonce = os.urandom(12)
        raw = nonce + self.key.encrypt(nonce, data, scope.encode())
        return self.tiers.put(digest(raw), raw)

    def archive_pack(self, raw):
        key = digest(raw)
        try:
            self.archive.client.put_object(
                Bucket=self.archive.bucket,
                Key=self.archive.prefix + "blocks/" + key,
                Body=raw,
                Metadata={"sha256": key},
            )
        except ClientError as exc:
            if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 409:
                raise
        require(self.archive.get(key) == raw, "archive read-back failed")
        return key

    def block(self, store, key):
        try:
            return self.cache.read(key, store.get)
        except OSError:
            return store.get(key)

    def read(self, scope, key):
        raw = self.tiers.read(key)
        return self.key.decrypt(raw[:12], raw[12:], scope.encode())

    def snapshot(self, prefix, sha):
        require(not prefix.startswith("hkb-server/"), "reserved prefix")
        store = self.store(prefix, cache=False)
        store.cache = self.cache
        doc = store.manifest(check_digest(sha), cached=True)
        require(doc["version"] in (2, 3) and doc["shards"], "unsupported snapshot")
        return store, doc

    def verify(self, store, entry, sha):
        h = hashlib.sha256()
        size = 0
        for key in entry["blocks"]:
            block = self.block(store, key)
            h.update(block)
            size += len(block)
        require(size == entry["size"] and h.hexdigest() == sha, "invalid original")

    def documents(
        self, space, query=None, oid=None, version=None, limit=5, hybrid=False
    ):
        sha = space["snapshot"]
        if not sha:
            return []
        store, doc = self.snapshot(space["prefix"], sha)
        if oid:
            require(oid.startswith(sha + "."), "snapshot changed")
            oid = oid[65:]
        vector = None
        if hybrid and not oid:
            profile = doc.get("profile") or {}
            require(
                profile.get("model")
                == "multilingual-e5-small@614241f6-fp32-mean-l2-window480-v1",
                "unsupported model",
            )
            # One embedding per query, reused across all pieces of the snapshot.
            vector = native.replica.call(
                "embed", model=str(self.model.resolve()), profile="e5", text=query
            )
        best = []
        for entry in doc["shards"].values():
            item = (
                store.manifest(entry["detail"], cached=True)
                if doc["version"] == 3
                else entry
            )
            groups = (
                ["catalog"]
                if oid
                else ["catalog", "lexical"] + (["vector"] if hybrid else [])
            )
            size = sum(n for g in groups for _, n, _ in item["indexes"][g]["files"])
            require(
                size + min(self.cache.capacity, size)
                < shutil.disk_usage(self.root).free - RESERVE,
                "not enough staging space",
            )
            with tempfile.TemporaryDirectory(dir=self.root / "staging") as temp:
                folder = Path(temp)
                for group in groups:
                    unpack(store, folder, item["indexes"][group])
                gen = item["generation"]
                generation = folder / "generations" / f"g{gen}"
                if oid:
                    hits = [(oid, 1)]
                else:
                    hits = ranks(generation, query, vector, limit)
                originals = Originals(store)
                originals.include(item)
                with db(folder / "catalog.db") as cat:
                    for ident, score in hits:
                        row = cat.execute(
                            "SELECT object_json FROM knowledge_objects o JOIN sources s "
                            "ON o.source_id=s.source_id WHERE generation=? AND object_id=? AND s.enabled=1",
                            (gen, ident),
                        ).fetchone()
                        if not row:
                            continue
                        obj = json.loads(row[0])
                        source = obj["source"]
                        if oid and source["version"] != version:
                            continue
                        hashes = [source["file_hash"]]
                        visual = source.get("visual") or {}
                        if visual.get("type") == "external_subtitle":
                            hashes.append(visual["sha256"])
                        hit = dict(
                            object_id=sha + "." + ident,
                            file_version=source["version"],
                            file_name=re.split(r"[/\\]", source["path"])[-1],
                            snapshot=sha,
                        )
                        if oid:
                            require(
                                len(obj["text"].encode()) <= 256 * 1024,
                                "excerpt too large",
                            )
                            hit["text"] = obj["text"]
                        else:
                            hit["excerpt"] = obj["text"][:1200]
                        best.append((score, hit, {h: originals[h] for h in hashes}))
                best = heapq.nlargest(limit, best, key=lambda x: x[0])
        checked = set()
        for _, _, originals in best:
            for h, entry in originals.items():
                if h not in checked:
                    self.verify(store, entry, h)
                    checked.add(h)
        return [hit for _, hit, _ in best]
