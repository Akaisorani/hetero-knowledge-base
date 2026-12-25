"""Run against an isolated CLI workspace. Only source directories are indexed."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def check(kb, base):
    db = base / "workspace"
    name = "出库流水.csv"
    question = name + " 排除撤销后金额合计"

    def run(*args):
        proc = subprocess.run([kb, *args], capture_output=True, encoding="utf8", timeout=90)
        assert proc.returncode == 0, proc.stderr[-500:]
        return json.loads(proc.stdout)

    def add(source, rows):
        folder = base / source
        folder.mkdir()
        (folder / name).write_text("单号,区域,状态,金额\n" + rows, encoding="utf8")
        result = run("ingest", "--root", folder, "--data-dir", db, "--embedding", "test")
        assert result["scan"]["added"] == 1 and not result["scan"]["failed_paths"]

    add("warehouse-a", "001,华南,撤销,2000.00\n002,华南,完成,100.00\n003,华北,完成,-30.20\n"
                       "004,华南,完成,-1.50\n004,华南,完成,-1.50\n006,华南,,30.00\n")
    view = run("table", db, question)["views"][0]
    source = run("evidence", "--data-dir", db, "--object-id", view["proof"])["source"]["source_id"]
    tests = [
        ("排除撤销后金额合计", 5, "96.80"),
        ("华南排除撤销后金额合计", 4, "127.00"),
        ("金额为负的笔数和金额合计", 3, "-33.20"),
        ("金额大于100的笔数", 1, "2000.00"),
        ("状态不为撤销且金额>=-1.50且金额<0的合计", 2, "-3.00"),
        ("上月到本月金额合计", None, None),
        ("仅列金额为负的前三笔", None, None),
        ("状态为待审的金额合计", None, None),
        ("华南排除撤销后金额>0.001的合计", None, None),
    ]
    failed = []
    for q, count, total in tests:
        result = run("table", db, name + " " + q) or {}
        if count is None:
            passed = "notice" in result and "views" not in result
        else:
            lines = result.get("views", [{}])[0].get("lines", [])
            passed = (any(s.endswith(f" · {count} 行") for s in lines)
                      and [s.split(" · ")[1] for s in lines if s.startswith("金额 · 合计 ")] == ["合计 " + total]
                      and not any(s.startswith("全表") for s in lines))
        if not passed:
            failed.append(q)
    print(f"conditions {len(tests)-len(failed)}/{len(tests)}", failed, flush=True)
    add("warehouse-b", "008,华南,完成,500.00\n009,华南,撤销,80.00\n")
    assert "notice" in run("table", db, question)
    assert run("table", db, question, source)["views"][0] == view
    assert run("table", db, question, "unrelated") is None
    print("same filename: ambiguity, scoped query and unknown source passed", flush=True)
    assert not failed


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        check(Path(sys.argv[1]).resolve(), Path(temp))
