"""Regression for distinct numeric rows lost during cross-partition hybrid ranking.

Usage: python apps/desktop/tests/table_recall.py path/to/kb [path/to/multilingual-e5-small]
No external requests. The local model stub checks the actual evidence packet.
"""
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from zipfile import ZipFile
import json
import os
import subprocess
import sys


QUESTION = "笔记识别数据集"


def workbook(path):
    # The two data rows differ only in their digits, including cell addresses.
    with ZipFile(path, "w") as z:
        z.writestr("xl/workbook.xml", '<workbook><sheets><sheet name="Sheet1" id="s"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<Relationships><Relationship Id="s" Target="worksheets/sheet1.xml"/></Relationships>')
        values = [(QUESTION, "样本数量"), ("dataset1", 199), ("dataset2", 658)]
        rows = "".join(
            f'<row r="{i}"><c r="A{i}" t="inlineStr"><is><t>{name}</t></is></c>'
            + (f'<c r="B{i}" t="inlineStr"><is><t>{count}</t></is></c></row>' if isinstance(count, str)
               else f'<c r="B{i}"><v>{count}</v></c></row>')
            for i, (name, count) in enumerate(values, 1)
        )
        z.writestr("xl/worksheets/sheet1.xml", f"<worksheet><sheetData>{rows}</sheetData></worksheet>")


def check(kb, model, home):
    db, root = home / "db", home / "input"
    root.mkdir()
    workbook(root / "mynote.xlsx")
    for i, name in enumerate("abcdefghijklmnop"):
        (root / f"{i}.txt").write_text(f"会议记录：手写笔记识别与收集工作，项目 {name} 的情况。", encoding="utf8")

    def run(*args):
        res = subprocess.run([kb, *args], capture_output=True, encoding="utf8", timeout=120,
                             env=dict(os.environ, KB_LLM_API_KEY="synthetic", KB_LLM_PROFILE="table-recall"))
        assert res.returncode == 0, res.stderr[-500:]
        return json.loads(res.stdout)

    source = run("large-source", "register", db, root, "all", model, "--files-per-part", "10")["source_id"]
    assert run("large-source", "scan", db, source)["published"] == 2

    def search(mode, *scope):
        result = run("search", QUESTION, "--data-dir", db, "--retrieval-mode", mode,
                     "--top-k", "8", "--limit", "8", "--hops", "0", *scope)
        hits = result["evidence"]
        excel = [r for r in hits if r["source"]["path"].endswith(".xlsx") and r["excerpt"]]
        assert len(excel) == 1, (mode, excel)
        sheet = excel[0]
        assert (sheet["source"]["start_line"],sheet["source"]["end_line"]) == (1,3)
        assert "dataset1" in sheet["excerpt"] and "199" in sheet["excerpt"], (mode, excel)
        assert "dataset2" in sheet["excerpt"] and "658" in sheet["excerpt"], (mode, excel)
        return [[r["object_id"], r["source"]["version"]] for r in hits]

    search("lexical")
    search("hybrid", "--source-id", source)
    hits = search("hybrid")
    packets = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            packet = json.loads(payload["messages"][-1]["content"])
            packets.append(packet)
            refs = [dict(source=r["source"], line=i, end_line=i) for i in (2,3) for r in packet["sources"]
                    if r.get("worksheet_row") and "dataset" in r["excerpt"]]
            reply = dict(paragraphs=[dict(question_part=QUESTION, text="dataset1 199，dataset2 658", references=refs)])
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(dict(choices=[dict(finish_reason="stop", message=dict(content=json.dumps(reply)))])).encode())

    with HTTPServer(("127.0.0.1", 0), Model) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            result = run("answer", "--data-dir", db, "--question", QUESTION, "--hits", json.dumps(hits),
                         "--api-url", f"http://127.0.0.1:{server.server_port}/v1", "--llm-model", "fixture",
                         "--protocol", "chat_completions")
        finally:
            server.shutdown()
    assert len(packets) == 1 and packets[0]["task"] == "answer_from_hits"
    claims = result["claims"]
    assert len(claims) == 1 and claims[0]["status"] == "supported", result
    quotes = [e["quote"] for e in claims[0]["evidence"]]
    assert len(quotes) == 2 and all(any(f"Sheet1!A{i}" in q and f"Sheet1!B{i}" in q and n in q for q in quotes)
                                    for i, n in [(2, "199"), (3, "658")]), quotes
    if key_file := os.environ.get("KB_TABLE_TEST_KEY_FILE"):
        # Only the isolated synthetic workbook should be sent to the model.
        sheet_hits = [[c["object_id"], c["file_version"]] for c in claims[0]["evidence"][:1]]
        response = subprocess.run(
            [kb, "answer", "--data-dir", db, "--question", QUESTION,
             "--hits", json.dumps(sheet_hits), "--llm-model", "deepseek-flash", "--key-file", key_file,
             "--protocol", "chat_completions"],
            capture_output=True, encoding="utf8", timeout=150)
        assert not response.returncode, response.stderr[-400:]
        supported = [c for c in json.loads(response.stdout)["claims"] if c["status"] == "supported"]
        for row, number in [(2, "199"), (3, "658")]:
            name = f"dataset{row - 1}"
            assert any(name in c["statement"] and number in c["statement"]
                       and any(name in r["quote"] and number in r["quote"]
                               and f"Sheet1!A{row}" in r["quote"] for r in c["evidence"])
                       for c in supported), supported
        print("PASS real model", [c["statement"] for c in supported])
    # Long numeric records in plain delimited files used to receive the same
    # template penalty. Use distinct table labels so the query is unambiguous.
    for ext, sep, topic in [("csv", ",", "rainfall"), ("tsv", "\t", "inventory")]:
        folder = home / ext
        folder.mkdir()
        label = f"{topic}-measurements-validated"
        rows = [f"{label}{sep}dataset{i}{sep}{100 + i}" for i in range(1, 7)]
        (folder / f"values.{ext}").write_text(
            sep.join(["type", "id", "value"]) + "\n" + "\n".join(rows), encoding="utf8"
        )
        sid = run("large-source", "register", db, folder, "all", model)["source_id"]
        run("large-source", "scan", db, sid)
        result = run("search", label, "--data-dir", db, "--retrieval-mode", "hybrid",
                     "--top-k", "12", "--limit", "12", "--hops", "0")
        found = {line for r in result["evidence"] for line in r["excerpt"].splitlines()}
        assert not set(rows) - found, (ext, set(rows) - found)
    print("PASS XLSX, CSV, TSV, global and scoped hybrid, model packet and row-level citations")


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else "test", Path(folder))
