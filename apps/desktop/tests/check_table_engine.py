"""Check product output against the fixed, independently generated table oracle."""
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import shutil
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
import subprocess
import sys
import tempfile


def numeric(line, tag, value):
    match = re.search(re.escape(tag) + r"\s*(-?\d+(?:\.\d+)?)", line)
    assert match and Decimal(match.group(1)) == Decimal(value), (tag, value, line)


def check_sql(case, result):
    expected = case["expected"]
    assert result and result.get("views"), result
    sections = result["views"]
    lines = sections[0]["lines"]

    def find(name, records=lines):
        return next(line for line in records if line.startswith(name))

    kind = case["id"].split("-")[-1]
    if kind == "budget":
        assert len(sections) == 3
        numeric(find("预算金额"), "合计", expected["预算合计"])
        joined = sections[-1]["lines"]
        for label, key in [("匹配", "已上报部门数"), ("预算金额", "已上报部门预算"),
                           ("实付金额", "实付合计"), ("差额（左 − 右）", "已上报部门结余")]:
            numeric(joined[0], label, expected[key])
        for key, value in expected["超预算金额"].items():
            numeric(find("部门编号 " + key, joined), "右 − 左 =", value)
        for key in expected["实付为零"]:
            numeric(find("部门编号 " + key, joined), "实付金额=", 0)
        for key in expected["未上报"]:
            assert "决算 缺失" in find("部门编号 " + key, joined)
        return
    metric = find("金额 ·")
    subset = lines[next((i for i, v in enumerate(lines) if "=" in v and v.endswith(" 行")), len(lines)):]
    if kind == "summary":
        assert sections[0]["rows"] == expected["总行数"]
        numeric(metric, "合计", expected["全部金额合计"])
        for key, count in expected["状态计数"].items():
            numeric(next(s for s in lines if s.startswith("状态 ·") and "行" in s), key, count)
        assert "状态=入账" in subset[0]
        numeric(find("金额 ·", subset), "合计", expected["入账合计"])
        groups = find("区域 ·", subset).split(" · ")[1].split(" / ")
        assert groups[0].startswith(expected["入账最高区域"])
        for area, value in expected["入账分区"].items():
            numeric(find(area, groups), "金额=", value)
    elif kind == "counts":
        for tag, key in [("非空", "非空金额"), (" · 空", "空金额"), ("零", "零金额")]:
            numeric(metric, tag, expected[key])
        numeric(find("门店 · 去重计数"), "去重计数", expected["门店数"])
    elif kind in ("date", "store"):
        assert "状态=入账" in subset[0]
        if kind == "date":
            assert "区域=华南" in subset[0] and "日期=" in subset[0]
            numeric(subset[0], " · ", expected["第二天华南入账笔数"])
        else:
            assert "门店=001" in subset[0]
        numeric(find("金额 ·", subset), "合计", list(expected.values())[-1])
    elif kind == "extremes":
        for tag in ("最高", "最低"):
            row = find("金额" + ("最大" if tag == "最高" else "最小"))
            assert ("交易号=" + expected[tag + "交易号"]) in row
            if tag + "金额" in expected:
                numeric(row, "金额=", expected[tag + "金额"])
            if tag + "门店" in expected:
                assert ("门店=" + expected[tag + "门店"]) in row
    else:
        raise AssertionError(case["id"])


def check_answer(case, statements):
    def numbers(s):
        return tuple(re.findall(r"\d{4}-\d{2}-\d{2}|-?\d+(?:\.\d+)?", s))
    expected = {tuple(row) for row in case["expected"]}
    assert len(statements) == len(expected), statements
    observed = set()
    for statement, quotes in statements:
        assert not re.search(r"(?:共|合计|总计|另外|还有|其余).{0,4}[份条组]", statement), statement
        record = numbers(statement)
        assert record in expected and len(quotes) == 1 and record == numbers(quotes[0]), (statement, quotes)
        observed.add(record)
    assert observed == expected, observed


def simulate_incomplete_answer(kb, db, hits, case):
    """Reproduce a fluent but contradictory count, a missing record and a wrong sign."""
    class BadAnswer(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            packet = json.loads(request["messages"][-1]["content"])
            content = {"paragraphs": [{"text": "共五份记录，校准偏差均为 9.6 毫米。",
                                       "references": [{"source": 0, "whole": True}],
                                       "question_part": case["question"]}]}
            if packet.get("task") == "evidence_facets":
                content = {"queries": ["金额", "部门编号"]}
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"choices": [{"finish_reason": "stop",
                "message": {"content": json.dumps(content)}}]}).encode())

    ids = [[r["object_id"], r["source"]["version"]] for r in hits]
    with HTTPServer(("127.0.0.1", 0), BadAnswer) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            reply = subprocess.run([kb, "answer", "--data-dir", db, "--question", case["question"],
                                    "--hits", json.dumps(ids), "--llm-model", "fixture",
                                    "--api-url", f"http://127.0.0.1:{server.server_port}/v1",
                                    "--protocol", "chat_completions"], capture_output=True, encoding="utf8",
                                   env=dict(os.environ, KB_LLM_API_KEY="synthetic", KB_LLM_PROFILE="table-check"),
                                   timeout=60)
        finally:
            server.shutdown()
    assert reply.returncode == 0, reply.stderr[-400:]
    result = json.loads(reply.stdout)
    assert result.get("restored_records") and not result["follow_up_searches"], result
    check_answer(case, [(c["statement"], [r["quote"] for r in c["evidence"]])
                        for c in result["claims"] if c["status"] == "supported"])


