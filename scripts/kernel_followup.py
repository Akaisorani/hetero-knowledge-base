"""Local, bounded technical search feedback. Only kb search can return evidence.

Usage: python scripts/kernel_followup.py --kb target/release/kb.exe --data-dir DB "问题"
For repeatable evaluation pass --benchmark MANIFEST --data-dir ROOT, where each
case names one relative index under ROOT and a file/line oracle. Results go to
stdout. No user source files are opened, no network or model API is required.
"""
import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import time

# Concepts are generic engineering vocabulary, not product-specific API names.
# A concept contributes once even when an identifier repeats an alias.
VOCABULARY = """
执行 execute execution executor run
进程 process worker
线程 thread worker
并发|竞争 concurrent concurrency race lock
锁定|加锁|解锁 lock unlock
检查点 checkpoint ckpt checkpointer
同步|落盘 sync fsync persist flush
刷脏|刷页|刷新 flush dirty write
存储 storage store
文件 file
数据页|页号|页面 page block
记录 record entry
批次|批量 batch
写入|写出|写操作 write writer
读取|读入|读操作 read reader
开始|起点|起始 start begin offset
结束|终点 end finish
最小|最早 min minimum earliest
最大|最晚 max maximum latest
位置|区间|进度 position range offset index idx
删除|清理|移除 delete remove clear cleanup
释放 release free
分配 allocate alloc
内存 memory mem
缓存|缓冲 buffer cache buf
回滚|撤销 rollback undo abort
恢复|重放 restore recover recovery replay
提交 commit
事务 transaction txn xact
日志 log wal
连接 connect connection session
认证 authenticate auth
权限 permission privilege access
配置|设置 config configuration setting option
开启|启用 enable enabled
禁用|关闭 disable disabled
兼容 compatibility compatible compat
特殊 special
输入 input parse
输出|显示 output format print out
转换 convert conversion cast
文本|字符串 string text str
解析|语法 parse syntax
异常|错误 error invalid exception
溢出 overflow
双精度 double float8 float64 f64
单精度 float4 float32 f32
整数 int integer
数值 numeric number value
数目|数量|行数 count number num
百分比|比例 percent percentage fraction ratio
偏移 offset
限制|上限 limit bound bounded
排序 sort order
查询 query statement
计划 plan
索引 index idx
分区 partition
超时 timeout
等待 wait
取消 cancel
重试 retry
网络 network socket
队列 queue
版本 version revision
压缩 compress compression
校验 check verify checksum
""".strip().splitlines()

CODE = {".c", ".cpp", ".cc", ".h", ".hpp", ".rs", ".py", ".java", ".go", ".js", ".ts", ".sql"}
WORD = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]{1,96}")
ID = re.compile(r"[a-zA-Z0-9_-]{1,96}")
FIELD = re.compile(r"(?:->|\.)\s*([A-Za-z_]\w*)")
MUTATE = re.compile(r"(?:->|\.)\s*([A-Za-z_]\w*)\s*(?:[-+*/|&]?=(?!=)|\+\+|--)")
CONDITIONAL = re.compile(r"\b(?:if|switch|while)\s*\([^\n]*")
PROSE = re.compile(r'/\*.*?(?:\*/|$)|//[^\n]*|"(?:\\.|[^"\\])*"', re.S)
STOP = set("return else while if for void class this and not null true false unsigned public private "
           "long inline static const bool default break continue case with from into are that where "
           "then there when before after have using only would should does cannot could which must".split())


def parts(word):
    expanded = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", word)
    expanded = re.sub(r"([A-Z])([A-Z][a-z])", r"\1 \2", expanded)
    return {word.lower(), *re.split(r"[_ ]+", expanded.lower())} - {""}


def concepts(query):
    literals = {m.lower() for m in WORD.findall(query) if len(m) > 2 and m.lower() not in STOP}
    groups = []
    for line in VOCABULARY:
        chinese, *english = line.split()
        if literals.intersection(english) or any(s in query for s in chinese.split("|")):
            groups.append(set(english))
    covered = set().union(*groups)
    groups.extend({word} for word in sorted(literals - covered))
    return groups[:32]


def code_keys(hits, source_id):
    """Limit expansion to verified, current files from the initial result."""
    seen = []
    for hit in hits:
        ref = hit["source"]
        if hit["kind"] != "chunk" or Path(ref["path"]).suffix.lower() not in CODE:
            continue
        if source_id and ref["source_id"] != source_id:
            continue
        key = ref["source_id"], ref["file_id"]
        if all(ID.fullmatch(item) for item in key) and key not in seen:
            seen.append(key)
    return seen[:4]


