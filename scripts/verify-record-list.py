"""Local answer regression. Only two input directories enter the temporary KB."""

import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from subprocess import run
import sys
from tempfile import TemporaryDirectory
from threading import Thread


def populate(root):
    north, west = root / "north", root / "west"
    north.mkdir()
    west.mkdir()
    for i in range(1, 11):
        reading = "缺失" if i == 5 else f"{i-6:+d}"
        text = f"青岚水站 {i:03} 日报，日期 2026-05-{i:02}，水位偏差 {reading} 毫米。"
        (north / f"day{i}.txt").write_text(text, encoding="utf8")
    (west / "day1.txt").write_bytes((north / "day1.txt").read_bytes())
    (west / "ledger.txt").write_text("仓库盘点 001 日报，日期 2026-05-04，件数 72 件。", encoding="utf8")
    return north, west


class Incomplete(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        bad = {"paragraphs": [{"text": "数据全为正数。", "references": [{"source": 0, "whole": True}]}]}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"choices": [{"finish_reason": "stop",
            "message": {"content": json.dumps(bad)}}]}).encode())


def verify(kb, root, port):
    db = root / "db"

    def command(*args):
        proc = run([kb, *args, "--data-dir", db], capture_output=True, encoding="utf8",
                   env=dict(os.environ, KB_LLM_API_KEY="fixture", KB_LLM_PROFILE="fixture"), timeout=90)
        assert proc.returncode == 0, proc.stderr[-500:]
        return json.loads(proc.stdout)

    for directory in populate(root):
        assert not command("ingest", "--root", directory, "--embedding", "test")["scan"]["failed_paths"]
    rows = command("sql", "--query", "SELECT object_id,file_version,filename FROM "
                   "knowledge.current_objects WHERE kind='chunk' ORDER BY filename DESC")["rows"]
    assert len(rows) == 12, rows
    hits = [[r["object_id"], r["file_version"]] for r in rows]
    questions = [
        ("逐条列出青岚水站各份日报的日期、站号和水位偏差。", set(range(1, 11)), 11),
        ("逐条列出青岚水站各份日报的日期、站号和水位偏差。内容完全相同的只列一次。", set(range(1, 11)), 10),
        ("逐条列出青岚水站 2026-05-05 各份日报的日期、站号和水位偏差。", {5}, 1),
        ("逐条列出青岚水站 2026-05-11 各份日报的日期、站号和水位偏差。", set(), 0),
        ("逐条列出青岚水站水位偏差不超过 -2 毫米的日报。", {1, 2, 3, 4}, 5),
        ("逐条列出青岚水站水位偏差大于 -1.5 毫米的日报。", {6, 7, 8, 9, 10}, 5),
        ("逐条列出青岚水站水位偏差等于 0 毫米的日报。", {6}, 1),
        ("逐条列出青岚水站水位偏差超过 4 毫米的日报。", set(), 0),
    ]
    passed = 0
    for question, days, count in questions:
        answer = command("answer", "--question", question, "--hits", json.dumps(hits),
                         "--llm-model", "fixture", "--protocol", "chat_completions",
                         "--api-url", f"http://127.0.0.1:{port}/v1")
        claims = answer["claims"]
        by_id = {r["object_id"]: Path(r["filename"]).stem for r in rows}
        ids = {c["evidence"][0]["object_id"] for c in claims if c["status"] == "supported"}
        ok = (len(claims) == len(ids) == count and {by_id[i] for i in ids} == {f"day{d}" for d in days}
              and all(len(c["evidence"]) == 1 and c["statement"] == c["evidence"][0]["quote"]
                      and c["statement"].startswith("青岚水站 ") for c in claims)
              and all(("水位偏差 缺失" in c["statement"]) ==
                      (by_id[c["evidence"][0]["object_id"]] == "day5") for c in claims)
              and not answer["follow_up_searches"])
        if not count:
            ok = len(claims) == 1 and claims[0]["status"] == "insufficient" and not ids
        ok = ok and answer["model_route"] == "verified_records"
        passed += ok
        print("PASS" if ok else "FAIL", "records", len(ids), "expected", count)
    assert passed == len(questions), (passed, len(questions))


if __name__ == "__main__":
    with TemporaryDirectory() as scratch, HTTPServer(("127.0.0.1", 0), Incomplete) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            verify(Path(sys.argv[1]).resolve(), Path(scratch), server.server_port)
        finally:
            server.shutdown()
