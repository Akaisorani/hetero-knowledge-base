"""Exercise hybrid revision lookup and C++ snippets with local disposable roots."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile


def run(kb, db, *args):
    tail = [] if args[0] == "large-source" else ["--data-dir", db]
    p = subprocess.run([kb, *args, *tail], capture_output=True, encoding="utf8", timeout=90)
    if p.returncode:
        raise RuntimeError(p.stderr[-400:])
    return json.loads(p.stdout)


def check(kb, tmp, shards):
    db = tmp / "db"
    roots = {}
    for side in ("first", "other"):
        root = tmp / side
        root.mkdir(parents=True)
        files = {
            "entry.md": f"{side} !7891 修复 a439cd90 在 tuple.cpp 的索引等待，涉及 ReleaseTupleWaiter。",
            "test.md": f"{side} a439cd90 隔离回归 wait_order.spec 覆盖唤醒顺序。",
            "tuple.cpp": ("void ReleaseTupleWaiter() {\n" + "  /* 等待前复核 */\n" * 36
                          + f"  WakeTupleConsumer(); // {side}\n}}\n"),
            **{f"note{i}.md": f"{side} 干扰材料 !7891{i} a439cd90{i} 仅测元组排序" for i in range(10)},
        }
        for name, content in files.items():
            (root / name).write_bytes(content.encode())
        if shards:
            source = run(kb, db, "large-source", "register", db, root, "all", "test", "--files-per-part", "10")["source_id"]
            scan = run(kb, db, "large-source", "scan", db, source)
            assert not scan["remaining"] and scan["files"] == len(files)
        else:
            source = run(kb, db, "ingest", "--root", root, "--extensions", "md,cpp", "--embedding", "test")["source_id"]
        roots[side] = source

    def search(q):
        hits = run(kb, db, "search", q, "--source-id", roots["first"], "--retrieval-mode", "hybrid",
                   "--top-k", "5", "--limit", "5", "--hops", "0")["evidence"]
        assert hits and all(h["source"]["source_id"] == roots["first"] and
                            Path(h["source"]["path"]).parent == tmp / "first" for h in hits)
        return hits

    rows = search("!7891 关联的修复和隔离回归？")
    assert {Path(h["source"]["path"]).name for h in rows[:2]} == {"entry.md", "test.md"}
    code = search("ReleaseTupleWaiter 如何调用 WakeTupleConsumer？")[0]
    assert "WakeTupleConsumer();" in code["excerpt"]
    obj = run(kb, db, "evidence", "--object-id", code["object_id"], "--file-version", str(code["source"]["version"]))
    assert obj["status"] == "current"
    assert obj["text"].encode()[code["excerpt_start_byte"]:code["excerpt_end_byte"]] == code["excerpt"].encode()
    (tmp / "first" / "test.md").write_text("withdrawn", encoding="utf8")
    rows = search("!7891 关联的修复和隔离回归？")
    assert all("wait_order.spec" not in row["excerpt"] for row in rows)
    print("PASS", "shards" if shards else "ordinary", "exact reference, source scope, excerpt offsets, stale evidence")


if __name__ == "__main__":
    for layout in (False, True):
        with tempfile.TemporaryDirectory() as home:
            check(Path(sys.argv[1]), Path(home).resolve(), layout)
