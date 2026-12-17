"""Packaged desktop and MCP checks with disjoint local and remote content."""
import json
import subprocess
import sys
from pathlib import Path
import uuid
from hub import Hub


def verify_hub(root, args, port, join, ref, call, bob):
    home = root/"isolated-app"/"com.heterokb.desktop"
    home.mkdir(parents=True)
    local = root/"local-only"
    local.mkdir()
    (local/"trace.md").write_text("KBX-921 DIAGNOSTIC187",encoding="utf8")
    db = root/"local-db"
    (local/"test.md").write_text("PROJECT505 LOCALONLY739", encoding="utf8")
    subprocess.run([args.kb,"ingest","--root",local,"--data-dir",db,"--embedding","test"],
                   check=True, stdout=subprocess.DEVNULL)
    profile = dict(version=1, workspace_id="mykb", scope_id="me", principal_id="me",
                   kb_path=str(args.kb.resolve()), data_dir=str(db),whole_workspace=True,
                   allow_excerpts=True,allow_write=True,allow_memory=True)
    (home/"agent-connection.json").write_text(json.dumps(profile),encoding="utf8")
    runtime=args.bridge.resolve().parent

    cmd=[sys.executable,"-B",args.hub] if args.hub.suffix==".py" else [args.hub]
    def invoke(op, **values):
        p=subprocess.run([*cmd,"desktop","--home",home,"--runtime",runtime],
            input=json.dumps(dict(action=op,**values)).encode(),capture_output=True,timeout=55)
        if p.returncode:
            raise RuntimeError((op,p.stderr.decode(errors="replace")[-380:]))
        return json.loads(p.stdout)

    form=dict(url=f"http://127.0.0.1:{port}",host_id=join["host_id"],code=join["join_code"])
    assert len(invoke("discover",**form)["workspaces"])==2
    received=invoke("enroll",username="Helen",workspace_id="shared",**form)
    key=received["id"]
    assert len([x for x in invoke("libraries")["libraries"] if x["enabled"]])==3
    for target in ("local",key):
        invoke("toggle",library=target,enabled=True)
    toolkit=[*cmd,"mcp","--home",home,"--runtime",runtime]

    def rpc(tool, **values):
        msg=dict(jsonrpc="2.0",id=1,method="tools/call",params=dict(name=tool,arguments=values))
        reply=json.loads(subprocess.check_output(toolkit,input=json.dumps(msg).encode()+b"\n",timeout=65))
        return reply.get("result",{}).get("structuredContent")

    results=rpc("search_knowledge",query="PROJECT505",mode="lexical")
    assert results and not results["unavailable"], results
    if args.evaluate:
        terms=["LOCALONLY739","version two shared","DIAGNOSTIC187"]
        def measure(data):
            excerpts=[hit["excerpt"] for hit in data["citations"][:3]]
            return sum(any(term in text for text in excerpts) for term in terms)
        scores=[measure(rpc("search_knowledge",query="PROJECT505",mode="lexical",
                             library=lib,limit=3)) for lib in ("local",key)]
        scores.append(measure(rpc("search_knowledge",query="PROJECT505",mode="lexical",limit=3)))
        assert scores==[1,1,3],scores
        print("PASS synthetic Recall@3 local/remote/federated (denominator 3)",scores,flush=True)
    hits={item["library"]:item for item in results["citations"] if item["excerpt"] and not item.get("via")}
    assert {"local",key}==set(hits), results
    assert any(i.get("via")=="KBX-921" and "DIAGNOSTIC187" in i["excerpt"] for i in results["citations"]), results
    for target, item in hits.items():
        result=rpc("get_evidence",library=target,object_id=item["object_id"],file_version=item["file_version"])
        assert ("LOCALONLY739" if target=="local" else "shared") in result["excerpt"]
    assert not rpc("get_evidence",library=key,object_id=hits["local"]["object_id"],file_version=1)
    print("PASS desktop enrollment, combined local/remote MCP, source-bound readback",flush=True)
    note=rpc("save_private_memory",request_id=str(uuid.uuid4()),title="Private note",text="LOCALMEM127")
    assert note and note["revision"]==1
    assert not call(bob,"recall_memories",dict(query="LOCALMEM127"))["citations"]
    assert not rpc("save_private_memory",library=key,title="secret",text="deny",request_id=str(uuid.uuid4()))
    assert not rpc("publish",library=key,**ref)
    assert not rpc("search_knowledge",query="我叫Example",mode="lexical")
    assert not rpc("save_private_memory",library=key,request_id=str(uuid.uuid4()),title="leak",text="forged")
    assert not rpc("search_knowledge",query="LOCALMEM127",scope="documents",mode="lexical")["citations"]
    assert rpc("search_knowledge",query="LOCALMEM127",scope="memory",library="local")["citations"]
    assert not rpc("search_knowledge",query="ORCHID971",scope="memory")["citations"]
    offer=invoke("proposal",library=key,**ref)
    assert "shared" in offer["quote"] and "LOCAL" not in offer["quote"]
    receipt=invoke("publish",library=key,confirmed=offer["digest"],**ref)
    assert "shared" in call(bob,"get_evidence",dict(object_id=receipt["object_id"],file_version=1))["text"]
    if args.hub_agents:
        sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"crates/agent-bridge/tests"))
        import model_hosts, codex_model, argparse
        remote=dict(hub_home=home,allow_write=False,calls=[
            ["read_settings",{}],
            ["configure_retrieval",{"set":{"mode":"lexical","limit":7}}],
            ["search_knowledge",dict(query="PROJECT505")],
            ["get_evidence",dict(library=key,**ref)]],
            expected=[["recall","notes","hybrid"],["lexical","limit"],["LOCALONLY739","version two shared"],["PROJECT505","file_version"]])
        if args.dsh:
            assert invoke("dsh")["enabled"]
            opts=argparse.Namespace(dsh=args.dsh,bundle=args.bundle,bridge=None,capture=False,automatic=False,
                capture_task=False,windows_default=False,kb=None,claude=None)
            model_hosts.verify(opts,remote)
            assert not invoke("dsh")["enabled"]
        if args.claude:
            remote["companion"]=args.hub.resolve()
            opts=argparse.Namespace(dsh=None,bundle=None,bridge=None,capture=False,automatic=False,
                capture_task=False,windows_default=False,kb=None,claude=args.claude)
            model_hosts.verify(opts,remote)
        if args.codex:
            remote.update(codex_version=subprocess.check_output([args.codex,"--version"],text=True).strip(),
                server_config='[mcp_servers.heterokb]\nrequired = true\ncommand = '+json.dumps(str(args.hub.resolve()))+
                '\nargs = '+json.dumps(["mcp","--agent","codex","--home",str(home),"--runtime",str(runtime)]))
            codex_model.verify(None,args.codex,remote=remote)
        print("PASS actual agent federation with independent private and shared documents",flush=True)
    subprocess.run([args.bridge,"revoke","--state",root/"state","--device",key],check=True,stdout=subprocess.DEVNULL)
    partial=invoke("search",query="PROJECT505",mode="lexical")
    assert partial["unavailable"]==[key] and partial["citations"][0]["library"]=="local",partial
    invoke("forget",library=key)
    assert all(x.get("local") for x in invoke("libraries")["libraries"])
    print("PASS private write routing, explicit public quote, offline partial results, disconnect",flush=True)
