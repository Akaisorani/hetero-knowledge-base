"""Offline checks against complete upstream files. Never ingest the answer key."""
import argparse
from pathlib import Path
import json
import os
import subprocess

from enterprise_eval import digest, file_digest

REVISION = "b819313c570b401168e282a20b1b1e0a68d21a95"
FILES = ["include/" + f + ".h" for f in (
    "access/xlog", "access/visibilitymap", "storage/buf/bufmgr", "replication/syncrep"
)] + ["gausskernel/storage/" + f + ".cpp" for f in (
    "access/heap/heapam", "access/heap/heapam_visibility", "access/heap/visibilitymap",
    "access/nbtree/nbtinsert", "access/nbtree/nbtxlog", "access/transam/xact", "access/transam/xlog",
    "buffer/bufmgr", "replication/syncrep", "replication/walreceiver", "replication/walsender",
)]

# The same substring in another path or another branch of the function is insufficient.
CASES = {
    "commit": ("改 SyncRepWaitForLSN 的取消处理，找头文件声明、函数定义和事务提交路径的调用。",
               [("syncrep.h", 125), ("syncrep.cpp", 241), ("xact.cpp", 1836)]),
    "wake": ("同步提交挂起，SyncRepReleaseWaiters 在 ProcessStandbyReplyMessage 哪个分支被调用？找实现和声明。",
             [("walsender.cpp", 3101), ("syncrep.cpp", 692), ("syncrep.h", 133)]),
    "wal": ("改 FlushBuffer 刷脏页时必须保留的 WAL 顺序是什么？找 XLogWaitFlush 的调用、声明和实现。",
            [("bufmgr.cpp", 6844), ("xlog.h", 750), ("xlog.cpp", 3517)]),
    "vm": ("heap_update 跨页更新时 visibilitymap_clear 怎么处理新旧页？找调用和具体实现。",
           [("heapam.cpp", 6154), ("heapam.cpp", 6159), ("visibilitymap.cpp", 132)]),
    "barrier": ("SyncRepWakeQueue 怎么保证 SyncRepWaitForLSN 观察到的顺序？找 pg_write_barrier 和读屏障。",
                [("syncrep.cpp", 1468), ("syncrep.cpp", 376)]),
    "local-vs-remote": ("RecordTransactionCommit 里 XLogWaitFlush 和 SyncRepWaitForLSN 的先后顺序及条件是什么？",
                        [("xact.cpp", 1823), ("xact.cpp", 1836)]),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("kb", "model", "src", "db", "report"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--index", action="store_true")
    parser.add_argument("--shards", action="store_true")
    args = parser.parse_args()
    src = args.src.resolve()
    if {p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file()} != set(FILES):
        raise ValueError(f"expected exactly the 15 files under src/ at {REVISION}")
    files = {Path(f).name: src / f for f in FILES}
    report = dict(revision=REVISION, inputs=digest({f: file_digest(src/f) for f in FILES}),
                  questions=digest(CASES), kb=file_digest(args.kb), shards=args.shards, cases={})

    def run(*cmd):
        result = subprocess.run([args.kb, *cmd], encoding="utf8", capture_output=True,
                                env=dict(os.environ, KB_ONNX_DEVICE="cpu"), timeout=1000)
        if result.returncode:
            raise RuntimeError(result.stderr[-800:])
        return json.loads(result.stdout)

    data = ("--data-dir", args.db)
    if args.index:
        if args.db.exists():
            raise ValueError("use a new isolated data directory")
        if args.shards:
            source = run("large-source", "register", args.db, src, "all", args.model,
                         "--files-per-part", "10")["source_id"]
            scan = run("large-source", "scan", args.db, source)
            if scan["remaining"] or scan["files"] != len(FILES) or scan["report"]["failed_paths"]:
                raise ValueError(scan)
        else:
            scan = run("ingest", "--root", src, "--model-dir", args.model, "--extensions", "cpp,h", *data)["scan"]
            if scan["indexed"] != len(FILES) or scan["failed_paths"]:
                raise ValueError(scan)
    verified = {}
    for name, (question, points) in CASES.items():
        r = run("search", question, "--retrieval-mode", "hybrid", "--top-k", "5", "--limit", "5",
                "--hops", "0", *data)
        if r["test_embedding"] or r["embedding_model"] != json.loads((args.model/"manifest.json").read_text())["id"]:
            raise ValueError("model mismatch")
        found, visible, top = set(), set(), []
        for hit in r["evidence"]:
            key = (hit["object_id"], hit["source"]["version"])
            if key not in verified:
                verified[key] = run("evidence", "--object-id", key[0], "--file-version", str(key[1]), *data)
            obj = verified[key]
            s = hit["source"]
            file = Path(s["path"])
            if (obj["status"] != "current" or obj["object_id"] != key[0] or obj["file_version"] != key[1]
                    or obj["source"]["path"] != s["path"] or files[file.name] != file
                    or hit["excerpt"] not in obj["text"]):
                raise ValueError(f"unverifiable result {file.name}")
            top.append([file.name, s["start_line"], s["end_line"]])
            for f, line in points:
                if f != file.name or not s["start_line"] <= line <= s["end_line"]:
                    continue
                body = file.read_text(encoding="utf8").splitlines()[line - 1].strip()
                if body and body in obj["text"]:
                    found.add((f, line))
                    if body in hit["excerpt"]:
                        visible.add((f, line))
        missing = sorted(set(points) - found)
        report["cases"][name] = dict(missing=missing, invisible=sorted(set(points) - visible),
                                     top=top, lexical_ms=round(r["timings"]["lexical_ms"], 2))
        print(name, "missing", missing, "invisible", sorted(set(points) - visible), top, flush=True)
    for metric in ("missing", "invisible"):
        report[metric] = sum(bool(row[metric]) for row in report["cases"].values())
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
