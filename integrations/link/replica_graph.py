"""LadybugDB graphs per published replica. Bridge exact identifiers only inside the selected center."""

from collections import deque
from contextlib import ExitStack
from hashlib import sha256
import itertools
import json
import re
import native

from federated_index import db
from hub import Problem, require
from replica_engines import public
from replica_locks import locked

ANCHOR = re.compile(
    r"\b(?:[A-Z]{2,9}-[1-9][0-9]{1,7}|[a-zA-Z][a-zA-Z0-9]{2,30}(?:_[a-zA-Z0-9]{2,30}){1,4})\b"
)


def batches(rows):
    it = iter(rows)
    while batch := list(itertools.islice(it, 4096)):
        yield batch
    yield None


def build(sql):
    sql.execute(
        "CREATE TEMP TABLE mentions(oid TEXT,code TEXT,PRIMARY KEY(code,oid)) WITHOUT ROWID"
    )

    def nodes():
        for oid, raw in sql.execute("SELECT oid,value FROM refs JOIN files USING(key)"):
            item = json.loads(raw)
            if item["kind"] not in ("file", "document"):
                codes = itertools.islice(
                    ANCHOR.findall(item.get("symbol", "") + " " + item["excerpt"]), 16
                )
                sql.executemany(
                    "INSERT OR IGNORE INTO mentions VALUES(?,?)",
                    ((oid, m) for m in codes),
                )
            yield [oid]

    def edges():
        for oid, raw in sql.execute(
            "SELECT oid,value FROM refs JOIN files USING(key) WHERE json_type(value,'$.links')='array'"
        ):
            for dst, rel, evidence, method, conf in json.loads(raw)["links"]:
                if all(lookup(sql, o) for o in (dst, evidence)):
                    yield [oid, dst, json.dumps([rel, evidence, method, conf])]

    yield from batches(nodes())
    yield from batches(sql.execute("SELECT DISTINCT code FROM mentions"))
    yield from batches(sql.execute("SELECT oid,code FROM mentions"))
    yield from batches(edges())


def lookup(sql, oid):
    row = sql.execute(
        "SELECT value FROM refs JOIN files USING(key) WHERE oid=?", (oid,)
    ).fetchone()
    if row:
        return public(json.loads(row[0]))


def graph_name(stamp):
    # Derived caches from the old Python binding use a different storage version.
    return "native-" + sha256(stamp.encode()).hexdigest() + ".lbug"


def graph(path, sql):
    stamp = sql.execute("SELECT stamp FROM state").fetchone()[0]
    root = path.with_suffix(".engines")
    root.mkdir(mode=0o700, exist_ok=True)
    dest = root / graph_name(stamp)
    if not dest.exists():
        tmp = root / "build.lbug.tmp"
        for old in root.glob("build.lbug.tmp*"):
            old.unlink()
        native.call("build_graph", path=str(tmp.resolve()), frames=build(sql))
        tmp.replace(dest)
    for old in root.glob("*.lbug"):
        if old != dest:
            old.unlink()
    return str(dest.resolve())


def adjacent(graphs, key, oid):
    for i, *row in native.call("adjacent", source=graphs.index(key), oid=oid):
        yield graphs[i], *row


def traverse(paths, seeds):
    require(0 < len(paths) <= 16 and 0 < len(seeds) <= 8)
    try:
        with locked(*paths.values()), native.foreground(), ExitStack() as stack:
            sql = {k: stack.enter_context(db(p, True)) for k, p in paths.items()}
            graphs = list(paths)
            native.call("open_graphs", paths=[graph(paths[k], sql[k]) for k in graphs])
            stack.callback(native.call, "close_graphs")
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
                for target, dst, relation, evidence, method, confidence in adjacent(
                    graphs, key, oid
                ):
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
