"""LadybugDB graphs per published replica. Bridge exact identifiers only inside the selected center."""

from collections import deque
from contextlib import ExitStack
from hashlib import sha256
import itertools
import json
import re
import tempfile
from pathlib import Path

from federated_index import db
from hub import Problem, require
from replica_engines import LOCK, public

ANCHOR = re.compile(
    r"\b(?:[A-Z]{2,9}-[1-9][0-9]{1,7}|[a-zA-Z][a-zA-Z0-9]{2,30}(?:_[a-zA-Z0-9]{2,30}){1,4})\b"
)


def copy(conn, table, rows):
    # Avoid native binding issues with nested parameter lists. Only use an
    # application-generated local filename and fixed schema names in COPY.
    import pyarrow as pa
    import pyarrow.parquet as pq

    with tempfile.TemporaryDirectory() as tmp:
        file = Path(tmp) / "input.parquet"
        require("'" not in file.as_posix())
        it = iter(rows)
        with ExitStack() as stack:
            writer = None
            while batch := list(itertools.islice(it, 4096)):
                data = pa.Table.from_pylist(batch)
                if writer is None:
                    writer = stack.enter_context(pq.ParquetWriter(file, data.schema))
                writer.write_table(data)
        if writer:
            conn.execute(f"COPY {table} FROM '{file.as_posix()}'")


def build(sql, conn):
    conn.execute("CREATE NODE TABLE Item(oid STRING,PRIMARY KEY(oid))")
    conn.execute("CREATE REL TABLE Link(FROM Item TO Item,rel STRING)")
    conn.execute("CREATE NODE TABLE Anchor(code STRING,PRIMARY KEY(code))")
    conn.execute("CREATE REL TABLE Mention(FROM Item TO Anchor)")
    sql.execute("CREATE TEMP TABLE mentions(oid TEXT,code TEXT,PRIMARY KEY(code,oid)) WITHOUT ROWID")

    def nodes():
        for oid, raw in sql.execute("SELECT oid,value FROM refs JOIN files USING(key)"):
            item = json.loads(raw)
            if item["kind"] not in ("file", "document"):
                codes = itertools.islice(
                    ANCHOR.findall(item.get("symbol", "") + " " + item["excerpt"]), 16
                )
                sql.executemany("INSERT OR IGNORE INTO mentions VALUES(?,?)", ((oid, m) for m in codes))
            yield dict(oid=oid)

    def edges():
        for oid, raw in sql.execute(
            "SELECT oid,value FROM refs JOIN files USING(key) WHERE json_type(value,'$.links')='array'"
        ):
            for dst, rel, evidence, method, conf in json.loads(raw)["links"]:
                if all(lookup(sql, o) for o in (dst, evidence)):
                    yield dict(src=oid, dst=dst, rel=json.dumps([rel, evidence, method, conf]))

    copy(conn, "Item", nodes())
    copy(
        conn, "Anchor", (dict(code=code) for (code,) in sql.execute("SELECT DISTINCT code FROM mentions"))
    )
    copy(
        conn,
        "Mention",
        (dict(src=oid, code=code) for oid, code in sql.execute("SELECT oid,code FROM mentions")),
    )
    copy(conn, "Link", edges())


def lookup(sql, oid):
    row = sql.execute("SELECT value FROM refs JOIN files USING(key) WHERE oid=?", (oid,)).fetchone()
    if row:
        return public(json.loads(row[0]))


def graph(stack, path, sql):
    import real_ladybug as lb

    stamp = sql.execute("SELECT stamp FROM state").fetchone()[0]
    root = path.with_suffix(".engines")
    root.mkdir(mode=0o700, exist_ok=True)
    dest = root / (sha256(stamp.encode()).hexdigest() + ".lbug")

    def connect(scope, file):
        database = lb.Database(str(file), buffer_pool_size=64 << 20, max_num_threads=1)
        scope.callback(database.close)
        conn = lb.Connection(database)
        scope.callback(conn.close)
        return conn

    if not dest.exists():
        tmp = root / "build.lbug.tmp"
        for old in root.glob("build.lbug.tmp*"):
            old.unlink()
        with ExitStack() as worker:
            build(sql, connect(worker, tmp))
        tmp.replace(dest)
    for old in root.glob("*.lbug"):
        if old != dest:
            old.unlink()
    return connect(stack, dest)


def adjacent(graphs, key, oid):
    conn = graphs[key]
    codes = conn.execute(
        "MATCH (a:Item)-[:Mention]->(b:Anchor) WHERE a.oid=$oid RETURN b.code LIMIT 16", {"oid": oid}
    ).get_all()
    if codes:
        for other, target in graphs.items():
            if other == key:
                continue
            for dst, code in target.execute(
                "MATCH (a:Item)-[:Mention]->(b:Anchor) WHERE b.code IN $codes RETURN a.oid,b.code LIMIT 8",
                {"codes": [c[0] for c in codes]},
            ).get_all():
                yield other, dst, "SHARED_IDENTIFIER", dst, code, 0.5
    for dst, rel in conn.execute(
        "MATCH (a:Item)-[r:Link]-(b:Item) WHERE a.oid=$oid RETURN b.oid,r.rel LIMIT 16", {"oid": oid}
    ).get_all():
        yield key, dst, *json.loads(rel)


def traverse(paths, seeds):
    require(0 < len(paths) <= 16 and 0 < len(seeds) <= 8)
    try:
        with LOCK, ExitStack() as stack:
            sql = {k: stack.enter_context(db(p, True)) for k, p in paths.items()}
            graphs = {k: graph(stack, p, sql[k]) for k, p in paths.items()}
            queue = deque()
            visited = set()
            for key, oid, version in seeds:
                item = lookup(sql[key], oid)
                require(item and item["file_version"] == version)
                queue.append((key, oid, version, []))
                visited.add((key, oid))
            hits = []
            while queue:
                key, oid, ver, path = queue.popleft()
                for target, dst, relation, evidence, method, confidence in adjacent(graphs, key, oid):
                    if (target, dst) in visited:
                        continue
                    item = lookup(sql[target], dst)
                    proof = lookup(sql[target], evidence)
                    if not item or not proof:
                        continue
                    visited.add((target, dst))
                    rev = item["file_version"]
                    step = dict(
                        from_library=key,
                        from_id=oid,
                        from_version=ver,
                        to_library=target,
                        to_id=dst,
                        to_version=rev,
                        relation=relation,
                        evidence_library=target,
                        evidence_id=evidence,
                        evidence_version=proof["file_version"],
                        method=method,
                        confidence=confidence,
                    )
                    chain = path + [step]
                    if len(chain) < 3 and len(visited) < 64:
                        queue.append((target, dst, rev, chain))
                    if item["kind"] in ("file", "document"):
                        continue
                    item.update(
                        library=target,
                        via=method,
                        retrieval=dict(
                            relation=relation,
                            depth=len(chain),
                            path=chain,
                            root_library=chain[0]["from_library"],
                            root_object_id=chain[0]["from_id"],
                            root_file_version=chain[0]["from_version"],
                            relation_evidence_id=evidence,
                            relation_evidence_version=proof["file_version"],
                        ),
                    )
                    hits.append(item)
                    if len(hits) >= 24:
                        return hits
            return hits
    except Exception as e:
        raise Problem("图谱不可用或引用已过期") from e
