"""Verify replacement, verified source freshness and portable memory backup."""
import argparse
import json
import sqlite3
import struct
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path

from host_scenario import QUOTE, setup
from memory_scenario import mcp, put


def exercise(bridge, kb):
    with tempfile.TemporaryDirectory(prefix="heterokb-memory-") as temp:
        root = Path(temp)
        data, profile, tasks = setup(root, kb)
        profile["allow_write"] = True
        path = root / "author.json"
        path.write_text(json.dumps(profile), encoding="utf8")
        call = lambda name, args, expected=None: mcp(bridge, path, name, args, expected)
        reference = tasks[3][1]
        earlier = dict(put("old", reference),text="Frosted precision spindle")
        call("apply_knowledge_change", earlier)
        assert len(call("recall_memories", {"query":"frosted spindle"})["citations"]) == 1
        semantic = {"query": "frosted spindle", "mode": "semantic"}
        first = call("recall_memories", semantic)["citations"]
        assert first[0]["object_id"] == "memory:old"
        with closing(sqlite3.connect(data / "agent-records.sqlite3")) as db:
            assert db.execute("SELECT id,revision,length(vector) FROM memory_vectors").fetchall() == [("old", 1, 256)]
            model, blob = db.execute("SELECT model,vector FROM memory_vectors WHERE id='old'").fetchone()
        assert call("recall_memories", semantic)["citations"] == first
        def score(identity):
            payload = {"query":semantic["query"], "texts":[earlier["title"]+"\n"+earlier["text"]],
                       "cached":[{"model":identity,"values":struct.unpack("<64f",blob)}]}
            raw = subprocess.check_output([str(kb),"__mcp-memory-score",str(data)],
                                          input=json.dumps(payload).encode(),timeout=30)
            return json.loads(raw)
        assert score(model)["updated"] == [None]
        assert score("obsolete-model")["updated"][0]["model"] == model
        later = dict(put("new", reference), supersedes="old", supersedes_revision=1)
        assert call("apply_knowledge_change", later)["revision"] == 1
        call("get_evidence", dict(object_id="memory:old",file_version=1), "evidence_unavailable")
        assert call("memory_history", {"record_id":"old"})["revisions"][0]["state"] == "superseded"
        with closing(sqlite3.connect(data / "agent-records.sqlite3")) as db:
            assert not db.execute("SELECT id FROM memory_vectors WHERE id='old'").fetchall()
        assert call("recall_memories", semantic)["citations"][0]["object_id"] == "memory:new"
        graph = ("SELECT m.object_id AS memory_id, g.object_id AS source_file "
                 "FROM knowledge.memories m JOIN knowledge.memory_evidence e ON m.object_id=e.memory_id "
                 "CROSS JOIN LATERAL GRAPH_TABLE (knowledge.graph MATCH (a:Object)<-[link:Link]-(b:Object) "
                 "WHERE a.id=e.object_id COLUMNS (b.id AS object_id)) AS g WHERE m.object_id=$1 LIMIT 10")
        rows = call("query_sql", {"sql":graph,"params":["memory:new"]})["rows"]
        assert rows and all(r["memory_id"]=="memory:new" for r in rows), rows
        native_graph = ("SELECT g.object_id, g.kind, g.relation FROM GRAPH_TABLE "
                        "(knowledge.memory_graph MATCH (a:Object)-[e:Link]->(b:Object) "
                        "WHERE a.id=$1 COLUMNS (b.id AS object_id, b.kind AS kind, e.relation AS relation)) AS g")
        arguments = {"sql":native_graph,"params":["memory:new"]}
        assert call("query_sql",arguments)["rows"] == [
            {"object_id":reference["object_id"],"kind":"evidence","relation":"CITES"}]
        call("apply_knowledge_change", dict(put("peer", reference), title="Related commissioning record"))
        call("apply_knowledge_change", dict(put("private-peer", reference), visibility="private"))
        graph_sql = {"sql":native_graph.replace("g.relation FROM", "g.relation, g.confidence FROM")
                    .replace("e.relation AS relation",
                        "e.relation AS relation, e.confidence AS confidence"),"params":["memory:new"]}
        author_edges = call("query_sql",graph_sql)["rows"]
        assert any(row["object_id"] == "memory:private-peer" for row in author_edges), author_edges
        peer_reader = root / "peer-reader.json"
        peer_reader.write_text(json.dumps(dict(profile, principal_id="peer-reader", allow_write=False)),
                               encoding="utf8")
        audit = {"sql": ("SELECT m.object_id, s.distinct_citations, s.reused_citations "
                         "FROM knowledge.memories m JOIN knowledge.memory_support s "
                         "ON m.object_id=s.memory_id AND m.file_version=s.memory_version "
                         "ORDER BY m.object_id")}
        personal = call("query_sql", audit)["rows"]
        assert len(personal) == 3 and all(r["distinct_citations"] == r["reused_citations"] == 1 for r in personal), personal
        visible = mcp(bridge, peer_reader, "query_sql", audit)["rows"]
        assert [r["object_id"] for r in visible] == ["memory:new", "memory:peer"], visible
        peer_edges = mcp(bridge, peer_reader, "query_sql", graph_sql)["rows"]
        assert [(row["object_id"], row["confidence"]) for row in peer_edges
                if row["relation"] == "SHARES_EVIDENCE"] == [("memory:peer", 0.35)], peer_edges
        for memory_id in ("peer","private-peer"):
            call("apply_knowledge_change", dict(kind="memory.retract", record_id=memory_id,
                 expected_revision=1, idempotency_key="retire-" + memory_id))
        another = root / "other-project.json"
        another.write_text(json.dumps(dict(profile,scope_id="other-project",allow_write=False)),encoding="utf-8")
        assert mcp(bridge,another,"query_sql",arguments)["rows"]==[]
        no_memory=root/"no-memory.json"
        no_memory.write_text(json.dumps(dict(profile,allow_memory=False,allow_write=False)),encoding="utf-8")
        mcp(bridge,no_memory,"query_sql",arguments,"query_failed")
        original = root / "source" / "result.md"
        original.write_text(QUOTE + " Revised.", encoding="utf8")
        assert call("recall_memories", {})["citations"] == []
        assert call("query_sql",arguments)["rows"] == []
        call("get_evidence", dict(object_id="memory:new",file_version=1), "stale_evidence")
        original.write_text(QUOTE, encoding="utf8")
        assert call("get_evidence", dict(object_id="memory:new",file_version=1))["evidence"] == [reference]
        change = dict(kind="memory.retract", record_id="new", expected_revision=1, idempotency_key="withdraw")
        withdrawn = call("apply_knowledge_change",change)
        with closing(sqlite3.connect(data / "agent-records.sqlite3")) as db:
            assert not db.execute("SELECT id FROM memory_vectors").fetchall()
        backup = root/"backup"
        restored = root/"restored"
        for cmd, target in [("backup",data),("restore",restored)]:
            subprocess.run([str(kb),cmd,"--data-dir",str(target),"--backup-dir",str(backup)],
                           capture_output=True,check=True,timeout=30)
        path.write_text(json.dumps(dict(profile,data_dir=str(restored))),encoding="utf8")
        assert call("get_job", {"job_id":withdrawn["job_id"]})["revision"] == 2
        assert call("memory_history",{"record_id":"new"})["revisions"][0]["state"] == "withdrawn"
        assert call("recall_memories",{})["citations"] == []
        print("PASS memory full text, replacement, original graph traversal, stale source and backup tombstone.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bridge",type=Path,required=True)
    parser.add_argument("--kb",type=Path,required=True)
    options=parser.parse_args()
    exercise(options.bridge.resolve(strict=True), options.kb.resolve(strict=True))
