"""Offline regression for desktop answers spanning multiple partition generations."""

from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import threading


def verify(kb, home):
    db = home / "db"
    root = home / "slides"
    root.mkdir()
    sentence = "The east site has twelve stations."
    original = root / "east.txt"
    original.write_text(sentence)
    (root / "west.txt").write_text("The west site has eight stations.")
    calls = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            data = json.loads(body["messages"][1]["content"])
            if data.get("task") == "answer_from_hits" and data["question"] == "Calculate east minus west":
                self.send_response(200)
                self.end_headers()
                # An editor losing valid evidence must not replace the answer.
                edited = data.get("revision") is not None
                reply = json.dumps({"paragraphs": [
                    dict(question_part=data["question"], text="3" if not edited else "bad edit",
                         references=[dict(source=0,whole=True),dict(source=12 if edited else 1,whole=True)])
                ]})
                self.wfile.write(json.dumps({"choices": [
                    {"finish_reason": "stop", "message": {"content": reply}}
                ]}).encode())
                return
            if data.get("task") == "select_mechanism":
                assert len(data["previews"]) == 7
                self.send_response(200)
                self.end_headers()
                reply = json.dumps({"sources": [6, 1, 6]})
                self.wfile.write(json.dumps({"choices": [
                    {"finish_reason": "stop", "message": {"content": reply}}
                ]}).encode())
                return
            if data.get("task") == "answer_from_hits" and data["question"] == "Explain station counts":
                assert [p["source"] for p in data["sources"]] == [6, 1]
                assert "north4" in data["sources"][0]["excerpt"]
                self.send_response(200)
                self.end_headers()
                reply = json.dumps({"paragraphs": [
                    dict(question_part=data["question"], text="North and west each have nine stations.",
                         references=[dict(source=6,whole=True),dict(source=1,whole=True)])
                ]})
                self.wfile.write(json.dumps({"choices": [
                    {"finish_reason": "stop", "message": {"content": reply}}
                ]}).encode())
                return
            if data.get("task") == "evidence_facets":
                self.send_response(200)
                self.end_headers()
                reply = json.dumps({"queries": ["east", "west"]})
                self.wfile.write(json.dumps({"choices": [
                    {"finish_reason": "stop", "message": {"content": reply}}
                ]}).encode())
                return
            if data.get("task") == "check_restatements":
                assert len(data["pairs"]) == 1
                self.send_response(200)
                self.end_headers()
                reply = json.dumps({"redundant": [0, 999]})
                self.wfile.write(
                    json.dumps(
                        {
                            "choices": [
                                {"finish_reason": "stop", "message": {"content": reply}}
                            ]
                        }
                    ).encode()
                )
                return
            if data.get("task") == "translate_missing_concepts":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(
                    json.dumps(
                        dict(
                            choices=[
                                dict(
                                    finish_reason="stop",
                                    message=dict(content='{"keywords":""}'),
                                )
                            ]
                        )
                    ).encode()
                )
                return
            calls.append(data)
            assert sentence in data["sources"][0]["excerpt"]
            assert len(data["sources"]) == 2
            claims = [
                dict(
                    statement="East has twelve stations.",
                    evidence=[dict(source=0, quote=sentence)],
                ),
                dict(
                    statement="Wrong count.",
                    evidence=[dict(source=0, quote="five stations")],
                ),
            ]
            if data["question"] == "How many east? How many west?":
                assert data["sources"][0]["document"] != data["sources"][1]["document"]
                claims = [
                    dict(statement="East has twelve stations.", evidence=[dict(source=0, line=1)]),
                    dict(statement="West has nine stations.", evidence=[dict(source=1, quote="nine   stations.")]),
                    dict(statement="Unsupported.", evidence=[dict(source=1, line=100)]),
                    dict(statement="Wrong count.", evidence=[dict(source=0, quote="five stations", line=1)]),
                ]
            if data["question"] == "Restatement?":
                refs = [
                    dict(source=0, quote=sentence),
                    dict(source=1, quote="nine stations."),
                ]
                claims = [
                    dict(statement=t, evidence=refs)
                    for t in [
                        "There are 12 east and 9 west stations.",
                        "There are 12 east and 9 west stations, so east has 3 more.",
                    ]
                ]
            if data["question"] == "重复测试":
                claims = [
                    dict(statement=t, evidence=[dict(source=0, quote=sentence)])
                    for t in [
                        "SVM 的两个关键概念是最大间隔与核技巧。",
                        "源材料将 SVM 的两个关键概念列为最大间隔（Maximal margin）和核技巧（Kernel trick）。",
                        "SVM 的两个关键概念是最大间隔（Maximal margin）和核技巧（Kernel trick）。",
                    ]
                ]
            if data["question"] == "East and West?":
                if data.get("revision"):
                    assert data["revision"]["recheck"] == ["West"]
                    assert "East" in data["revision"]["first_draft"][0]["statement"]
                    claims = [
                        dict(
                            question_part="East",
                            statement="East and West have twelve and nine stations, respectively.",
                            evidence=[dict(source=0,line=1),dict(source=1,line=1)],
                        ),

                    ]
                else:
                    claims[0]["question_part"] = "East"
                    claims[1]["question_part"] = "West"
            answer = dict(claims=claims)
            if data["question"] == "Full answer":
                assert data["sources"][0]["excerpt"] == "1|" + sentence
                assert data["sources"][0]["last_line"] == 1
                assert data["sources"][0]["whole_allowed"] is True
                answer = dict(paragraphs=[
                    dict(text="East has three more stations than West (12 vs 9).",
                         question_part="Full answer",references=[dict(source=0,whole=True),
                             dict(source=1,line=1,end_line=1)])
                ],gaps=["unrequested derivation"])
            response = json.dumps(
                dict(
                    choices=[
                        dict(
                            finish_reason="stop",
                            message=dict(content=json.dumps(answer)),
                        )
                    ]
                )
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    def run(*args, fail=False):
        result = subprocess.run(
            [kb, *args],
            capture_output=True,
            text=True,
            encoding="utf8",
            env=dict(
                os.environ,
                KB_LLM_API_KEY="synthetic",
                KB_LLM_PROFILE="fixture-partition",
            ),
        )
        if fail:
            assert result.returncode != 0
            return
        assert not result.returncode, result.stderr[-550:]
        return json.loads(result.stdout)

    source = run(
        "large-source", "register", db, root, "all", "test", "--files-per-part", "1"
    )["source_id"]
    assert run("large-source", "scan", db, source)["published"] == 2

    def hit(name):
        result = run(
            "search",
            name,
            "--data-dir",
            db,
            "--retrieval-mode",
            "lexical",
            "--hops",
            "0",
        )
        row = next(r for r in result["evidence"] if name in r["excerpt"])
        return [row["object_id"], row["source"]["version"]]

    west = hit("west")
    (root / "west.txt").write_text("The west site now has nine stations.")
    run("large-source", "scan", db, source, "--refresh")
    assert west != hit("west")
    with HTTPServer(("127.0.0.1", 0), Model) as model:
        threading.Thread(target=model.serve_forever, daemon=True).start()
        args = [
            "answer",
            "--question",
            "How many stations?",
            "--hits",
            json.dumps([hit("east"), hit("west")]),
            "--data-dir",
            db,
            "--llm-model",
            "test",
            "--api-url",
            f"http://127.0.0.1:{model.server_port}/v1",
        ]
        for scope in [[], ["--source", source]]:
            response = run(*args, *scope)
            assert [r["status"] for r in response["claims"]] == [
                "supported",
                "insufficient",
            ]
            assert response["claims"][0]["evidence"][0]["quote"] == sentence
        retry_args = args.copy()
        retry_args[2] = "East and West?"
        repaired = run(*retry_args)
        assert repaired["rechecked_missing"]
        assert [r["statement"] for r in repaired["claims"]] == [
            "East and West have twelve and nine stations, respectively.",
        ]
        assert (
            repaired["claims"][0]["evidence"][1]["quote"]
            == "The west site now has nine stations."
        )
        retry_args[2] = "Full answer"
        whole = run(*retry_args)["claims"]
        assert len(whole) == 1 and len(whole[0]["evidence"]) == 2
        retry_args[2] = "重复测试"
        assert len(run(*retry_args)["claims"]) == 1
        retry_args[2] = "Restatement?"
        claims = run(*retry_args)["claims"]
        assert len(claims) == 1 and "3 more" in claims[0]["statement"]
        retry_args[2] = "How many east? How many west?"
        scoped = run(*retry_args, "--source", source)
        assert scoped["follow_up_searches"] == 2 and scoped["additional_passages"] == 0
        assert [r["status"] for r in scoped["claims"]] == ["supported"] * 2 + ["insufficient"] * 2
        assert scoped["claims"][0]["evidence"][0]["quote"] == sentence
        assert scoped["claims"][1]["evidence"][0]["quote"] == "The west site now has nine stations."
        run(*args, "--source", "other-source", fail=True)
        retry_args[2] = "Calculate east minus west"
        audited = run(*retry_args)
        assert audited["reviewed_answer"] and not audited["used_revision"]
        assert audited["claims"][0]["statement"] == "3"
        original.write_text("Original changed.")
        run(*args, fail=True)
        assert len(calls) == 8
        original.write_text(sentence)
        for i in range(5):
            (root / f"north{i}.txt").write_text(f"The north{i} site has nine stations.")
        run("large-source", "scan", db, source, "--refresh")
        focused = args.copy()
        focused[2] = "Explain station counts"
        focused[4] = json.dumps([hit("east"), hit("west")] + [hit(f"north{i}") for i in range(5)])
        answer = run(*focused, "--source", source)
        assert answer["focused_passages"] == 2
        assert [r["quote"] for r in answer["claims"][0]["evidence"]] == [
            "The north4 site has nine stations.", "The west site now has nine stations."
        ]
        model.shutdown()
    print(
        "PASS mixed generations, scoped and global answers, targeted repair, fabricated quotes, wrong scope, stale original"
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        verify(Path(sys.argv[1]).resolve(), Path(tmp))
