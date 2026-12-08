"""Reusable assertions for authorized, versioned memory over local and remote MCP."""
import json
import subprocess

MEMORY_MARKER = "FROSTED-SPINDLE-MEMORY"
PRIVATE_MARKER = "PRIVATE-MEMORY-FIXTURE"


def mcp(bridge, profile, name, args, expected=None):
    def request(id, method, params):
        return json.dumps(dict(jsonrpc="2.0", id=id, method=method, params=params))
    with subprocess.Popen([str(bridge), "--profile", str(profile)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True, encoding="utf8") as child:
        try:
            child.stdin.write(request(1, "initialize", {"protocolVersion": "2025-11-25"}) + "\n")
            child.stdin.flush()
            assert json.loads(child.stdout.readline())["id"] == 1
            child.stdin.write(json.dumps(dict(jsonrpc="2.0", method="notifications/initialized")) + "\n")
            child.stdin.write(request(2, "tools/call", {"name": name, "arguments": args}) + "\n")
            child.stdin.flush()
            result = json.loads(child.stdout.readline())["result"]
            if expected:
                assert result.get("isError") and result["content"][0]["text"] == expected, result
                return
            assert not result.get("isError"), result
            return result["structuredContent"]
        finally:
            child.terminate()


def put(fixture, reference, marker=MEMORY_MARKER):
    return dict(kind="memory.put", record_id=fixture, expected_revision=0,
                idempotency_key=fixture, title="Synthetic project handoff", text=marker,
                memory_kind="verification", visibility="project", evidence=[reference])


def exercise(write, reader, unrelated, no_source, ref, label):
    change = put("handoff-" + label, ref)
    receipt = write("apply_knowledge_change", change)
    assert receipt["revision"] == 1 and write("apply_knowledge_change", change)["job_id"] == receipt["job_id"]
    scope = reader("get_catalog", {})["scope_id"]
    ref_memory = dict(object_id=receipt["object_id"], file_version=1)
    found = reader("recall_memories", dict(project_id=scope, query=MEMORY_MARKER))["citations"]
    assert [item["object_id"] for item in found] == [receipt["object_id"]], found
    recalled = reader("get_evidence", ref_memory)
    assert recalled["text"] == MEMORY_MARKER and recalled["evidence"] == [ref], recalled
    source = reader("get_evidence", ref)
    assert source["object_id"] == ref["object_id"] and source["file_version"] == ref["file_version"]
    assert unrelated("recall_memories", {"query": MEMORY_MARKER})["citations"] == []
    unrelated("get_evidence", ref_memory, False)
    unrelated("recall_memories", {"project_id":scope}, False)
    assert no_source("recall_memories", {"query":MEMORY_MARKER})["citations"] == []
    no_source("get_evidence", ref_memory, False)
    semantic = reader("recall_memories", {"query": "spindle handoff", "mode": "semantic", "limit": 3})["citations"]
    assert semantic[0]["object_id"] == receipt["object_id"] and isinstance(semantic[0]["score"], (int,float)), semantic
    sql = ("SELECT m.object_id AS memory_id, o.object_id AS evidence_id, o.page, o.message_id "
           "FROM knowledge.memories m JOIN knowledge.memory_evidence e ON m.object_id=e.memory_id "
           "JOIN knowledge.current_objects o ON e.object_id=o.object_id AND e.file_version=o.file_version "
           "WHERE m.object_id=$1 LIMIT 10")
    rows = reader("query_sql", {"sql": sql, "params": [receipt["object_id"]]})["rows"]
    assert len(rows) == 1 and rows[0]["evidence_id"] == ref["object_id"], rows
    blocked = unrelated("query_sql", {"sql": sql, "params": [receipt["object_id"]]})["rows"]
    assert not blocked, blocked
    native = ("SELECT g.object_id, g.kind, g.relation FROM GRAPH_TABLE "
              "(knowledge.memory_graph MATCH (a:Object)-[e:Link]->(b:Object) "
              "WHERE a.id=$1 COLUMNS (b.id AS object_id, b.kind AS kind, e.relation AS relation)) AS g")
    native_args = {"sql": native, "params": [receipt["object_id"]]}
    assert reader("query_sql", native_args)["rows"] == [
        {"object_id": ref["object_id"], "kind": "evidence", "relation": "CITES"}]
    assert unrelated("query_sql", native_args)["rows"] == []
    no_source("query_sql", native_args, False)
    private = dict(put("private-"+label, ref, PRIVATE_MARKER), visibility="private", evidence=[])
    private_receipt = write("apply_knowledge_change", private)
    assert reader("recall_memories", {"query":PRIVATE_MARKER})["citations"] == []
    reader("get_evidence", dict(object_id=private_receipt["object_id"], file_version=1), False)
    edit = dict(change, expected_revision=1, idempotency_key=f"edit-{label}", text=MEMORY_MARKER+" revised")
    assert write("apply_knowledge_change", edit)["revision"] == 2
    write("apply_knowledge_change", dict(edit,idempotency_key=f"conflict-{label}"), False)
    reader("get_evidence", ref_memory, False)
    assert reader("get_evidence",dict(ref_memory,file_version=2))["text"] == edit["text"]
    retracted = write("apply_knowledge_change", dict(kind="memory.retract", record_id=change["record_id"],
                      expected_revision=2, idempotency_key=f"withdraw-{label}"))
    assert retracted["revision"] == 3
    assert reader("recall_memories", {"query":MEMORY_MARKER})["citations"] == []
    reader("get_evidence", ref_memory, False)
    history = write("memory_history", {"record_id":change["record_id"]})["revisions"]
    assert [h["revision"] for h in history] == [3,2,1] and history[0]["state"] == "withdrawn", history
    return {
        "citation": {k:source.get(k) for k in ("object_id","file_version","file_name","page","message_id")},
        "semantic_score":semantic[0]["score"], "sql_rows":len(rows),
        "project_isolation":True, "source_isolation":True, "private_owner_isolation":True,
        "idempotency":True, "version_conflict":True, "withdrawal_revision":retracted["revision"],
    }
