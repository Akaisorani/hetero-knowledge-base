"""Offline checks against complete upstream files. Never ingest the answer key."""
import argparse
from pathlib import Path
import json
import os
import subprocess

from enterprise_eval import digest, file_digest

REVISION = "b819313c570b401168e282a20b1b1e0a68d21a95"
MANIFEST = "6d72a3d9a924b5f511bc9286fd2593d59d4fbc1601de26cdfbdfccfd963e345c"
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


FOLLOW_UP = {
    "hint": ("SetHintBits 在什么情况下因为 XLogNeedsFlush 不能写提示位？核对 commitLSN 条件与刷盘检查的实现、声明。",
             [("heapam_visibility.cpp", 201), ("xlog.cpp", 4039), ("xlog.h", 754)]),
    "abort": ("RecordTransactionAbort 用 XLogSetAsyncXactLSN 通知写线程，哪些分支仍需等待刷盘？找通知函数定义和声明。",
              [("xact.cpp", 2215), ("xact.cpp", 2217), ("xlog.cpp", 3254), ("xlog.h", 761)]),
    "replica": ("SyncRepReleaseWaiters 调用 SyncRepGetSyncRecPtr 时如何区分写入、刷盘和回放位置？查接口及计算实现。",
                [("syncrep.cpp", 728), ("syncrep.cpp", 926), ("syncrep.h", 167)]),
    "pin": ("heap_delete 中为什么在获取页锁前后都可能调用 visibilitymap_pin？找两处调用及实现。",
            [("heapam.cpp", 4858), ("heapam.cpp", 4871), ("visibilitymap.cpp", 168)]),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("kb", "model", "src", "db", "report"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--index", action="store_true")
    parser.add_argument("--shards", action="store_true")
    parser.add_argument("--download", action="store_true", help="fetch pinned public files into a new src directory")
    parser.add_argument("--strict", action="store_true", help="require all points in the returned excerpts")
    parser.add_argument("--follow-up", action="store_true", help="use the second set of questions")
    args = parser.parse_args()
    cases = FOLLOW_UP if args.follow_up else CASES
    src = args.src.resolve()
    if args.download:
        from urllib.request import urlopen
        src.mkdir(parents=True, exist_ok=False)
        for name in FILES:
            url = f"https://raw.githubusercontent.com/opengauss-mirror/openGauss-server/{REVISION}/src/{name}"
            with urlopen(url, timeout=60) as response:
                content = response.read(1024 * 1024)
            (src/name).parent.mkdir(parents=True, exist_ok=True)
            (src/name).write_bytes(content)
    if {p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file()} != set(FILES):
        raise ValueError(f"expected exactly the 15 files under src/ at {REVISION}")
    files = {Path(f).name: src / f for f in FILES}
    report = dict(revision=REVISION, inputs=digest({f: file_digest(src/f) for f in FILES}),
                  questions=digest(cases), kb=file_digest(args.kb), shards=args.shards, cases={})
    if report["inputs"] != MANIFEST:
        raise ValueError("source bytes differ from the reference revision")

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
    for name, (question, points) in cases.items():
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
                    or obj["source"]["source_id"] != s["source_id"]
                    or hit["excerpt"] not in obj["text"]):
                raise ValueError(f"unverifiable result {file.name}")
            if "excerpt_start_byte" in hit:
                window = obj["text"].encode()[hit["excerpt_start_byte"]:hit["excerpt_end_byte"]]
                if window != hit["excerpt"].encode():
                    raise ValueError("invalid excerpt offsets")
            top.append([file.name, s["start_line"], s["end_line"]])
            for f, line in points:
                if f != file.name or not s["start_line"] <= line <= s["end_line"]:
                    continue
                lines = file.read_bytes().splitlines(keepends=True)
                body = lines[line - 1].decode("utf8").strip()
                at = sum(map(len, lines[:line - 1])) + lines[line - 1].find(body.encode())
                begin = s["start_offset"] + hit.get("excerpt_start_byte", 0)
                end = begin + len(hit["excerpt"].encode())
                if body and body in obj["text"]:
                    found.add((f, line))
                    if begin <= at and at + len(body.encode()) <= end and body in hit["excerpt"]:
                        visible.add((f, line))
        missing = sorted(set(points) - found)
        report["cases"][name] = dict(missing=missing, invisible=sorted(set(points) - visible),
                                     top=top, lexical_ms=round(r["timings"]["lexical_ms"], 2))
        print(name, "missing", missing, "invisible", sorted(set(points) - visible), top, flush=True)
    for metric in ("missing", "invisible"):
        report[metric] = sum(bool(row[metric]) for row in report["cases"].values())
    if file_digest(args.kb) != report["kb"]:
        raise RuntimeError("candidate changed during evaluation")
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    if args.strict and report["invisible"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
