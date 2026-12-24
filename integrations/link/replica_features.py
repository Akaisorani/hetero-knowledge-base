"""Copy only version-bound engine data. No remote SQL, file paths or model files."""

import base64
import importlib.util
import json
import math
import re
import struct

from hub import require

E5 = "multilingual-e5-small@614241f6-fp32-mean-l2-window480-v1"
VISUAL = {"fixed": "siglip2-vision-v1.sqlite3", "naflex": "siglip2-naflex-int8-p576.sqlite3"}
OID = re.compile(r"[\w-]{1,160}")


def dependencies():
    return all(
        importlib.util.find_spec(m) for m in ("lance", "onnxruntime", "tokenizers", "numpy", "pyarrow")
    )


def extra_state(path):
    parts = [dependencies()]
    for name in VISUAL.values():
        for suffix in ("", "-wal"):
            loc = path.parent / (name + suffix)
            try:
                stat = loc.stat()
                if stat.st_size:
                    parts.append((loc.name, stat.st_size, stat.st_mtime_ns))
            except FileNotFoundError:
                pass
    return parts


def as_text(raw):
    return base64.b64encode(raw).decode("ascii")


def vector(raw, dim):
    data = base64.b64decode(raw, validate=True)
    require(len(data) == dim * 4)
    norm = math.fsum(x * x for x in struct.unpack(f"<{dim}f", data))
    require(0.95 < norm < 1.05, "无效的索引向量")
    return data


def valid_links(value):
    require(isinstance(value, list))
    for edge in value:
        dst, relation, evidence, method, confidence = edge
        require(OID.fullmatch(dst) and OID.fullmatch(evidence))
        require(
            isinstance(relation, str)
            and 0 < len(relation) <= 128
            and isinstance(method, str)
            and len(method) <= 160
        )
        require(0 <= confidence <= 1)
    return value


def validate(item):
    extra = {}
    if "e5" in item:
        require(item["model"] == E5)
        vector(item["e5"], 384)
        extra.update(model=E5, e5=item["e5"])
    if "links" in item:
        extra["links"] = valid_links(item["links"])
    if "symbol" in item:
        require(isinstance(item["symbol"], str) and len(item["symbol"]) <= 1024)
        extra["symbol"] = item["symbol"]
    if item.get("visual"):
        visual = item["visual"]
        require(
            visual["type"]
            in ("image", "video_frame", "video_subtitle", "external_subtitle", "transcript")
        )
        require(len(json.dumps(visual)) <= 4096)
        if visual["type"] in ("image", "video_frame"):
            require(all(type(visual.get(k)) is int and visual[k] > 0 for k in ("width", "height")))
            if visual["type"] == "video_frame":
                require(type(visual.get("timestamp_ms")) is int and visual["timestamp_ms"] >= 0)
        else:
            require(all(type(visual.get(k)) is int for k in ("start_ms", "end_ms")))
            require(0 <= visual["start_ms"] <= visual["end_ms"])
            require(not any(profile in item for profile in VISUAL))
        extra["visual"] = visual
        for profile in VISUAL:
            if profile in item:
                vector(item[profile], 768)
                extra[profile] = item[profile]
    return extra


class Features:
    def __init__(self, c, gen, path, stack, db):
        self.images = {}
        self.c = c
        # Keep only a batch of vectors in Python. TEMP tables can spill to
        # disk and disappear when this catalog snapshot closes.
        c.execute("CREATE TEMP TABLE exported_vectors(oid TEXT PRIMARY KEY,vec BLOB)")
        c.execute("CREATE TEMP TABLE exported_edges(oid TEXT,edge TEXT)")
        if not gen:
            return
        model = c.execute(
            """SELECT json_extract(snapshot,'$.model') FROM knowledge_generations
                      WHERE generation=? AND state='ready'""",
            (gen,),
        ).fetchone()[0]
        c.execute(
            """INSERT INTO exported_edges SELECT json_extract(e.value,'$.from'),e.value
            FROM knowledge_generations g,json_each(g.snapshot,'$.edges') e
            WHERE g.generation=? AND g.state='ready'""",
            (gen,),
        )
        c.execute("CREATE INDEX edge_sources ON exported_edges(oid)")
        for profile, name in VISUAL.items():
            loc = path.parent / name
            if loc.is_file() and not loc.is_symlink():
                self.images[profile] = stack.enter_context(db(loc, True))
        table = path.parent / "generations" / f"g{gen}" / "vectors/chunks.lance"
        if model == E5 and table.is_dir() and dependencies():
            import lance

            dataset = lance.dataset(str(table))
            for batch in dataset.to_batches(
                columns=["object_id", "embedding_model", "vector"], batch_size=1024
            ):
                ids = batch.column(0).to_pylist()
                models = batch.column(1).to_pylist()
                values = batch.column(2).flatten().to_numpy().reshape(len(ids), 384)
                c.executemany(
                    "INSERT INTO exported_vectors VALUES(?,?)",
                    (
                        (oid, vec.astype("<f4", copy=False).tobytes())
                        for oid, mid, vec in zip(ids, models, values)
                        if mid == E5
                    ),
                )

    def item(self, obj):
        oid = obj["id"]
        src = obj["source"]
        attrs = {}
        text = self.c.execute("SELECT vec FROM exported_vectors WHERE oid=?", (oid,)).fetchone()
        if text:
            attrs.update(model=E5, e5=as_text(text[0]))
        edges = []
        for (raw,) in self.c.execute(
            "SELECT edge FROM exported_edges WHERE oid=? ORDER BY rowid", (oid,)
        ):
            e = json.loads(raw)
            edges.append([e["to"], e["relation"], e["evidence"], e["method"], e["confidence"]])
        if edges:
            attrs["links"] = edges
        if obj.get("symbol"):
            attrs["symbol"] = obj["symbol"][:1024]
        if src.get("visual"):
            attrs["visual"] = src["visual"]
            for profile, conn in self.images.items():
                row = conn.execute(
                    "SELECT vec FROM vectors WHERE id=? AND source=? AND version=? AND digest=?",
                    (oid, src["source_id"], src["version"], src["file_hash"]),
                ).fetchone()
                if row:
                    attrs[profile] = as_text(row[0])
        return attrs
