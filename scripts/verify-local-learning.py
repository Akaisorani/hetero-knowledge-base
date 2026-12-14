"""Test the configured-model answer route with an isolated OpenAI-like fixture."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import uuid


class Model(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        packet = json.loads(request["messages"][1]["content"])
        self.server.inputs.append(packet)
        terms = ["清点", "签收"]
        task = packet["task"]
        if task == "draft_claims":
            answer = dict(
                claims=[
                    dict(id=str(i), statement=term + "已经完成。")
                    for i, term in enumerate(terms)
                ]
            )
        elif task == "review_claims":
            reviews = []
            for draft in packet["claims"]:
                quote = terms[int(draft["id"])] + "已经完成。"
                proof = [
                    dict(source=src["source"], quote=quote)
                    for src in packet["sources"]
                    if quote in src["excerpt"]
                ]
                reviews.append(dict(id=draft["id"], evidence=proof, need=None))
            answer = dict(reviews=reviews)
        elif task == "audit_claims":
            answer = dict(supported_ids=[claim["id"] for claim in packet["claims"]])
        elif task == "draft_procedure":
            answer = dict(
                title="交接核验",
                procedure=dict(
                    trigger="清点及签收",
                    cues=terms,
                    evidence_roles=["清单", "回执"],
                    steps=["核对清点清单。", "核对签收回执。"],
                    verify="验证两份原件当前有效。",
                ),
            )
        else:
            assert task == "assess_procedure"
            answer = dict(observed=True, reusable=True, read_only=True, confidence=0.96)
        body = json.dumps(
            {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": json.dumps(answer)},
                    }
                ]
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", type=Path, default=Path("target/debug/kb.exe"))
    args = parser.parse_args()
    with (
        tempfile.TemporaryDirectory() as folder,
        ThreadingHTTPServer(("127.0.0.1", 0), Model) as server,
    ):
        server.inputs = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        tmp = Path(folder)
        env = dict(
            os.environ,
            KB_LLM_PROFILE=str(uuid.uuid4()),
            KB_LLM_API_KEY="local-only",
            KB_LLM_API_URL=f"http://127.0.0.1:{server.server_port}/v1",
            KB_LLM_PROTOCOL="chat_completions",
            KB_LLM_MODEL="mock",
            NO_PROXY="127.0.0.1",
            HTTPS_PROXY="http://127.0.0.1:9",
        )
        env.pop("KB_ENTERPRISE_MODEL_CONFIG", None)

        def kb(command, *options):
            result = subprocess.run(
                [args.kb, command, "--data-dir", tmp / "knowledge", *options],
                encoding="utf8",
                capture_output=True,
                env=env,
                timeout=90,
            )
            assert result.returncode == 0, result.stderr
            return json.loads(result.stdout)

        sources = []
        for i, text in enumerate(
            ["清点已经完成。", "签收已经完成。", "清点签收 UNAUTHORIZED_ITEM"]
        ):
            root = tmp / str(i)
            root.mkdir()
            (root / "note.txt").write_text(text, encoding="utf8")
            sources.append(
                kb("ingest", "--root", root, "--embedding", "test")["source_id"]
            )
        scope = ["--source", sources[0], "--source", sources[1]]
        question = "清点和签收是否完成？"
        first = kb("answer", *scope, "--question", question, "--learn")
        assert first["learning"]["status"] == "learned", first
        assert not kb("methods", "--source", sources[0])["citations"]
        only = kb("methods", *scope)["citations"]
        assert len(only) == 1, only
        fresh = kb("answer", *scope, "--question", "请检查签收和清点。", "--learn")
        assert (
            fresh["procedures_consulted"] and fresh["learning"]["status"] == "current"
        ), fresh
        assert sum(p["task"] == "draft_procedure" for p in server.inputs) == 1
        assert "UNAUTHORIZED_ITEM" not in json.dumps(server.inputs)
        off = kb("answer", *scope, "--question", question, "--no-procedures")
        assert not off["procedures_consulted"]
        kb("methods", *scope, "--withdraw", only[0]["object_id"], "--revision", "1")
        assert not kb("methods", *scope)["citations"]
        again = kb("answer", *scope, "--question", question, "--learn")
        assert (
            again["learning"]["status"] == "stopped"
            and not again["procedures_consulted"]
        ), again
        print(
            "PASS local model, private scopes, same-named originals, Chinese reuse, deduplication, opt-out, stop"
        )
        server.shutdown()


if __name__ == "__main__":
    main()
