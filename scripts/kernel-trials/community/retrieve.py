"""Query HKB with question text and PostgreSQL catalog names, never grading data."""
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
import time

from prepare import ARCHIVE, save

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evidence import Evidence


STOP = set("the has can for with from and are but not this into values where select create table "
           "set explain analyze postgresql query sql null when then end int integer text bigint "
           "numeric varchar date all from returning insert update delete drop true false using".split())
ALIASES = {
    "索引": "index", "唯一": "unique", "约束": "constraint", "分区": "partition",
    "主键": "primary key", "外键": "foreign key", "计划": "plan", "并行": "parallel",
    "统计": "statistics", "排序": "sort", "聚合": "aggregate", "类型": "type",
    "事务": "transaction", "时区": "timezone", "锁": "lock", "触发器": "trigger",
    "空值": "null", "缓存": "cache", "递归": "recursive", "视图": "view",
}


def queries(text, source):
    """Keep English diagnostics together; translate builtins via pg_proc."""
    options = []
    for phrase in re.findall(r"[A-Za-z][A-Za-z_0-9 -]{12,}", text):
        if len(re.findall(r"\b[a-z]{2,}\b", phrase, re.ASCII)) >= 3:
            options.append("log: " + phrase.strip())
    # Match plan labels to the actual executor modules in this version.
    normalized = re.sub(r"[^a-z]", "", text.lower())
    for path in sorted((source / "src/backend/executor").glob("node*.c")):
        node = path.stem[4:].lower()
        if len(node) >= 4 and node in normalized:
            options.append("exec" + node + " " + node.removesuffix("scan") + "next")
    codes = (source / "src/backend/utils/errcodes.txt").read_text("utf8")
    for code, label in re.findall(r"^(\w{5})\s+E\s+(ERRCODE_\w+)", codes, re.M):
        if code in text:
            options.append(label)
    catalog = (source / "src/include/catalog/pg_proc.dat").read_text("utf8")
    calls = {s.lower() for s in re.findall(r"([A-Za-z_]\w*)\s*\(", text, re.ASCII)}
    for name, symbol in re.findall(r"proname => '(\w+)'[^{}]+?prosrc => '(\w+)'", catalog):
        if name in calls and symbol != "aggregate_dummy" and len(symbol) > 3:
            options.append(symbol)
    words = list(dict.fromkeys(w.lower() for w in re.findall(r"[a-zA-Z][a-zA-Z0-9_]{2,}", text)
                              if w.lower() not in STOP))
    concepts = [w for han, w in ALIASES.items() if han in text]
    config = (source / "src/backend/utils/misc/guc_tables.c").read_text("utf8")
    identifiers = [w for w in words if "_" in w and f'"{w}"' in config]
    for w in identifiers:
        options.extend(re.findall(r'"(' + re.escape(w) + r'_\w+)"', config))
    summary = " ".join(dict.fromkeys(concepts + words[:18]))
    priority = [summary] if summary else []
    if len(concepts) >= 2:
        priority.append("log: " + " ".join(concepts))
    syntax = [w for w in re.findall(r"\b[A-Z]+\b", text, re.ASCII) if w in {
        "ORDER", "BY", "DISTINCT", "GROUP", "WINDOW", "HAVING", "CONFLICT", "LIMIT",
        "UNION", "PARTITION", "PRIMARY", "KEY", "UNIQUE", "FOREIGN", "REFERENCES",
        "GENERATED", "IDENTITY", "ALWAYS", "STORED", "EXCLUDE", "CONSTRAINT",
        "CASCADE", "DEFAULT", "AGGREGATE", "WITH", "RECURSIVE", "JOIN", "CHECK"}]
    if len(syntax) >= 2:
        priority.append("log: " + " ".join(syntax).lower())
    return list(dict.fromkeys(priority + options[:4] + identifiers[:2]))[:6]


