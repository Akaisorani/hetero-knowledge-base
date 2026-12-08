"""Verify an external MCP client can query just one room of a published mixed export."""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


ROOT = Path(__file__).resolve().parents[3]
FIX = ROOT / "fixtures/work-im/sources"
MESSAGES = "SELECT object_id,message_id,conversation_kind,content FROM knowledge.messages ORDER BY message_id LIMIT 30"
SHORTEST = """SELECT p.hops FROM GRAPH_TABLE (knowledge.graph
    MATCH route = ANY SHORTEST (a:Object)-[:Link]->{1,3}(b:Object)
    WHERE a.id = $1 AND b.id = $2 COLUMNS (PATH_LENGTH(route) AS hops)) AS p LIMIT 5"""
TRAVERSE = """WITH roots(id) AS (VALUES ($1),($2))
    SELECT r.id, g.target, g.relation FROM roots AS r
    CROSS JOIN LATERAL GRAPH_TABLE (knowledge.graph MATCH (a:Object)-[e:Link]->(b:Object)
    WHERE a.id = r.id COLUMNS (b.id AS target,e.relation AS relation)) AS g LIMIT 100"""
NEAREST = "SELECT v.object_id FROM VECTOR_TABLE (knowledge.chunks QUERY TEXT ($1) TOP 1) AS v LIMIT 1"


