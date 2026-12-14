"""Immutable v2 cloud snapshots. Native published partitions are the routing unit."""

import base64
import hashlib
import json
import re
import sqlite3
import tempfile
import zlib
from contextlib import closing
from pathlib import Path

from kb_s3 import MAX_MANIFEST, digest, inventory, require, safe_name

RAW = 4 * 1024 * 1024
FILTER = 16 * 1024


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def db(path):
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True))


def positions(term):
    data = hashlib.sha256(term.encode()).digest()
    return [
        int.from_bytes(data[i : i + 3], "big") % (FILTER * 8) for i in range(0, 12, 3)
    ]


def bloom(terms):
    bits = bytearray(FILTER)
    for (word,) in terms:
        for bit in positions(word):
            bits[bit // 8] |= 1 << (bit % 8)
    return base64.b64encode(zlib.compress(bits)).decode("ascii")


def inflate(data, limit):
    decoder = zlib.decompressobj()
    result = decoder.decompress(data, limit + 1)
    require(
        len(result) <= limit and decoder.eof and not decoder.unused_data,
        "invalid compressed index",
    )
    return result


def matches(encoded, terms):
    if not encoded or not terms:
        return True
    bits = inflate(base64.b64decode(encoded, validate=True), FILTER)
    require(len(bits) == FILTER, "bad shard filter")
    return any(
        all(bits[i // 8] & (1 << (i % 8)) for i in positions(word)) for word in terms
    )


def lexical_terms(query):
    # Only prune if the query can be tokenized exactly like Rust's lexical::tokenize.
    # FTS uses OR. Keep the whole shard if any possible term is present.
    if len(query) > 512 or not re.fullmatch(
        r"[a-zA-Z0-9_\u3400-\u4dbf\u4e00-\u9fff \t\r\n]+", query
    ):
        return []
    words = re.findall(r"[a-z0-9_]+|[\u3400-\u4dbf\u4e00-\u9fff]+", query.lower())
    terms = []
    for word in words:
        if word.isascii():
            terms.append(word)
        else:
            terms.extend(word)
            terms.extend(word[i : i + 2] for i in range(len(word) - 1))
    return terms


def leaves(root, manifest):
    with db(root / "catalog.db") as parent:
        sources = parent.execute(
            "SELECT source_id,kind,enabled FROM sources"
        ).fetchall()
    require(
        sources
        and all(
            enabled and kind in ("sharded", "filesystem", "filesystem_file")
            for _, kind, enabled in sources
        ),
        "use only enabled native sources",
    )
    if manifest["generation"] > 0:
        yield "base", root, manifest["generation"], None
    for sid, kind, _ in sorted(sources):
        if kind != "sharded":
            continue
        require(re.fullmatch("source-[a-f0-9-]{36}", sid), "invalid source id")
        folder = root / "partitioned-sources" / sid
        with db(folder / "inventory.db") as plan:
            require(
                plan.execute("SELECT phase FROM pass").fetchone() == ("idle",),
                "finish the scan before publishing",
            )
            require(
                not plan.execute(
                    "SELECT 1 FROM inventory WHERE dirty OR removed LIMIT 1"
                ).fetchone(),
                "resolve scan errors before publishing",
            )
            for n, gen, count, pending in plan.execute(
                "SELECT id,generation,files,pending FROM partitions ORDER BY id"
            ):
                require(not pending and gen is not None, "unpublished partition")
                if count:
                    yield f"{sid}/{n}", folder / f"part-{n:06}", gen, sid


def pack(store, folder, files):
    parts = []
    buffer = bytearray()

    def flush():
        if buffer:
            parts.append(store.put(zlib.compress(buffer, level=3)))
            buffer.clear()

    entries = []
    for name, sha in sorted(files.items()):
        actual = hashlib.sha256()
        size = 0
        with (folder / safe_name(name)).open("rb") as f:
            while block := f.read(RAW - len(buffer)):
                size += len(block)
                actual.update(block)
                buffer.extend(block)
                if len(buffer) == RAW:
                    flush()
        require(actual.hexdigest() == sha, "index changed during publication")
        entries.append([name, size, sha])
    flush()
    return {"files": entries, "parts": parts}


def unpack(store, target, group):
    parts = iter(group["parts"])
    data = b""
    for name, size, sha in group["files"]:
        path = target / safe_name(name)
        require(
            name in (".knowledge-workspace", "catalog.db")
            or re.fullmatch(r"generations/g[0-9]+/(lexical\.sqlite|vectors/.+)", name),
            "unexpected index path",
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        actual = hashlib.sha256()
        with path.open("xb") as f:
            while size > 0:
                if not data:
                    data = memoryview(inflate(store.index_block(next(parts)), RAW))
                    require(data, "empty packed index")
                n = min(size, len(data))
                actual.update(data[:n])
                f.write(data[:n])
                data = data[n:]
                size -= n
        require(size == 0 and actual.hexdigest() == sha, "invalid shard file")
    require(not data and next(parts, None) is None, "trailing shard data")


def publish(store, root, manifest, kb):
    tiered = store.layout == "tiered"
    previous = {}
    old = {}
    if store.base:
        previous = store.manifest(store.base)
        require(
            previous.get("version") == (3 if tiered else 2),
            "base layout must match in this prefix",
        )
        old = previous["shards"]
    if tiered:
        from tiered import Directory

        directory_index = Directory(store, previous)
    result = {}
    reused = 0
    original_count = 0
    grouped = {}
    for name, sha in manifest["files"].items():
        match = re.match(r"partitioned-sources/[^/]+/part-[0-9]+/", name)
        prefix = match[0] if match else ""
        grouped.setdefault(prefix, {})[name[len(prefix) :]] = sha
    for key, folder, gen, sid in leaves(root, manifest):
        prefix = "" if folder == root else folder.relative_to(root).as_posix() + "/"
        files = grouped[prefix]
        directory = f"generations/g{gen}/"
        groups = {
            "catalog": {
                name: files[name] for name in [".knowledge-workspace", "catalog.db"]
            },
            "lexical": {
                directory + "lexical.sqlite": files[directory + "lexical.sqlite"]
            },
            "vector": {
                name: sha
                for name, sha in files.items()
                if name.startswith(directory + "vectors/")
            },
        }
        fingerprint = digest(encode([key, gen, groups]))
        prior = old.get(key)
        same = prior and prior["fingerprint"] == fingerprint
        if tiered and prior and not same:
            prior = store.manifest(prior["detail"])
            for _, _, page in prior.get("original_pages", []):
                prior["originals"].update(store.manifest(page))
        originals = {}
        for file, sha in inventory(folder, allow_sharded=folder == root):
            with file.open("rb") as stream:
                require(
                    hashlib.file_digest(stream, "sha256").hexdigest() == sha,
                    "rescan changed original before publishing",
                )
            if not same and sha not in originals:
                previous_file = prior and prior["originals"].get(sha)
                originals[sha] = previous_file or {
                    "size": file.stat().st_size,
                    "blocks": store.upload_file(file, sha),
                }
        if same:
            result[key] = prior
            reused += 1
        else:
            with db(folder / "catalog.db") as cat:
                ids = bloom(
                    cat.execute(
                        "SELECT object_id FROM knowledge_objects WHERE generation=?",
                        (gen,),
                    )
                )
            with db(folder / directory / "lexical.sqlite") as lex:
                lex.execute(
                    "CREATE VIRTUAL TABLE temp.words USING fts5vocab(main,chunks,row)"
                )
                words = bloom(lex.execute("SELECT term FROM words"))
            result[key] = {
                "generation": gen,
                "source": sid,
                "fingerprint": fingerprint,
                "originals": originals,
                "ids": ids,
                "terms": words,
                "indexes": {
                    name: pack(store, folder, items) for name, items in groups.items()
                },
            }
            if tiered:
                result[key] = directory_index.add(key, kb, folder, gen, result[key])
        original_count += (
            result[key]["count"] if tiered else len(result[key]["originals"])
        )
    require(result, "no published shards")
    if tiered:
        doc = directory_index.finish(result)
    else:
        doc = encode({"version": 2, "shards": result})
        require(len(doc) <= MAX_MANIFEST, "snapshot manifest too large")
        doc = b"HKB2Z" + zlib.compress(doc)
        require(len(doc) <= MAX_MANIFEST, "packed manifest too large")
    snapshot = store.base if digest(doc) == store.base else store.put(doc, "snapshots")
    return dict(
        snapshot=snapshot,
        originals=original_count,
        uploaded=store.uploaded,
        reused=store.reused,
        shards=len(result),
        unchanged_shards=reused,
        changed_shards=len(result) - reused,
        removed_shards=len(old.keys() - result.keys()),
    )


def query(store, kb, snapshot, cmd, folder, doc, worker=None, exhaustive=False):
    search = cmd[0] == "search"
    if search:
        mode = cmd[cmd.index("--retrieval-mode") + 1]
        require(
            mode in ("lexical", "hybrid", "vector")
            and cmd[cmd.index("--hops") + 1] == "0",
            "unsupported cloud search",
        )
        limit = int(cmd[cmd.index("--top-k") + 1])
        terms = lexical_terms(cmd[1]) if mode == "lexical" else []
    else:
        require(cmd[0] == "evidence", "unsupported operation")
        terms = [cmd[cmd.index("--object-id") + 1]]
        mode = None
    groups = ["catalog"]
    if mode in ("lexical", "hybrid"):
        groups.append("lexical")
    if mode in ("vector", "hybrid"):
        groups.append("vector")
    shards = doc["shards"]
    rows = []
    result = None
    opened = originals = 0
    tiered = doc["version"] == 3
    approximate = False
    if tiered:
        from tiered import route

        selected, approximate = route(
            store, doc, worker, mode, cmd[1], terms, exhaustive=exhaustive
        )
    else:
        selected = [
            s
            for s in shards.values()
            if matches(s["terms" if search else "ids"], terms)
        ]
    first_pass = len(selected)
    if approximate and store.adaptive:
        visited = {e["detail"] for e in selected}
        # Append untouched leaves only if the first pass cannot fill the result.
        pending = [e for e in shards.values() if e["detail"] not in visited]
    else:
        pending = []
    width = 8 if search else 1
    start = 0
    while start < len(selected):
        batch = selected[start : start + width]
        start += len(batch)
        if tiered:
            batch = [store.manifest(entry["detail"], cached=True) for entry in batch]
        with (
            worker.staging(len(batch))
            if worker
            else tempfile.TemporaryDirectory(dir=folder)
        ) as work:
            target = Path(work)
            sources = {}
            from tiered import Originals

            files = Originals(store)
            for n, item in enumerate(batch):
                leaf = target / f"leaf-{n}" if worker or len(batch) > 1 else target
                for group in groups:
                    unpack(store, leaf, item["indexes"][group])
                (leaf / "readers.lock").touch()
                files.include(item)
                if item["source"]:
                    with db(leaf / "catalog.db") as cat:
                        for (sid,) in cat.execute(
                            "SELECT source_id FROM sources WHERE enabled=1"
                        ):
                            sources[sid] = item["source"]
            if worker:
                response = worker.search(store, cmd[1], mode, limit, files, len(batch))
            else:
                response = store.execute(kb, snapshot, cmd, target, files, len(batch))
            opened += len(batch)
            originals += response["originals_read"]
            current = response["result"]
            if not search:
                if current["status"] == "missing":
                    continue
                if item["source"] and current.get("source"):
                    current["source"]["source_id"] = item["source"]
                result = current
                break
            if result is None:
                result = current.copy()
            else:
                require(
                    result["embedding_model"] == current["embedding_model"],
                    "different shard models",
                )
                for metric in ("lexical_candidates", "vector_candidates"):
                    result[metric] += current[metric]
                for field in ("stale_sources", "missing_objects"):
                    result[field].extend(current[field])
                result["evidence_truncated"] |= current["evidence_truncated"]
            for row in current["evidence"]:
                sid = row["source"]["source_id"]
                row["source"]["source_id"] = sources.get(sid, sid)
                rows.append(row)
            rows.sort(key=lambda r: (-r["score"], r["object_id"]))
            result["evidence_truncated"] |= len(rows) > limit
            del rows[limit:]
            if pending and start == first_pass:
                anchors = set(
                    re.findall(r"[a-zA-Z]+[_-][a-zA-Z0-9_]*\d+", cmd[1].lower())
                )
                snippets = " ".join(row["excerpt"].lower() for row in rows)
                if len(rows) < limit or any(term not in snippets for term in anchors):
                    selected.extend(pending)
                    approximate = False
    extra = 0
    if mode == "hybrid" and tiered and store.adaptive:
        # A strong semantic match can displace an explicitly requested reference.
        # Verify one lexical candidate per missing identifier, within a hard budget.
        names = list(
            dict.fromkeys(
                re.findall(
                    r"(?<![a-z0-9_])[a-z][a-z0-9]*[_-][a-z0-9_-]*\d[a-z0-9_]*(?![a-z0-9_])",
                    cmd[1].lower(),
                )
            )
        )[: min(limit, 6)]
        protected = {}
        for name in names:
            word = re.compile(
                r"(?<![a-z0-9_])" + re.escape(name) + r"(?![a-z0-9_])", re.I
            )
            exact = next((r for r in rows if word.search(r["excerpt"])), None)
            if not exact:
                literal = [
                    "search",
                    name,
                    "--retrieval-mode",
                    "lexical",
                    "--top-k",
                    "3",
                    "--limit",
                    "3",
                    "--hops",
                    "0",
                ]
                check = query(store, kb, snapshot, literal, folder, doc, worker=worker)
                originals += check["originals_read"]
                extra += check["shards_read"]
                exact = next(
                    (
                        r
                        for r in check["result"]["evidence"]
                        if word.search(r["excerpt"])
                    ),
                    None,
                )
            if exact:
                protected[exact["object_id"]] = exact
        if protected:
            rows = list(protected.values()) + [
                r for r in rows if r["object_id"] not in protected
            ]
            result["evidence_truncated"] |= len(rows) > limit
            del rows[limit:]
    if search:
        result = result or {"retrieval_mode": mode, "evidence_truncated": False}
        result["evidence"] = rows
        if tiered:
            result["approximate"] = approximate
            result["supplemental_shards"] = extra
            result["shards_read"] = opened
            result["shards_total"] = len(shards)
        if len(shards) > 1:
            result.pop("generation", None)
            result.pop("timings", None)
    else:
        result = result or {"status": "missing", "text": None}
    return dict(
        snapshot=snapshot,
        result=result,
        originals_read=originals,
        index_cache_hits=store.hits,
        shards_total=len(shards),
        shards_read=opened,
        components=groups,
    )