@lru_cache(maxsize=512)
def functions(body):
    # PG's C style has the function name and opening brace at column zero.
    lines = body.split("\n")
    found = []
    for i, line in enumerate(lines):
        if m := re.match(r"^([A-Za-z_]\w*)\(", line):
            for j in range(i+1, min(i+32, len(lines))):
                if lines[j].startswith("{"):
                    found.append((i, m[1]))
                    break
                if lines[j].startswith("}") or lines[j-1].endswith(";"):
                    break
    return found


def owner(definitions, i):
    return next((s for n, s in reversed(definitions) if n <= i), "")


def tokens(line):
    return re.findall(r"[a-z][a-z_0-9]{2,}", line.lower())


class Lookup(Evidence):
    def packet(self, text, source, pool):
        parts = sorted({p for k, (p, _) in self.index["files"].items() if k.startswith("src/backend/")})
        terms = queries(text, source)
        jobs = [(p, t) for t in terms for p in parts]
        words = set(tokens(" ".join(terms))) - STOP
        pairs = set(zip(tokens(text), tokens(text)[1:]))
        best = {}
        for (p, term), hits in zip(jobs, pool.map(lambda args: self.search(*args), jobs)):
            for rank, hit in enumerate(hits):
                name = hit["relative"]
                if not (name.startswith("src/backend/") and name.endswith(".c")):
                    continue
                lines = self.original(p, name)
                definitions = functions("\n".join(lines))
                src = hit["source"]
                match = set(tokens(term)) - {"log"}
                block = set(tokens(" ".join(lines[src["start_line"]-1:src["end_line"]])))
                coverage = len(match & block) / max(len(match), 1)
                for i in range(src["start_line"]-1, min(src["end_line"], len(lines))):
                    line = lines[i].strip()
                    overlap = set(tokens(line)) & words
                    if not overlap:
                        continue
                    symbol = owner(definitions, i)
                    if not symbol:
                        continue
                    local = tokens(" ".join(lines[max(i-2, 0):i+3]))
                    proximity = len(pairs.intersection(zip(local, local[1:])))
                    exact = term.lower() in line.lower()
                    config = any(w.startswith("errcode_") or "_" in w for w in overlap)
                    weight = (2 * len(overlap) + 2 * len(words.intersection(local)) + 2 * proximity
                              + 3 * exact + 13 * (symbol.lower() in words) + 3 * config
                              + 3 * ('errmsg(' in line) + 6 * coverage + 6 / (rank + 1))
                    key = name, symbol
                    if key not in best or weight > best[key][0]:
                        best[key] = weight, i, p, hit
        rows = []
        for (name, symbol), (_, i, p, hit) in sorted(best.items(), key=lambda item: -item[1][0])[:5]:
            lines = self.original(p, name)
            context = " ".join(s.strip() for s in lines[max(0, i-1):i+4])
            rows.append(dict(site=f"{name}:{symbol}:{i+1}", excerpt=context[:250],
                             object_id=hit["object_id"], version=hit["source"]["version"]))
        return dict(queries=terms, rows=rows)


def prepare(kb, index, batch):
    lookup = Lookup(kb.resolve(), index)
    if lookup.index["archive"] != ARCHIVE:
        raise ValueError("wrong PG archive")
    questions = json.loads((batch / "questions.json").read_bytes())
    root = (batch.parent / "source").resolve()
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = {k: lookup.packet(v, root, pool) for k, v in questions.items()}
    elapsed = round(time.monotonic() - started, 3)
    save(batch / "retrieved.json", dict(seconds=elapsed, results=results))
    hints = {k: "\n".join(f"{r['site']} | {r['excerpt']}" for r in v["rows"]) for k, v in results.items()}
    for arm in ("direct", "kb"):
        sub = batch / arm
        sub.mkdir()
        save(sub / "session.json", dict(questions=questions, root=str(root), hints=hints if arm == "kb" else {}))
    print(batch.name, elapsed, "seconds", flush=True)


if __name__ == "__main__":
    prepare(*map(Path, sys.argv[1:]))
