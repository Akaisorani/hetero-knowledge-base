"""Compare hand-written SQL, catalog-guided SQL and the embedded Agent via MCP."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import uuid


SQL = """SELECT h.object_id, o.file_version, g.relation
FROM VECTOR_TABLE (knowledge.chunks QUERY TEXT ($1) TOP 1) AS h
CROSS JOIN LATERAL GRAPH_TABLE (
 knowledge.graph MATCH (a:Object)<-[e:Link]-(b:Object)
 WHERE a.id = h.object_id COLUMNS (e.relation AS relation)
) AS g
JOIN knowledge.current_objects AS o ON o.object_id = h.object_id
WHERE g.relation = 'CONTAINS'
ORDER BY h.object_id LIMIT 5"""
QUERY = "test optimizer settings"


def verify(kb):
    with tempfile.TemporaryDirectory(prefix="kb-mcp-queries-") as temp:
        root = Path(temp)
        workspace, source = root / "db", root / "合成资料"
        source.mkdir()
        note = source / "设计.md"
        note.write_text("Test optimizer settings. Synthetic citation marker EXAMPLE-KB-007.", encoding="utf-8")
        env = dict(os.environ)
        for name in list(env):
            if name.startswith(("KB_LLM_", "DEEPSEEK_")) or name == "KB_ENGINE_MANIFEST":
                env.pop(name)
        env["KB_LLM_PROFILE"] = "test-" + uuid.uuid4().hex
        requests = []
        slow_started, slow_release = threading.Event(), threading.Event()

        class Model(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                if "SLOW-CANCEL-TEST" in json.dumps(requests[-1]):
                    slow_started.set()
                    slow_release.wait(6)
                text = json.dumps({"sql": SQL, "params": [QUERY], "reason": None})
                payload = json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": text}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                try:
                    self.wfile.write(payload)
                except OSError:
                    pass   # a cancelled native worker closes its model connection

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        env.update(KB_LLM_API_URL=f"http://127.0.0.1:{server.server_port}/v1",
                   KB_LLM_MODEL="fixture", KB_LLM_API_KEY="synthetic-test-key",
                   KB_LLM_PROTOCOL="chat_completions")

        def cli(*args):
            result = subprocess.run([kb, *args], capture_output=True, encoding="utf-8", env=env, timeout=60)
            if result.returncode:
                raise RuntimeError(result.stderr)
            return json.loads(result.stdout)

        cli("ingest", "--root", source, "--data-dir", workspace, "--embedding", "test")
        direct = cli("sql", "--query", SQL, "--params", json.dumps([QUERY]), "--data-dir", workspace)
        assert direct["rows"], direct
        profile = root / "connection.json"
        profile.write_text(json.dumps(dict(version=1, workspace_id="demo", principal_id="tester", scope_id="local",
                                           data_dir=str(workspace), whole_workspace=True, allow_excerpts=True,
                                           allow_sql=True, allow_model=True)), encoding="utf-8")
        proc = subprocess.Popen([kb, "mcp", "--profile", profile], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=env, encoding="utf-8")
        seq = 0
        def rpc(method, args, notify=False):
            nonlocal seq
            req = {"jsonrpc": "2.0", "method": method, "params": args}
            if not notify:
                seq += 1
                req["id"] = seq
            proc.stdin.write(json.dumps(req) + "\n")
            proc.stdin.flush()
            if not notify:
                return json.loads(proc.stdout.readline())["result"]

        def tool(name, args):
            res = rpc("tools/call", {"name": name, "arguments": args})
            if res.get("isError"):
                raise RuntimeError(f"{name}: {res}")
            return res["structuredContent"]

        try:
            rpc("initialize", {"protocolVersion": "2025-11-25"})
            rpc("notifications/initialized", {}, notify=True)
            assert "knowledge.current_objects" in json.dumps(tool("get_catalog", {}))
            assert tool("query_sql", {"sql": SQL, "params": [QUERY]})["rows"] == direct["rows"]
            plan = tool("query_sql", {"sql": SQL, "params": [QUERY], "mode": "plan"})
            assert "physical_text" in plan["plan"]
            assert tool("query_knowledge", {"question": "Which files contain the closest optimizer evidence?"})["rows"] == direct["rows"]
            registry=root/"paired-host";device=root/"observer.credential"
            invitation=cli("remote","invite","--state",registry,"--profile",profile)
            host=subprocess.Popen([kb,"remote","serve","--state",registry,"--listen","127.0.0.1:0"],stderr=subprocess.PIPE,
                                  stdout=subprocess.DEVNULL,encoding="utf-8",env=env)
            try:
                origin="http://"+host.stderr.readline().split()[-1]
                subprocess.run([kb,"remote","pair","--url",origin,"--host-id",invitation["host_id"],"--credential",device],
                               env=env,input=invitation["code"],encoding="utf-8",check=True,stdout=subprocess.DEVNULL)
                def remote(name,args):
                    result=subprocess.run([kb,"remote","call","--credential",device,"--tool",name],input=json.dumps(args),env=env,
                                          capture_output=True,encoding="utf-8",check=True,timeout=40)
                    return json.loads(result.stdout)
                assert "knowledge.current_objects" in json.dumps(remote("get_catalog",{}))
                assert remote("query_sql",{"sql":SQL,"params":[QUERY]})["rows"] == direct["rows"]
                location=remote("query_sql",{"sql":"SELECT MAX(path) AS location FROM knowledge.current_objects LIMIT 1"})["rows"]
                assert str(root) not in str(location) and "合成资料" not in str(location), location
                assert remote("query_knowledge",{"question":"Locate the relevant evidence."})["rows"] == direct["rows"]
            finally:
                host.terminate();host.wait(5)
            hit = tool("search_knowledge", {"query": QUERY})["citations"][0]
            args = dict(object_id=hit["object_id"], file_version=hit["file_version"])
            assert "EXAMPLE-KB-007" in tool("get_evidence", args)["excerpt"]
            note.write_text("Replacement", encoding="utf-8")
            assert rpc("tools/call", {"name":"get_evidence","arguments":args})["isError"]
            assert len(requests) == 2 and "EXAMPLE-KB-007" not in json.dumps(requests)
            seq += 1
            cancelled=seq
            proc.stdin.write(json.dumps({"jsonrpc":"2.0","id":cancelled,"method":"tools/call","params":{
                "name":"query_knowledge","arguments":{"question":"SLOW-CANCEL-TEST"}}})+"\n")
            proc.stdin.flush()
            assert slow_started.wait(5)
            rpc("notifications/cancelled",{"requestId":cancelled},notify=True)
            assert rpc("ping",{}) == {}
            slow_release.set()
            assert rpc("tools/list",{})["tools"]
            print("PASS: three query paths returned identical rows; vector-to-graph-to-relation, plan, citation reread and stale rejection verified.")
        finally:
            slow_release.set()
            proc.stdin.close()
            proc.wait(6)
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", type=Path, required=True)
    verify(parser.parse_args().kb.resolve(strict=True))
