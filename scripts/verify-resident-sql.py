"""Verify desktop JSONL reads with an isolated synthetic library and campaign database."""
import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
import threading
import uuid
import json
import os
from pathlib import Path
import statistics
import subprocess
import tempfile
import time

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("kb")
parser.add_argument("library")
args = parser.parse_args()
fixture = Path(__file__).resolve().parents[1]/"fixtures"/"federation"
drafts = json.loads((fixture/"nl-drafts.json").read_text(encoding="utf8"))
class Model(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        text = json.dumps(dict(drafts[1],reason=None))
        body = json.dumps({"choices":[{"message":{"content":text},"finish_reason":"stop"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)

with tempfile.TemporaryDirectory() as directory, HTTPServer(("127.0.0.1",0),Model) as model:
    threading.Thread(target=model.serve_forever,daemon=True).start()
    config = Path(directory)/"engine.json"
    config.write_bytes((fixture/"campaign.json").read_bytes())
    env = dict(os.environ, KB_ENGINE_MANIFESTS=json.dumps([str(config)]))
    env.pop("KB_ENTERPRISE_MODEL_CONFIG",None)
    env.update(KB_LLM_PROFILE=uuid.uuid4().hex, LOCALAPPDATA=directory, KB_LLM_API_KEY="local-fixture",
               KB_LLM_MODEL="fixture", KB_LLM_PROTOCOL="chat_completions",
               KB_LLM_API_URL=f"http://127.0.0.1:{model.server_port}/v1")
    with subprocess.Popen([args.kb, "__desktop-read"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE,env=env) as worker:
        def request(words):
            worker.stdin.write(json.dumps(words,ensure_ascii=False).encode()+b"\n")
            worker.stdin.flush()
            return json.loads(worker.stdout.readline())

        def query(draft, library=args.library):
            return request(["sql","--query",draft["sql"],"--data-dir",library,"--timeout-ms","90000",
                            "--mode","analyzed","--params",json.dumps(draft["params"],ensure_ascii=False)])
        try:
            times = []
            for draft in [drafts[1],*drafts]:
                start = time.perf_counter()
                reply = query(draft)
                times.append(round(1000*(time.perf_counter()-start),2))
                assert "ok" in reply,reply.get("error")
                result = reply["ok"]
                row, = result["rows"]
                assert [row[k] for k in result["columns"]][:3] == [7,212880000,202211456]
                assert result["multimodal"]["vector"]["native_calls"] == 1
            print("First call",times[0],"ms, warm",times[1:],"median",statistics.median(times[1:]))
            answer = request(["ask","--question","Synthetic campaign","--data-dir",args.library])
            assert "ok" in answer, answer.get("error")
            assert answer["ok"]["result"]["rows"][0]["region_id"] == 7
            assert answer["ok"]["optimization"]["selected"]=="global"
            wrong = query(drafts[0],str(Path(directory)/"empty"))
            assert "error" in wrong or not wrong["ok"]["rows"]
            assert "error" in request(["sql","--file","ignored","--data-dir",args.library])
            assert "error" in request(["ask","--question","test","--data-dir",args.library,"--key-file","ignored"])
            config.write_text('{"version":1,"connections":[]}',encoding="utf8")
            assert "error" in query(drafts[0])
            config.write_bytes((fixture/"campaign.json").read_bytes())
            assert query(drafts[1])["ok"]["rows"]
            print("PASS workspace, restricted options, catalog removal and restore")
        finally:
            model.shutdown()
            worker.stdin.close()
            worker.wait(timeout=15)