def catalog_query(keys):
    if not keys or not all(ID.fullmatch(value) for key in keys for value in key):
        raise ValueError("invalid scope")
    scope = " OR ".join(f"(source_id='{src}' AND file_id='{file}')" for src, file in keys)
    # Fairly sample multiple files even if a large first file fills the budget.
    return ("SELECT object_id,source_id,file_id,file_version,start_line,end_line,excerpt FROM "
            "(SELECT object_id,source_id,file_id,file_version,start_line,end_line,excerpt,"
            "row_number() OVER (PARTITION BY source_id,file_id ORDER BY start_line,object_id) AS seq "
            f"FROM knowledge.current_objects WHERE kind='chunk' AND ({scope})) s "
            "ORDER BY seq,file_id LIMIT 768")


def plan(query, rows):
    """Rank excerpts by concept coverage and mine sparse field and function names."""
    groups = concepts(query)
    if len(groups) < 2:
        return {}, {}
    # The question clause after a symptom description often identifies the
    # desired operation. Prefer assignments for update questions.
    focus = concepts(re.split(r"[。.，,;；]", query.strip("。.?？ \r\n"))[-1])
    update = re.search(r"更新|设置|重置|修改|重写|递增|递减|\b(update|set|reset|modify)\b", query, re.I)
    tf = {}
    df = Counter()
    matched = {}
    frequencies = Counter()
    for row in rows:
        key = row["object_id"]
        words = Counter(WORD.findall(row["excerpt"][:1000]))
        tf[key] = words
        df.update(words.keys())
        tokens = set().union(*(parts(word) for word in words))
        active = {i for i, group in enumerate(groups) if not group.isdisjoint(tokens)}
        matched[key] = active
        frequencies.update(active)
    weights = {i: min(3.0, 1 + math.log((1 + len(rows)) / (1 + n)) / 2)
               for i, n in frequencies.items()}
    score, candidates = {}, defaultdict(dict)
    for row in rows:
        key = row["object_id"]
        active = matched[key]
        if len(active) < 2:
            continue
        text = row["excerpt"]
        code = PROSE.sub(" ", text)
        fields = set(FIELD.findall(code))
        # Mutations and guarded reads indicate behavior. Comments, log strings
        # and type declarations often describe a whole subsystem instead.
        writes = set(MUTATE.findall(code))
        state = set(writes)
        for condition in CONDITIONAL.findall(code):
            state.update(FIELD.findall(condition))
        boosts = {i: 0.35 for i in active}
        matches = {}
        for word in set(WORD.findall(code)):
            bits = parts(word)
            overlap = {i for i in active if not groups[i].isdisjoint(bits)}
            if not overlap:
                continue
            matches[word] = len(overlap)
            priority = 2.5 if word in state else 1.3 if word in fields else 1.0
            if update and word in writes:
                priority *= 2
            for i in overlap:
                boosts[i] = max(boosts[i], priority)
        coverage = sum(weights[i] * boosts[i] * (2 if groups[i] in focus else 1) for i in active)
        is_code = any(mark in code for mark in ("=", "->", "{", "return ", "++", "--"))
        score[key] = coverage if is_code else 0.45 * coverage
        for word, count in tf[key].items():
            if not 4 <= len(word) <= 72 or word.lower() in STOP:
                continue
            overlap = matches.get(word, 0)
            specific = word in fields or len(parts(word)) > 1 or re.search(r"\b" + word + r"\s*\(", code)
            if not specific or not overlap:
                continue
            priority = score[key] * (1 + 0.5 * overlap) * (1 + 0.1 * min(3, count))
            if word in state:
                priority *= 2
            priority /= 1 + math.log1p(df[word]) / 3
            table = candidates[row["source_id"]]
            table[word] = max(table.get(word, 0), priority)
    queries = {src: " ".join(sorted(names, key=lambda name: (-names[name], name))[:7])
               for src, names in candidates.items()}
    return queries, score


def run(kb, data_dir, *args):
    completed = subprocess.run([str(kb), *args, "--data-dir", str(data_dir)],
                               capture_output=True, timeout=120)
    if completed.returncode:
        raise RuntimeError(completed.stderr.decode("utf8", "replace")[-400:])
    return json.loads(completed.stdout)


def search(kb, data_dir, query, mode, count, source_id=None):
    scope = ["--source-id", source_id] if source_id else []
    return run(kb, data_dir, "search", query, "--retrieval-mode", mode, "--hops", "0",
               "--top-k", str(count), "--limit", str(count), *scope)


