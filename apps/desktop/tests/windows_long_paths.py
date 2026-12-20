"""Regression for Lance temp-file promotion, SQLite, graph reads and incremental refresh."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


def check(kb, base):
    def run(*args):
        result = subprocess.run([kb, *args], capture_output=True, encoding="utf-8", timeout=120)
        if result.returncode:
            raise RuntimeError(result.stderr[-1000:])
        return json.loads(result.stdout)

    def nested(parent, length):
        while len(str(parent)) < length:
            parent = parent / ("索" + "x" * min(47, length - len(str(parent)) - 2))
        return parent

    source = nested(base / "source", 290)
    source.mkdir(parents=True)
    file = source / "长路径.md"
    for n in (86, 141, 275):
        db = nested(base / str(n), n)
        file.write_text("# Solar panels\n\nOrchid solar protocol version one.",encoding="utf8")
        sid = run("large-source", "register", db, source, "all", "test", "--files-per-part", "1")["source_id"]
        assert run("large-source", "scan", db, sid)["files"] == 1
        def search(expected, version):
            data = run("search", "Orchid", "--data-dir", db, "--retrieval-mode", "hybrid")
            hit = next(h for h in data["evidence"] if expected in h["excerpt"])
            assert hit["source"]["version"] == version and hit["summary_title"] == "Solar panels"
            proof = run("evidence", "--data-dir", db, "--object-id", hit["object_id"], "--file-version", str(version))
            assert proof["status"] == "current" and expected in proof["text"]
        search("version one", 1)
        file.write_text("# Solar panels\n\nOrchid solar protocol version two updated.",encoding="utf8")
        assert run("large-source", "scan", db, sid, "--refresh")["report"]["updated"] == 1
        search("version two", 2)
        deepest = max(len(str(p)) for p in db.rglob("*"))
        assert deepest >= 260
        print(f"PASS root={len(str(db))} index={deepest} source={len(str(file))} refresh, restart, title, evidence")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("kb", type=Path)
    if os.name != "nt":
        parser.error("Run this regression on Windows")
    with tempfile.TemporaryDirectory(prefix="hkb-path-") as temp:
        check(parser.parse_args().kb.resolve(), Path(temp))
