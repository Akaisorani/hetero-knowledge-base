"""Exercise the CSV size boundary, exact sums, table replacement and source visibility."""
import csv
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def check(kb, base):
    db = base / "workspace"
    root = base / "source"
    root.mkdir()
    path = root / "审计流水.csv"

    def run(*args):
        result = subprocess.run([kb, *args], capture_output=True, encoding="utf8", timeout=90)
        assert not result.returncode, result.stderr
        return json.loads(result.stdout)

    def ingest():
        report = run("ingest", "--root", root, "--data-dir", db, "--embedding", "test")
        assert not report["scan"]["failed_paths"], report
        return report

    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["编号", "金额", "备注"])
        for i in range(30000):
            writer.writerow([f"{i:06}", ["0.10", "0.20", "-0.01"][i % 3], '重复字段"quoted",\n' + "甲" * 24])
        writer.writerow(["030000", "-100.01", "尾行"])
    assert path.stat().st_size > 2 * 1024**2
    question = "审计流水.csv 金额合计"
    ingest()
    report = run("table", db, question)
    view = report["views"][0]
    assert view["rows"] == 30001 and "金额 · 合计 2799.99 ·" in "\n".join(view["lines"]), view
    item = run("evidence", "--data-dir", db, "--object-id", view["proof"])
    assert "2799.99" in item["text"] and "SQL" in item["text"], item
    sid = item["source"]["source_id"]
    for enabled in ("no", "yes"):
        run("source-set", "--data-dir", db, "--source-id", sid, "--enabled", enabled)
        assert bool(run("table", db, question, sid)) == (enabled == "yes")
    path.write_text("编号,金额\n000001,0.30\n000002,0.60\n", encoding="utf8")
    ingest()
    updated = run("table", db, question)
    assert updated["version"] > report["version"]
    assert updated["views"][0]["rows"] == 2 and "合计 0.90 ·" in "\n".join(updated["views"][0]["lines"])
    print("PASS 30001 rows, multiline CSV, summary, scope disable/enable, reindex as small table")


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        check(Path(sys.argv[1]).resolve(), Path(temp))
