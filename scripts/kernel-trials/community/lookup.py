"""Retrieve version-checked source leads for a new PG 17.2 question, outside the exam."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
from time import monotonic

from focus import WorkerLookup
from prepare import ARCHIVE


def operator_symbol(signature, source):
    """Resolve a typed binary operator against the local source catalogs, without running SQL."""
    left, op, right = signature.split()
    catalog = source / "src/include/catalog"
    def rows(name):
        text = (catalog / name).read_text("utf8")
        for entry in re.split(r"(?m)^\{\s*oid\s*=>", text)[1:]:
            yield dict(re.findall(r"(\w+)\s*=>\s*'([^']*)'", entry))
    codes = {r["oprcode"] for r in rows("pg_operator.dat")
             if (r.get("oprleft"), r.get("oprname"), r.get("oprright")) == (left, op, right)}
    symbols = {r["prosrc"] for r in rows("pg_proc.dat")
               if r.get("proname") in codes and r.get("proargtypes") == f"{left} {right}"}
    if len(symbols) != 1 or not re.fullmatch(r"\w+", next(iter(symbols))):
        raise ValueError("no unique implementation for " + signature)
    return symbols.pop()


def verify(index, source, row):
    name, _, number = row["site"].rsplit(":", 2)
    if not name.startswith("src/backend/") or ".." in Path(name).parts or not name.endswith(".c"):
        raise ValueError("unexpected source")
    _, digest = index["files"][name]
    data = (source / name).read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError("source differs from indexed version: " + name)
    lines = data.decode("utf8", errors="replace").split("\n")
    if not 1 <= int(number) <= len(lines):
        raise ValueError("invalid source line")
    return dict(row, file_sha256=digest, line=lines[int(number)-1].strip())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("kb", "index", "source"):
        parser.add_argument(key, type=Path)
    parser.add_argument("question", nargs="*", help="One or more questions without confidential data.")
    parser.add_argument("--operator", action="append", default=[], help="Typed signature, e.g. 'jsonb ->> int4'")
    args = parser.parse_args()
    if not args.question and not args.operator:
        parser.error("supply a question or --operator")
    started = monotonic()
    engine = WorkerLookup(args.kb.resolve(), args.index)
    if engine.index["archive"] != ARCHIVE:
        parser.error("requires the PostgreSQL 17.2 corpus")
    results = []
    operators = {op: operator_symbol(op, args.source) for op in args.operator}
    with engine.pool() as pool:
        for question in [*args.question, *operators.values()]:
            packet = engine.focused(question, args.source, pool)
            results.append([verify(engine.index, args.source, row) for row in packet["rows"]])
    print(json.dumps(dict(archive=ARCHIVE, operators=operators, candidates=results,
                          seconds=round(monotonic()-started, 3)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
