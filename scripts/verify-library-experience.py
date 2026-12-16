"""Isolated acceptance with actual release CLI, stdio MCP and synthetic data only."""
import json
from pathlib import Path
import subprocess
import tempfile
from contextlib import contextmanager

BIN = Path(__file__).resolve().parents[1] / "target/release"
KB = BIN / "kb.exe"


def run(*args, payload=None, reject=False):
    p = subprocess.run([KB, *args], input=payload, capture_output=True, timeout=60)
    assert reject == bool(p.returncode), (args, p.stdout[:250], p.stderr[:500])
    return None if reject else json.loads(p.stdout)


def action(kind, reject=False, **fields):
    return run("__library-action", reject=reject, payload=json.dumps(dict(
        workspace=str(ws), action=kind, source_id=sid, **fields)).encode())


def states():
    return {row["name"]:row["state"] for row in action("browse")["rows"]}


def exchange(child, item):
    child.stdin.write(json.dumps(item).encode() + b"\n")
    child.stdin.flush()
    return json.loads(child.stdout.readline())


@contextmanager
def mcp(**extra):
    profile = dict(version=1, workspace_id="demo", scope_id="project", principal_id="reviewer",
                   data_dir=str(ws), kb_path=str(KB), whole_workspace=True, allow_excerpts=True,
                   allow_write=True)
    profile.update(extra)
    path = ws.parent / "profile.json"
    path.write_text(json.dumps(profile))
    with subprocess.Popen([BIN / "kb-agent-bridge.exe", "--profile", path],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        def rpc(method, **args):
            res = exchange(child, dict(jsonrpc="2.0", id=2, method=method, params=args))
            assert "result" in res, res
            return res["result"]

        def tool(name, fail=False, **args):
            res = rpc("tools/call", name=name, arguments=args)
            assert bool(res.get("isError")) == fail, res
            return json.loads(res["content"][0]["text"]) if not fail else None

        rpc("initialize", protocolVersion="2025-06-18", clientInfo={"name":"fixture","version":"1"}, capabilities={})
        child.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        child.stdin.flush()
        yield tool, {entry["name"] for entry in rpc("tools/list")["tools"]}
        child.stdin.close()


def search(term):
    return run("search",term,"--data-dir",ws,"--retrieval-mode","lexical","--limit","4")["evidence"]


def desktop(term):
    with subprocess.Popen([KB, "__desktop-read"], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        res = exchange(child, ["search",term,"--data-dir",str(ws),"--retrieval-mode","lexical","--top-k","4"])
        child.stdin.close()
        assert "ok" in res, res
        return res["ok"]["evidence"]


def feedback(hit):
    toolname = "report_retrieval_feedback"
    ref = dict(object_id=hit["object_id"], file_version=hit["source"]["version"])
    q = "lostkeyword"
    args = dict(query=q, outcome="missed", task_id="task1", reason="missing", **ref)
    lookup = dict(query=q, retrieval_mode="lexical", limit=4)
    def found(response):
        return hit["object_id"] in json.dumps(response)
    with mcp() as (call, tools):
        assert toolname in tools, tools
        assert not found(call("search_knowledge", **lookup))
        assert found(call("get_evidence", **ref))
        assert call(toolname, **args)["changed"]
        assert not call(toolname, **args)["changed"]
        assert not found(call("search_knowledge", **lookup))
        assert call(toolname, **{**args, "task_id":"task2"})["task_count"] == 2
        result = call("search_knowledge", **lookup)
        assert found(result), result
        assert found(call("search_knowledge",**dict(lookup,query="  LostKeyword  ")))
        assert not found(call("search_knowledge",**dict(lookup,query="differentquery")))
        assert not found(call("search_knowledge",**dict(lookup,query="orchid",limit=1)))
        assert len(call("search_knowledge",**dict(lookup,limit=1))["citations"]) == 1
        call(toolname, **{**args,"file_version":99},fail=True)
        for t in ("u1","u2"):
            call(toolname,query="missing",outcome="unresolved",task_id=t)
        assert "feedback_advice" in call("search_knowledge",query="missing",retrieval_mode="lexical")
        call(toolname,query="missing",outcome="helpful",task_id="resolved",**ref)
        assert "feedback_advice" not in call("search_knowledge",query="missing",retrieval_mode="lexical")
        trial = dict(query="telescope",retrieval_mode="lexical",limit=4)
        before = call("search_knowledge",**trial)["citations"]
        assert len(before)>=2, before
        top = before[0]
        for t in ("n1","n2"):
            call(toolname,query="telescope",outcome="irrelevant",task_id=t,reason="weak_support",
                 object_id=top["object_id"],file_version=top["file_version"])
        after = call("search_knowledge",**trial)["citations"]
        assert after[0]["object_id"] != top["object_id"],after
        for t in ("n1","n2"):
            call(toolname,query="telescope",outcome="helpful",task_id=t,reason="verified",
                 object_id=top["object_id"],file_version=top["file_version"])
        assert call("search_knowledge",**trial)["citations"][0]["object_id"] == top["object_id"]
        print("PASS MCP negative rerank, feedback correction and repeated failure advice")
    with mcp(principal_id="another") as (call, tools):
        assert not found(call("search_knowledge", **lookup))
    with mcp(allow_write=False) as (call, tools):
        assert toolname not in tools
    print("PASS MCP replay, deduplication, scope, stale version, read-only")
    assert not found(desktop(q))
    for task_id in ("1","1","2"):
        action("feedback", **{**args, "task_id":task_id})
    assert found(desktop(q))
    import sqlite3
    db = sqlite3.connect(ws / "retrieval-feedback.sqlite3")
    for row in db.execute("select * from signals"):
        assert q not in str(row) and "zebra" not in str(row) and "task1" not in str(row)
    db.execute("update signals set at=0")
    db.commit()
    assert not found(desktop(q))
    db.close()
    for task_id in ("3","4"):
        action("feedback", **{**args,"task_id":task_id})
    assert found(desktop(q))
    print("PASS desktop replay, bounded lifetime, no plaintext query or task")
    return q


with tempfile.TemporaryDirectory(prefix="kb-experience-") as temp:
    base = Path(temp)
    ws, src = base / "workspace", base / "src"
    src.mkdir()
    (src/"a.txt").write_text("telescope bluebird foxtrot")
    (src/"b.txt").write_text("telescope orchid manual")
    run("ingest","--root",src,"--data-dir",ws,"--embedding","test")
    sources = run("sources","--data-dir",ws)
    sid = (sources if isinstance(sources,list) else sources["sources"])[0]["source_id"]
    assert states() == {"a.txt":"indexed","b.txt":"indexed"}, states()
    (src/"a.txt").write_text("telescope vehicle zebra")
    (src/"c.txt").write_text("new material")
    assert states()["a.txt"] == "changed" and states()["c.txt"] == "new", states()
    action("priority", reject=True, relative="../src/a.txt")
    action("priority",relative="a.txt")
    assert search("orchid") and search("zebra") and not search("bluebird")
    assert states()["a.txt"] == "indexed" and states()["c.txt"] == "new", states()
    print("PASS priority, siblings preserved, traversal rejected")
    q = feedback(search("zebra")[0])
    (src/"a.txt").write_text("telescope replacement")
    action("priority", relative="a.txt")
    assert not desktop(q)
    shards = base / "shards"
    shards.mkdir()
    for name in "abcd":
        (shards / (name+".txt")).write_text("partitioned "+name)
    sid = run("large-source","register",ws,shards,"txt","test","--files-per-part","1")["source_id"]
    scan = ("large-source","scan",ws,sid,"--steps","1")
    first = run(*scan)
    assert first["total_parts"] == 4 and first["remaining"] == 3, first
    action("pause")
    assert run(*scan)["remaining"] == 3
    action("priority", relative="d.txt")
    action("resume")
    assert run(*scan)["remaining"] == 2
    assert states()["d.txt"] == "indexed", states()
    print("PASS outdated correction retired, pause, resume, priority batch")
    run("source-set","--data-dir",ws,"--source-id",sid,"--enabled","no")
    action("browse",reject=True)
    action("priority",relative="b.txt",reject=True)
    action("resume",reject=True)
    print("PASS disabled source denies status browsing and queue changes")
