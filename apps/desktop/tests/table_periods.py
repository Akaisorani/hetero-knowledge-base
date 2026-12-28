"""Exercise the local table CLI. Only the two inputs/ subfolders are indexed."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def check(kb, root, model):
    def run(*args, stale=False):
        p = subprocess.run([kb, *args], capture_output=True, encoding="utf8", timeout=180,
                           env=dict(os.environ, KB_ONNX_DEVICE="cpu"))
        if stale:
            assert p.returncode and "原表已修改" in p.stderr, p.stderr
            return
        assert not p.returncode, p.stderr
        return json.loads(p.stdout)

    def add(db, folder):
        if model:
            sid = run("large-source", "register", db, folder, "all", model,
                      "--files-per-part", "10")["source_id"]
            scan = run("large-source", "scan", db, sid)
            assert scan["files"] == 1 and not scan["remaining"]
            return sid
        return run("ingest", "--root", folder, "--data-dir", db, "--embedding", "test")["source_id"]

    a, b = root / "east", root / "west"
    east, west = root / "inputs/east", root / "inputs/west"
    name = "配送明细.csv"
    header = "编号,送达日期,状态,运费\n"
    east.mkdir(parents=True)
    west.mkdir()
    (east / name).write_text(header + """001,2024-02-26,签收,880.00
002,2024-02-28,签收,15.20
003,2024-02-29,签收,30.00
004,2024-02-29,退运,300.00
005,2024-03-01,签收,15.20
006,2024-03-02,签收,-5.00
007,,签收,90.00
008,2024-02-29,签收,
""", encoding="utf8")
    (west / name).write_text(header + "901,2024-02-29,签收,11.00\n902,2024-02-28,退运,5.00\n",
                             encoding="utf8")
    sa, sb = add(a, east), add(b, west)
    q = name + " 送达日期从2024-02-27至2024-03-01排除退运后运费合计"
    x, y = run("table", a, q), run("table", b, q)
    assert "views" in x and "views" in y, (x, y)
    assert run("table", a, q, sb) is None and run("table", b, q, sa) is None
    other = add(a, west)
    assert "notice" in run("table", a, q)
    assert run("table", a, q, sa) == x
    assert run("table", a, q, other)["views"][0]["lines"] == y["views"][0]["lines"]
    assert run("table", a, "配送明细.tsv 运费合计", sa) is None
    for result, count, total in ((x, 4, "60.40"), (y, 1, "11.00")):
        view = result["views"][0]
        assert view["matched_rows"] == count and view["params"] == ["2024-02-27", "2024-03-01", "退运"]
        assert any(line.startswith(f"运费 · 合计 {total} ·") for line in view["lines"])
        assert not any(line.startswith("全表") for line in view["lines"])
    recent = run("table", a, name + " 截至2024-03-01近4天排除退运后运费合计", sa)["views"][0]
    assert all(recent[key] == x["views"][0][key]
               for key in ("conditions", "params", "matched_rows", "proof"))
    assert any(line.startswith("运费 · 合计 60.40 ·") for line in recent["lines"])
    top = run("table", a, name + " 按运费降序前2条", sa)["views"][0]
    assert top["matched_rows"] == 2 and [row["line"] for row in top["ranking"]] == [2, 5]
    tied = run("table", a, name + " 按运费升序前2条含并列", sa)["views"][0]
    assert [(r["line"], r["rank"]) for r in tied["ranking"]] == [(7, 1), (3, 2), (6, 2)]
    for bad in ("上月运费合计", "送达日期2024-02-30至2024-03-01运费合计",
                "2024-03-01到2024-01-01运费合计", "按运费前2条", "运费前2条合计"):
        result = run("table", a, name + " " + bad, sa)
        assert "notice" in result and "views" not in result, bad
    (east / name).write_text(header, encoding="utf8")
    run("table", a, q, sa, stale=True)
    assert run("table", b, q) == y
    print("PASS: dates, ties, refused partial queries, source and workspace isolation, stale original")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        check(Path(sys.argv[1]).resolve(), Path(tmp), Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else None)
