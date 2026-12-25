"""Exercise real Lance partition reuse with deterministic synthetic float32 input."""

import base64
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

import lance
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integrations/link"))
from federated_index import Index, db, add, digest  # noqa: E402
from hub import encode  # noqa: E402
from replica_features import E5  # noqa: E402
from replica_graph import traverse  # noqa: E402


def load(root):
    source = Index(root / "vectors.sqlite")
    rng = np.random.default_rng(144)
    with db(source.path) as c:
        for i in range(12000):
            oid = f"chunk-{i}"
            vec = rng.normal(size=384).astype("float32")
            vec /= np.linalg.norm(vec)
            value = dict(
                object_id=oid,
                file_name=f"{i}.md",
                kind="chunk",
                file_version=1,
                excerpt=f"item number {i}",
                model=E5,
                e5=base64.b64encode(vec.tobytes()).decode(),
            )
            if i:
                value["links"] = [[f"chunk-{i - 1}", "NEXT", oid, "fixture", 1.0]]
            payload = encode([value])
            sha = sha256(str(i).encode()).hexdigest()
            # Concentrate a subset in one partition to exercise ANN and exact in one query.
            key = digest(payload)
            if i < 2400:
                key = "a" + key[1:]
            add(c, key, payload)
            c.execute(
                "INSERT INTO files VALUES(?,?,?,?,?)",
                (str(i), key, None, sha, len(payload)),
            )
        c.execute("INSERT INTO state VALUES('g1',1)")
    return source


def legacy(root):
    """An earlier Python center populated exactly these two key columns."""
    import native
    import pyarrow as pa

    for dim in (384, 768):
        for n in (128, 2100):
            path = root / f"old-{dim}-{n}.lance"
            values = np.random.default_rng(343).normal(size=(n, dim)).astype("float32")
            values /= np.linalg.norm(values, axis=1, keepdims=True)
            table = pa.table(
                dict(
                    oid=[f"chunk-{i}" for i in range(n)],
                    key=[str(i) for i in range(n)],
                    vector=pa.FixedSizeListArray.from_arrays(values.ravel(), dim),
                )
            )
            old = lance.write_dataset(table, str(path))
            if n >= 2048:
                old.create_index(
                    "vector", "IVF_FLAT", metric="cosine", num_partitions=45
                )
            q = values[73]
            count, result = native.call(
                "nearest",
                path=str(path.resolve()),
                vector=q.tolist(),
                take=5,
                exact=False,
            )
            assert count == n and result[0][1:] == ["chunk-73", "73"]
            _, result = native.call(
                "nearest",
                path=str(path.resolve()),
                vector=q.tolist(),
                take=5,
                exact=True,
            )
            assert [int(row[2]) for row in result] == np.argsort(-(values @ q))[
                :5
            ].tolist()
    print("PASS existing Python 384/768-dim exact and IVF_FLAT datasets")


def test(root):
    index = load(root)
    folder = index.path.with_suffix(".engines") / "e5"

    def snapshot():
        return {p.stem: p.stat().st_mtime_ns for p in folder.glob("*.lance")}

    def run(i):
        with db(index.path, True) as c:
            row = c.execute(
                "SELECT value FROM refs JOIN files USING(key) WHERE fid=?", (str(i),)
            ).fetchone()
        q = np.frombuffer(base64.b64decode(json.loads(row[0])["e5"]), dtype="float32")
        with patch("replica_engines.embed", return_value=q.tolist()):
            return index.query(dict(query="nearest", retrieval_mode="vector", limit=5))

    key = "chunk-2333"
    assert run(2333)[0]["object_id"] == key
    initial = snapshot()
    assert len(initial) == 16
    assert any(
        idx["type"] == "IVF_FLAT"
        for path in folder.glob("*.lance")
        for idx in lance.dataset(str(path)).list_indices()
    )
    assert run(10000)[0]["object_id"] == "chunk-10000" and snapshot() == initial
    graph = traverse({"library": index.path}, [["library", key, 1]])
    assert any(h["retrieval"]["depth"] == 3 for h in graph)
    with db(index.path) as c:
        c.execute("DELETE FROM files WHERE fid='2333'")
        index.finish(c, "g2")
    assert run(10000)[0]["object_id"] == "chunk-10000"
    saved = snapshot()
    assert len(saved) == 16 and len(set(initial.items()) & set(saved.items())) == 15
    assert not index.query(dict(object_id=key, file_version=1))
    print(
        "PASS 12000 vectors, IVF_FLAT + exact, 15/16 partitions reused, 11999 graph edges, three hops"
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        legacy(Path(tmp))
        test(Path(tmp))