def combine(initial, extra, score, limit=5):
    """Keep the first hit and reserve space for original implementation chunks."""
    if not initial or limit <= 0:
        return []
    hits = {}
    rank = {}
    for weight, items in [(1, initial), (0.75, extra)]:
        for n, item in enumerate(items, 1):
            key = item["object_id"]
            hits.setdefault(key, item)
            rank[key] = rank.get(key, 0) + weight / n
    ranked = sorted(hits, key=lambda key: -(rank[key] + score.get(key, 0) / 4))
    first = initial[0]["object_id"]
    # Headers and one-line signatures can otherwise crowd out every body.
    bodies = [item["object_id"] for item in initial if item["object_id"] != first
              and item["kind"] == "chunk"
              and any(mark in PROSE.sub(" ", item["excerpt"]) for mark in ("=", "{", "return "))]
    additions = [key for key in ranked if key != first][:limit // 2]
    selected = dict.fromkeys([first, *additions, *bodies, *ranked])
    return [hits[key] for key in list(selected)[:limit]]


def followup(kb, data_dir, query, source_id=None):
    start = time.perf_counter()
    base = search(kb, data_dir, query, "hybrid", 5, source_id)
    first = base["evidence"]
    result = dict(initial=first, evidence=first, generation=base["generation"],
                  model=base["embedding_model"], rewrites=[], status="no-expansion",
                  first_ms=round((time.perf_counter() - start) * 1000), followup_ms=0)
    started = time.perf_counter()
    keys = code_keys(first, source_id)
    if not keys or len(concepts(query)) < 2:
        return result
    versions = {(s["source_id"], s["file_id"]): s["version"]
                for s in (item["source"] for item in first)}
    try:
        rows = run(kb, data_dir, "sql", "--query", catalog_query(keys))["rows"]
        rows = [row for row in rows if (row["source_id"], row["file_id"]) in keys]
        if any(row["file_version"] != versions[row["source_id"], row["file_id"]] for row in rows):
            result["status"] = "index-changed"
            return result
        rewrites, scores = plan(query, rows)
        extra = []
        for src in dict.fromkeys(k[0] for k in keys):
            if not rewrites.get(src):
                continue
            reply = search(kb, data_dir, rewrites[src], "lexical", 32, src)
            if reply["generation"] != base["generation"]:
                result["status"] = "index-changed"
                return result
            result["rewrites"].append(rewrites[src])
            for hit in reply["evidence"]:
                ref = hit["source"]
                key = ref["source_id"], ref["file_id"]
                if key in keys and key[0] == src and versions[key] == ref["version"]:
                    extra.append(hit)
        if extra:
            result.update(status="expanded", evidence=combine(first, extra, scores))
    except (RuntimeError, KeyError, ValueError, subprocess.TimeoutExpired) as error:
        result["status"] = "fallback-" + type(error).__name__
    finally:
        result["followup_ms"] = round((time.perf_counter() - started) * 1000)
    return result


def benchmark(kb, root, manifest):
    """The relevance labels are used only after retrieving a case."""
    cases = []
    totals = {}
    for case in manifest["cases"]:
        directory = (root / case["index"]).resolve()
        if not directory.is_relative_to(root.resolve()):
            raise ValueError("index outside benchmark root")
        result = followup(kb, directory, case["query"])
        entry = {name: case[name] for name in ("group", "index", "query", "target")}
        stats = totals.setdefault(case["group"], {"cases": 0, "initial": 0, "final": 0})
        stats["cases"] += 1
        for label, key in (("initial", "initial"), ("final", "evidence")):
            sources = [hit["source"] for hit in result.pop(key)]
            locations = [(Path(s["path"]).name, s["start_line"], s["end_line"]) for s in sources]
            entry[label] = [f"{path}:{start}-{end}" for path, start, end in locations]
            if case["target"]:
                filename, line = case["target"].rsplit(":", 1)
                rank = next((rank for rank, (path, start, end) in enumerate(locations, 1)
                             if path == filename and start <= int(line) <= end), None)
                entry[label + "_rank"] = rank
                stats[label] += int(rank is not None)
            else:
                entry["unchanged"] = entry["initial"] == entry[label]
        cases.append({**entry, **result})
    return {**manifest, "totals": totals, "cases": cases}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="?")
    parser.add_argument("--benchmark", type=Path)
    parser.add_argument("--data-dir", required=True, type=Path)
    default_kb = "target/release/kb.exe" if sys.platform == "win32" else "target/release/kb"
    parser.add_argument("--kb", type=Path, default=Path(default_kb))
    parser.add_argument("--source-id")
    args = parser.parse_args()
    if args.benchmark and not (args.query or args.source_id):
        manifest = json.loads(args.benchmark.read_text(encoding="utf-8"))
        result = benchmark(args.kb, args.data_dir, manifest)
    elif args.query and not args.benchmark:
        result = followup(args.kb, args.data_dir, args.query, args.source_id)
    else:
        parser.error("supply QUERY [--source-id ID] or --benchmark MANIFEST")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