def run_suite(kb, lab, db, model, partitioned):
    root = db.parent / "inputs"
    shutil.copytree(lab / "inputs", root)
    timings = []

    def run(*args):
        r = subprocess.run([kb, *args], capture_output=True, encoding="utf8", timeout=150)
        assert r.returncode == 0, r.stderr[-700:]
        return json.loads(r.stdout)

    if partitioned:
        sid = run("large-source", "register", db, root, "all", model, "--files-per-part", "3")["source_id"]
        report = run("large-source", "scan", db, sid)["report"]
    else:
        mode = "--embedding" if model == "test" else "--model-dir"
        report = run("ingest", "--root", root, "--data-dir", db, mode, model)["scan"]
    assert report["added"] == 10 and not report["failed_paths"], report
    print("indexed", report["added"], "files, partitioned", partitioned, flush=True)

    cases = json.loads((lab / "oracle.json").read_text("utf8"))
    failures = []
    for case in cases:
        key, q = case["id"], case["question"]
        try:
            if key.startswith("number-"):
                hits = run("search", q, "--data-dir", db, "--retrieval-mode", "hybrid",
                           "--top-k", "6", "--limit", "6", "--hops", "0")["evidence"]
                names = [Path(r["source"]["path"]).name for r in hits]
                if key == "number-all":
                    assert len({r["excerpt"] for r in hits}) == 6, names
                    for name in case["sources"]:
                        assert (root / name).read_bytes().decode("utf8") in [r["excerpt"] for r in hits], names
                    simulate_incomplete_answer(kb, db, hits, case)
                    if key_file := os.environ.get("KB_TABLE_TEST_KEY_FILE"):
                        ids = [[r["object_id"], r["source"]["version"]] for r in hits]
                        answer = run("answer", "--question", q, "--data-dir", db,
                                     "--key-file", key_file, "--llm-model", "deepseek-flash",
                                     "--protocol", "chat_completions", "--hits", json.dumps(ids))
                        assert not answer["follow_up_searches"], answer["follow_up_searches"]
                        statements = []
                        for claim in answer["claims"]:
                            if claim.get("status") != "supported":
                                continue
                            statement = claim["statement"]
                            quotes = []
                            for ref in claim["evidence"]:
                                obj = run("evidence", "--data-dir", db, "--object-id", ref["object_id"],
                                          "--file-version", str(ref["file_version"]))
                                assert obj["status"] == "current" and ref["quote"] in obj["text"]
                                quotes.append(obj["text"])
                            statements.append((statement, quotes))
                            print("supported", statement, flush=True)
                        check_answer(case, statements)
                        print("verified records, verbatim fallback",answer.get("restored_records"),flush=True)
                else:
                    assert names[0] in [Path(n).name for n in case["sources"]], names
            else:
                started = time.perf_counter()
                report = run("table", db, q)
                timings.append(time.perf_counter()-started)
                if key == "budget":
                    proofs = [v["proof"] for v in report["views"][:2]]
                    assert len(set(proofs)) == 2
                    for proof, heading in zip(proofs, ["预算金额", "实付金额"]):
                        item = run("evidence", "--data-dir", db, "--object-id", proof, "--file-version", "1")
                        assert heading in item["text"], item
                if partitioned and key.endswith("summary"):
                    assert run("table", db, q, sid) == report
                check_sql(case, report)
                assert run("table", db, q, "unrelated") is None
        except (AssertionError, StopIteration, IndexError, TypeError, KeyError) as exc:
            print("FAIL", key, repr(exc)[:350], flush=True)
            failures.append(key)
    assert "notice" in run("table", db, "按区域统计金额")
    assert run("table", db, "查找部门预算.xlsx中的说明") is None
    with (root / "春季流水.csv").open("ab") as file:
        file.write(b"\n")
    stale = subprocess.run([kb, "table", db, "春季流水.csv 金额合计"], capture_output=True, encoding="utf8")
    assert stale.returncode and "重新扫描" in stale.stderr and not stale.stdout, stale
    if timings:
        print("table query ms incl. process startup", [round(t*1000) for t in timings])
    print(len(cases)-len(failures), "/", len(cases), "passed. Failures", failures)
    assert not failures


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as scratch:
        run_suite(Path(sys.argv[1]).resolve(), Path(".local/table-oracle").resolve(),
                  Path(scratch) / "db", sys.argv[2] if len(sys.argv) >= 3 else "test", "--shards" in sys.argv)