@contextlib.contextmanager
def mcp(kb, profile, env):
    proc = subprocess.Popen([kb,"mcp","--profile",profile],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL,encoding="utf-8",env=env)
    responses = queue.Queue()
    def reader():
        for line in proc.stdout:
            responses.put(json.loads(line))
        responses.put(None)
    threading.Thread(target=reader,daemon=True).start()
    serial=0
    def rpc(method, params, notify=False):
        nonlocal serial
        serial+=1
        frame = {"jsonrpc":"2.0","method":method,"params":params}
        if not notify:
            frame["id"] = serial
        proc.stdin.write(json.dumps(frame)+"\n")
        proc.stdin.flush()
        if not notify:
            response=responses.get(timeout=75)
            assert response and response["id"] == serial,response
            return response
    def call(name,args,deny=False):
        result=rpc("tools/call",{"name":name,"arguments":args}).get("result",{})
        if deny:
            assert result.get("isError"),(name,result)
            return result
        assert "structuredContent" in result and not result.get("isError"),(name,result)
        return result["structuredContent"]
    try:
        assert rpc("initialize",{"protocolVersion":"2025-11-25"})["result"]["capabilities"]["tools"] is not None
        rpc("notifications/initialized",{},True)
        yield call
    finally:
        proc.stdin.close()
        try:
            proc.wait(8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def verify(kb, report_path):
    with tempfile.TemporaryDirectory(prefix="kb-mcp-room-") as temp, contextlib.ExitStack() as cleanup:
        root=Path(temp)
        source, data = root/"原始导出", root/"工作区"
        source.mkdir()
        env={k:v for k,v in os.environ.items() if not k.startswith(("KB_LLM_", "DEEPSEEK_")) and k!="KB_ENGINE_MANIFEST"}
        model_calls=[]
        class CountModel(BaseHTTPRequestHandler):
            def do_POST(self):
                model_calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                result=json.dumps({"sql":"SELECT COUNT(*) AS n FROM knowledge.messages LIMIT 1","params":[],"reason":None})
                payload=json.dumps({"choices":[{"finish_reason":"stop","message":{"content":result}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            def log_message(self,*_): pass
        model=ThreadingHTTPServer(("127.0.0.1",0),CountModel)
        threading.Thread(target=model.serve_forever,daemon=True).start()
        cleanup.callback(model.server_close)
        cleanup.callback(model.shutdown)
        env.update(KB_LLM_MODEL="fixture",KB_LLM_API_KEY="synthetic-test-key",KB_LLM_PROTOCOL="chat_completions",
                   KB_LLM_PROFILE=root.name,KB_LLM_API_URL=f"http://127.0.0.1:{model.server_port}/v1")
        def cli(*args):
            reply=subprocess.run([kb,*args],env=env,capture_output=True,encoding="utf-8",timeout=90)
            if reply.returncode:
                raise RuntimeError(reply.stderr)
            return json.loads(reply.stdout)
        def full(statement, params=()):
            return cli("sql","--data-dir",data,"--query",statement,"--params",json.dumps(params))["rows"]
        public = json.loads((FIX/"team/room.json").read_text(encoding="utf-8"))
        direct = json.loads((FIX/"direct/room.json").read_text(encoding="utf-8"))["conversations"][0]
        public["conversations"].append(direct)
        private_marker = "PRIVATE-IM-PROOF-26"
        shared_marker = "SHARED-ATTACHMENT-26"
        direct["messages"][1]["content"] += " " + private_marker
        private_query=direct["messages"][1]["content"]
        public["conversations"][0]["messages"][0]["content"] += (
            "\nDecision Workspace.Rollout | 2026-01-01 | confirmed | public-canary"
        )
        direct["messages"][0]["content"] += (
            "\nDecision Workspace.Rollout | 2026-01-02 | confirmed | private-scope-rollout"
        )
        shared = {"attachment_id":"common","export_relative_path":"shared.md","display_name":"shared.md"}
        public["conversations"][0]["messages"][3]["attachments"].append(shared)
        direct["messages"][1]["attachments"]=[shared]
        (source/"decision.md").write_bytes((FIX/"team/decision.md").read_bytes())
        (source/"shared.md").write_text(shared_marker,encoding="utf-8")
        export=source/"mixed.json"
        export.write_text(json.dumps(public,ensure_ascii=False),encoding="utf-8")
        def digest():
            return {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in source.iterdir()}
        original=digest()
        rooms={r["kind"]:r["selection_id"] for r in cli("im-preview","--file",export)["conversations"]}
        ingested=cli("ingest","--root",source,"--data-dir",data,"--embedding","test",
                     "--im-conversations",rooms["group"]+","+rooms["direct"])
        all_messages=full(MESSAGES)
        group={r["message_id"]:r["object_id"] for r in all_messages if r["conversation_kind"]=="group"}
        dm={r["message_id"]:r["object_id"] for r in all_messages if r["conversation_kind"]=="direct"}
        assert (len(group),len(dm))==(6,2)
        assert group["101"]!=dm["101"]
        # The full workspace has a two-hop route between disconnected group messages via the mixed container.
        assert full(SHORTEST,[group["099"],group["104"]])==[{"hops":2}]
        assert full(SHORTEST,[dm["102"],dm["101"]])==[{"hops":1}]
        assert any(row["id"]==dm["102"] for row in full(TRAVERSE,[group["102"],dm["102"]]))
        assert full(NEAREST,[private_query])==[{"object_id":dm["102"]}]
        profile=root/"trusted.json"
        grant={"source_id":ingested["source_id"],"conversation_ids":[rooms["group"]]}
        connection=dict(version=1,workspace_id="demo",scope_id="one-room",principal_id="tester",data_dir=str(data),
                        whole_workspace=False,allow_sql=True,allow_excerpts=True,allow_write=True,allow_model=True,native_grants=[grant])
        def save(value):
            profile.write_text(json.dumps(value),encoding="utf-8")
        def invalid(value):
            save(value)
            p=subprocess.run([kb,"mcp","--profile",profile],input="",env=env,capture_output=True,encoding="utf-8",timeout=15)
            assert p.returncode!=0,"invalid profile opened an MCP session"
        def permitted(value, blocked):
            raw=json.dumps(value,ensure_ascii=False)
            assert all(token not in raw for token in blocked),value
        save(connection)
        blocked=[*dm.values(),rooms["direct"],"dm-52","u-qiao",private_marker,shared_marker,
                 "private-scope-rollout"]
        with mcp(kb,profile,env) as tool:
            def sql(statement,*params):
                return tool("query_sql",{"sql":statement,"params":list(params)})["rows"]
            assert "knowledge.messages" in json.dumps(tool("get_catalog",{}))
            assert sql("SELECT COUNT(*) AS n FROM knowledge.messages LIMIT 1")==[{"n":6}]
            assert tool("query_knowledge",{"question":"当前授权会话有多少条消息？"})["rows"]==[{"n":6}]
            assert len(model_calls)==1
            permitted(model_calls,blocked)
            rows=sql(MESSAGES)
            assert {r["object_id"] for r in rows}==set(group.values())
            permitted(rows,blocked)
            metadata=sql("SELECT attachments_json FROM knowledge.messages WHERE message_id=$1 LIMIT 10","102")
            permitted(metadata,["shared.md","common",*blocked])
            object_rows=sql("SELECT object_id,excerpt FROM knowledge.current_objects LIMIT 100")
            permitted(object_rows,blocked)
            readable={r["object_id"] for r in object_rows}
            assert set(group.values())<=readable and not readable.intersection(dm.values())
            vectors=sql("SELECT v.object_id FROM VECTOR_TABLE (knowledge.chunks QUERY TEXT ($1) TOP 30) AS v LIMIT 30",private_marker)
            assert vectors and all(r["object_id"] in readable for r in vectors),vectors
            # The unrestricted top hit is private. Selecting a full top-1 then filtering would be empty.
            nearest=sql(NEAREST,private_query)
            assert len(nearest)==1 and nearest[0]["object_id"] in readable,nearest
            guided=tool("search_knowledge", {"query":private_query,"retrieval_mode":"guided","graph":True})
            permitted(guided,blocked)
            assert all(row["object_id"] in readable for row in guided["citations"]),guided
            prepared=tool("search_knowledge", {"query":private_query,"retrieval_mode":"prepared","graph":True,
                                               "compile_context":True})
            permitted(prepared,blocked)
            assert all(row["object_id"] in readable for row in prepared["citations"]),prepared
            compiled=prepared["context"]
            assert compiled["citations"] and compiled["bytes"]<=4800,compiled
            assert all(row["object_id"] in readable for row in compiled["citations"]),compiled
            decision=tool("search_knowledge",{"query":"As of 2026-03-01, what is Workspace.Rollout?",
                                              "retrieval_mode":"prepared","compile_context":True})
            permitted(decision,blocked)
            proofs=[row for row in decision["context"]["citations"] if "decision" in row]
            assert len(proofs)==1 and proofs[0]["object_id"] in readable,decision
            assert "public-canary" in proofs[0]["excerpt"],decision
            tool("search_knowledge", {"query":private_query,"retrieval_mode":"guided","graph":True,
                 "focus_object":dm["102"]}, deny=True)
            edges=sql(TRAVERSE,group["102"],dm["102"])
            assert edges and all(e["id"]==group["102"] and e["target"] in readable for e in edges)
            assert any(e["relation"]=="REPLIES_TO" and e["target"]==group["101"] for e in edges)
            permitted(edges,blocked)
            assert sql(SHORTEST,group["102"],group["101"])==[{"hops":1}]
            assert sql(SHORTEST,group["099"],group["104"])==[]
            assert sql(SHORTEST,dm["102"],dm["101"])==[]
            evidence=lambda object_id: {"object_id":object_id,"file_version":1}
            assert "最多尝试三次" in tool("get_evidence",evidence(group["101"]))["excerpt"]
            denied=tool("get_evidence",evidence(dm["101"]),True)
            assert denied==tool("get_evidence",evidence("unpublished-object"),True)
            hits=tool("search_knowledge",{"query":private_marker,"limit":15})["citations"]
            permitted(hits,blocked)
            assert all(c["object_id"] in readable for c in hits)
            options={"query":"test_budget_exhausted","retrieval_mode":"lexical","threshold":0,"page_size":1}
            page=tool("search_related",options)
            cursor=page["next_cursor"]
            assert cursor and len(page["related"])==1,page
            second=tool("search_related",dict(options,cursor=cursor))
            assert len(second["related"])==1 and second["related"][0]["object_id"]!=page["related"][0]["object_id"]
            for batch in (page,second):
                permitted(batch,blocked)
                for hit in batch["related"]:
                    assert hit["object_id"] in readable
                    assert all(step["from_id"] in readable and step["to_id"] in readable
                               and step["evidence_id"] in readable for step in hit["path"])
            draft={"kind":"record.put","record_id":"check-reference","expected_revision":0,
                   "idempotency_key":"proof-1","text":"Synthetic group memo."}
            tool("apply_knowledge_change",dict(draft,evidence=[evidence(dm["101"])]),True)
            assert tool("apply_knowledge_change",dict(draft,evidence=[evidence(group["101"])]))["revision"]==1
            # Change to a different valid grant while this connection still holds the original profile.
            save(dict(connection,native_grants=[dict(grant,conversation_ids=[rooms["direct"]])]))
            tool("get_evidence",evidence(group["101"]),True)
            tool("query_sql",{"sql":MESSAGES},True)
            tool("search_related",dict(options,cursor=cursor),True)
        with mcp(kb,profile,env) as tool:
            assert {r["object_id"] for r in tool("query_sql",{"sql":MESSAGES})["rows"]}==set(dm.values())
            tool("get_evidence",evidence(group["101"]),True)
            expired=tool("search_related",dict(options,cursor=cursor),True)
            assert expired["content"][0]["text"]=="cursor_expired",expired
        save(dict(connection,native_grants=[{"source_id":grant["source_id"],"whole_source":True}]))
        with mcp(kb,profile,env) as tool:
            assert len(tool("query_sql",{"sql":MESSAGES})["rows"])==8
        save(dict(connection,allow_excerpts=False,allow_sql=False,allow_model=False))
        with mcp(kb,profile,env) as tool:
            restricted=tool("search_knowledge",{"query":private_query,"retrieval_mode":"prepared",
                                               "compile_context":True})
            assert "context" not in restricted,restricted
        record_only=dict(connection,allow_sql=False,allow_model=False,allow_write=False)
        del record_only["native_grants"]
        invalid(dict(record_only,allow_sql=True))
        invalid(dict(connection,native_grants=[{"source_id":grant["source_id"]}]))
        invalid(dict(connection,native_grants=[dict(grant,conversation_ids=[])]))
        invalid(dict(connection,native_grants=[dict(grant,whole_source=True)]))
        save(record_only)
        with mcp(kb,profile,env) as tool:
            tool("query_sql",{"sql":MESSAGES},True)
            tool("get_evidence",evidence(group["101"]),True)
            assert tool("search_knowledge",{"query":private_marker})["citations"]==[]
        assert original==digest() and len(full(MESSAGES))==8
        result={"status":"PASS","generation":ingested["generation"],"workspace_messages":8,"group_messages":6,
                "mixed_export_intermediate_path_in_full":2,"mixed_export_intermediate_path_in_group":None,
                "parameterized_graph":True,"scoped_vectors":len(vectors),"denied_private_reference":True,
                "live_revocation":True,"fail_closed_without_scope":True,"embedded_agent_count":6,
                "related_cursor_scope":True,"related_path_authorized":True,"compiled_context_scope":True,
                "decision_scope":True,
                "source_unchanged":True}
        if report_path:
            report_path.parent.mkdir(parents=True,exist_ok=True)
            report_path.write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
        print(json.dumps(result))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--kb",type=Path,required=True)
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    verify(args.kb.resolve(strict=True),args.report)
