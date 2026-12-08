"""Run the device lifecycle against an isolated loopback host, without credentials or an LLM."""
import argparse
import base64
import hashlib
import zipfile
import json
import os
from pathlib import Path
import subprocess
import tempfile
from memory_scenario import mcp


def verify(executable, kb=None):
    def run(*args, data=None, ok=True):
        reply = subprocess.run([executable, *args], input=data, capture_output=True, encoding="utf-8", timeout=40)
        if not ok:
            assert reply.returncode, args[0]
            return
        if reply.returncode:
            raise RuntimeError(f"{args[0]} failed ({reply.returncode}): {reply.stderr}")
        return json.loads(reply.stdout)

    with tempfile.TemporaryDirectory(prefix="kb-loopback-") as temp:
        root = Path(temp)
        state, workspace = root / "host", root / "工作区"
        workspace.mkdir()
        if kb:
            initial=root/"initial";initial.mkdir()
            (initial/"seed.md").write_text("Synthetic seed.",encoding="utf-8")
            run_sql=lambda sql: subprocess.check_output([kb,"sql","--data-dir",workspace,"--query",sql], encoding="utf-8")
            subprocess.run([kb,"ingest","--root",initial,"--data-dir",workspace,"--embedding","test"],check=True,stdout=subprocess.DEVNULL)
        else:
            (workspace / ".knowledge-workspace").write_bytes(b"hetero-knowledge-base/workspace-v1\n")
        profile = root / "profile.json"
        values=dict(version=1, workspace_id="demo", scope_id="team-a", principal_id="author",
                                           data_dir=str(workspace), allow_write=True, allow_excerpts=True,
                                           snapshot_sources=["logs"])
        if kb:
            values.update(kb_path=str(kb),snapshot_index_root=str(initial))
        profile.write_text(json.dumps(values),encoding="utf-8")
        invite = run("invite", "--state", state, "--profile", profile)
        proc = subprocess.Popen([executable, "serve", "--state", state, "--listen", "127.0.0.1:0"],
                                stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, encoding="utf-8")
        try:
            startup = proc.stderr.readline().strip()
            if "127.0.0.1:" not in startup:
                raise RuntimeError("host did not announce its loopback address")
            origin = "http://" + startup.split()[-1]
            cred = root / "device.credential"
            pair = ["pair", "--url", origin, "--host-id", invite["host_id"]]
            device = run(*pair, "--credential", cred, data=invite["code"] + "\n")["device_id"]
            run(*pair, "--credential", root / "second.credential", data=invite["code"] + "\n", ok=False)
            info = run("info", "--credential", cred)
            assert info["workspace_id"] == "demo" and "apply_knowledge_change" not in {v["name"] for v in info["tools"]}

            def call(tool, args, ok=True):
                return run("call", "--credential", cred, "--tool", tool, data=json.dumps(args), ok=ok)

            if kb:
                related_profile = root / "related-profile.json"
                related_profile.write_text(json.dumps(dict(values, whole_workspace=True,allow_write=False,allow_memory=True)),encoding="utf-8")
                invited = run("invite", "--state", state, "--profile", related_profile)
                related_credential = root / "related.credential"
                run(*pair, "--credential", related_credential, data=invited["code"]+"\n")
                found = run("call","--credential",related_credential,"--tool","search_related",
                            data=json.dumps({"query":"Synthetic seed","retrieval_mode":"lexical","threshold":0.005}))
                assert found["matches"] and "Synthetic seed" in found["matches"][0]["excerpt"], found
                assert str(root) not in json.dumps(found), found
                item = found["matches"][0]
                proof = {key:item[key] for key in ("object_id", "file_version")}
                checked = run("call","--credential",related_credential,"--tool","check_claim_citations",
                              data=json.dumps({"claims":[{"id":"seed","statement":"Synthetic seed.",
                                "evidence":[dict(proof,quote="Synthetic seed")]}]}))
                assert checked["claims"][0]["status"] == "quotes_verified", checked
                assert checked["claims"][0]["evidence"][0]["quote"] == "Synthetic seed", checked
                memory_writer = root / "memory-writer.json"
                memory_writer.write_text(json.dumps(dict(values,whole_workspace=True,allow_memory=True)),encoding="utf-8")
                routine = {"trigger":"Synthetic seed check","steps":["Read seed.md.","Check the seed marker."],
                           "verify":"Confirm the Synthetic seed text."}
                saved = mcp(executable,memory_writer,"apply_knowledge_change",{
                    "kind":"memory.put","memory_kind":"procedure","record_id":"seed-routine","expected_revision":0,
                    "idempotency_key":"seed-routine","title":"Synthetic seed routine","visibility":"project",
                    "procedure":routine,"evidence":[proof],
                })
                recalled = run("call","--credential",related_credential,"--tool","recall_memories",
                               data=json.dumps({"memory_kind":"procedure","query":"Synthetic seed"}))["citations"]
                assert len(recalled) == 1 and recalled[0]["object_id"] == saved["object_id"],recalled
                assert recalled[0]["procedure"] == routine and recalled[0]["evidence"] == [proof],recalled
                call("search_related", {"query":"Synthetic seed"}, ok=False)

            draft = dict(kind="record.put", record_id="linux-test-1", expected_revision=0,
                         idempotency_key="run-1", text="Synthetic Linux test passed for revision abc123.")
            call("apply_knowledge_change", draft, ok=False)
            run("grant-write", "--state", state, "--device", device)
            sources = root / "sent"
            sources.mkdir()
            document = sources / "测试.log"
            document.write_bytes("Linux log v1\nsynthetic A\n".encode())
            manifest = root / "changes.json"
            manifest.write_text(json.dumps([{"op":"put","path":document.name}]), encoding="utf-8")
            push = ["push", "--credential",cred,"--source-id","logs","--root", sources, "--manifest",manifest]
            run(*push, "--expected-revision","0","--key","batch-1",ok=False)
            run("grant-source","--state",state,"--device",device,"--source-id","logs")
            delta = run(*push, "--expected-revision","0","--key","batch-1")
            if kb:
                assert delta["status"]=="pending_index" and delta["retryable"]
                assert [p.name for p in initial.iterdir()] == ["seed.md"]
                values["snapshot_index_root"]=str(root/"managed")
                profile.write_text(json.dumps(values),encoding="utf-8")
                resumed = run("resume-index", "--state", state, "--device", device,
                              "--job", delta["job_id"], "--kb", kb)
                assert resumed["job_id"] == delta["job_id"] and resumed["index_status"] == "indexed", resumed
            assert run(*push, "--expected-revision","0","--key","batch-1")["job_id"] == delta["job_id"]
            if kb:
                indexed=call("get_job",{"job_id":delta["job_id"]})
                assert indexed["status"]=="published" and indexed["generation"]>=2,indexed
                sql="SELECT object_id FROM knowledge.current_objects WHERE excerpt LIKE '%synthetic A%' LIMIT 10"
                assert json.loads(run_sql(sql))["rows"]
            snap = delta["objects"][0]
            ref = {"object_id":snap["object_id"], "file_version":1}
            assert call("get_evidence", ref)["text"] == document.read_text(encoding="utf-8")
            document.write_text("changed log",encoding="utf-8")
            run(*push, "--expected-revision","1","--key","batch-2")
            call("get_evidence",ref,ok=False)
            assert call("search_knowledge",{"query":"changed log"})["citations"][0]["file_version"] == 2
            manifest.write_text(json.dumps([{"op":"delete","path":document.name}]), encoding="utf-8")
            run(*push, "--expected-revision","2","--key","batch-3")
            assert call("search_knowledge",{"query":"changed log"})["citations"] == []
            if kb:
                assert json.loads(run_sql(sql))["rows"]==[]
            assert document.read_text(encoding="utf-8") == "changed log"
            manifest.write_text(json.dumps([{"op":"put","path":"../outside.md"}]), encoding="utf-8")
            run(*push, "--expected-revision","3","--key","boundary",ok=False)
            # A partial staged binary is invisible. Replay and resume using the
            # same upload key, then check host indexing and original citation.
            binary = sources / "handoff.docx"
            with zipfile.ZipFile(binary, "w", compression=zipfile.ZIP_DEFLATED) as doc:
                doc.writestr("word/document.xml",
                    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                    '<w:body><w:p><w:r><w:t>Verdigris turbine blueprint</w:t></w:r></w:p></w:body></w:document>')
                doc.writestr("word/media/synthetic.bin", os.urandom(40000))
            contents = binary.read_bytes()
            digest = hashlib.sha256(contents).hexdigest()
            token = "synthetic-binary"
            def upload(offset, ok=True):
                return call("push_binary_chunk", {
                    "source_id":"logs","upload":token,"offset":offset,"total":len(contents),
                    "sha256":digest,"data":base64.b64encode(contents[offset:offset+16384]).decode()
                }, ok)
            batch = {"source_id":"logs","idempotency_key":"binary-1","expected_revision":3,"entries":[
                {"op":"binary","path":binary.name,"upload":token,"sha256":digest}
            ]}
            upload(16384, False)
            assert upload(0)["next_offset"] == 16384 and upload(0)["next_offset"] == 16384
            call("push_source_delta",batch,False)
            assert not call("search_knowledge",{"query":"handoff.docx"})["citations"]
            upload(16384)
            assert upload(32768)["status"] == "ready"
            binary_receipt=call("push_source_delta",batch)
            assert call("push_source_delta",batch)["job_id"]==binary_receipt["job_id"]
            binary_proof=call("get_evidence",{"object_id":binary_receipt["objects"][0]["object_id"],"file_version":4})
            assert binary_proof["sha256"]==digest and binary_proof["size_bytes"]==len(contents)
            if kb:
                def native(tool, arguments):
                    return run("call","--credential",related_credential,"--tool",tool,data=json.dumps(arguments))
                assert not call("search_knowledge",{"query":"Verdigris turbine","retrieval_mode":"lexical"})["citations"]
                result=native("search_knowledge",{"query":"Verdigris turbine","retrieval_mode":"lexical"})
                proof=next(p for p in result["citations"] if "Verdigris" in p.get("excerpt",""))
                reread=native("get_evidence",{k:proof[k] for k in ["object_id","file_version"]})
                assert "Verdigris turbine" in reread["excerpt"],reread
                federation=root/"federation.json"
                federation.write_text(json.dumps([
                    {"id":"original-local","workspace":str(workspace)},
                    {"id":"scoped-peer","credential":str(related_credential)}
                ]),encoding="utf-8")
                result=json.loads(subprocess.check_output([kb,"federate",federation,"search","Verdigris turbine"],encoding="utf-8"))
                assert {hit["leaf"] for hit in result["citations"]}=={"original-local","scoped-peer"},result
                remote=next(hit for hit in result["citations"] if hit["leaf"]=="scoped-peer")
                out=json.loads(subprocess.check_output([kb,"federate",federation,"evidence",remote["leaf"],
                    remote["object_id"],str(remote["file_version"])],encoding="utf-8"))
                assert "Verdigris turbine" in out["evidence"]["excerpt"],out
            assert binary.read_bytes() == contents
            receipt = call("apply_knowledge_change", draft)
            assert call("apply_knowledge_change", draft)["job_id"] == receipt["job_id"]
            call("apply_knowledge_change", dict(draft, text="different"), ok=False)
            assert call("get_job", {"job_id": receipt["job_id"]})["revision"] == 1
            cite = call("search_knowledge", {"query": "abc123"})["citations"][0]
            assert call("get_evidence", {"object_id": cite["object_id"], "file_version": 1})["text"] == draft["text"]
            call("search_knowledge", {"workspace_id": "other", "query": "abc123"}, ok=False)
            second = run("invite", "--state", state, "--profile", profile)
            other = root / "other.credential"
            other_id = run(*pair, "--credential", other, data=second["code"] + "\n")["device_id"]
            run("grant-write", "--state", state, "--device", other_id)
            run("call", "--credential", other, "--tool", "get_job", data=json.dumps({"job_id": receipt["job_id"]}), ok=False)
            with subprocess.Popen([executable, "--remote", cred], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8") as bridge:
                def rpc(method, params, rid=None):
                    frame = {"jsonrpc": "2.0", "method": method, "params": params}
                    if rid is not None:
                        frame["id"] = rid
                    bridge.stdin.write(json.dumps(frame) + "\n")
                    bridge.stdin.flush()
                    if rid is not None:
                        return json.loads(bridge.stdout.readline())
                assert rpc("initialize", {"protocolVersion": "2025-06-18"}, 1)["result"]["protocolVersion"] == "2025-06-18"
                rpc("notifications/initialized", {})
                assert "search_knowledge" in {v["name"] for v in rpc("tools/list", {}, 2)["result"]["tools"]}
                tool_args = {"name": "search_knowledge", "arguments": {"query": "abc123"}}
                assert rpc("tools/call", tool_args, 3)["result"]["structuredContent"]["citations"]
                run("revoke", "--state", state, "--device", device)
                assert rpc("tools/call", tool_args, 4)["result"]["isError"]
                bridge.stdin.close()
                bridge.wait(5)
            run("info", "--credential", cred, ok=False)
            assert run("info", "--credential", other)["device_id"] == other_id
            if os.name == "nt":
                assert b'"token":' not in cred.read_bytes()
            print("PASS: pairing, grants, retries, source add/update/delete, versioned evidence, device-bound receipts, live MCP revocation.")
        finally:
            proc.terminate()
            proc.wait(5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bridge", type=Path, required=True)
    parser.add_argument("--kb", type=Path)
    opts=parser.parse_args()
    verify(opts.bridge.resolve(strict=True),opts.kb.resolve(strict=True) if opts.kb else None)
