"""Offline, fixed top-3 evaluation using a real, long-lived bridge over MCP stdio."""

import argparse
from contextlib import closing
import json
import sqlite3
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "target/release"
# Topic, narrow cue, the three independent stages of an engineering task.
CASES = [
    (
        "Cirrus",
        "resumption",
        "Checkpoints allow resumption after a power cut.",
        "Resume from the last committed offset.",
        "Verified duplicate count is zero.",
    ),
    (
        "Kestrel",
        "failover",
        "A quorum gates failover.",
        "Switch to the nearest replica.",
        "Replica lag stayed below 8 seconds.",
    ),
    (
        "Juniper",
        "billing",
        "Round billing to integer cents.",
        "Convert only at the gateway.",
        "Rounding fixtures passed.",
    ),
    (
        "Lagoon",
        "caching",
        "Disable caching for private pages.",
        "Forward the no-store header.",
        "The second user received an empty cache.",
    ),
    (
        "雨燕",
        "导出",
        "导出前隐藏个人标识。",
        "先调用字段映射器。",
        "抽查三种格式均无标识。",
    ),
    (
        "星舟",
        "灰度",
        "灰度流量上限为百分之五。",
        "先在东区放量。",
        "西区流量保持为零。",
    ),
    (
        "竹影",
        "回滚",
        "回滚要保留审计记录。",
        "先恢复上一代指针。",
        "故障演练中审计连续。",
    ),
    ("晴川", "归档", "归档前校验清单。", "分区按月切换。", "冷读与原始摘要一致。"),
]
ROLES = ["decision", "handoff", "verification"]


class Session:
    def __init__(self, path):
        self.child = subprocess.Popen(
            [BIN / "kb-agent-bridge.exe", "--profile", path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf8",
        )
        self.n = 0
        self.ask("initialize", {"protocolVersion": "2025-11-25"})
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def send(self, packet):
        self.child.stdin.write(json.dumps(packet) + "\n")
        self.child.stdin.flush()

    def ask(self, method, params):
        self.n += 1
        self.send(dict(jsonrpc="2.0", id=self.n, method=method, params=params))
        reply = json.loads(self.child.stdout.readline())
        assert reply["id"] == self.n, reply
        return reply["result"]

    def call(self, name, **args):
        value = self.ask("tools/call", dict(name=name, arguments=args))
        assert not value.get("isError"), value
        return value["structuredContent"]

    def put(self, key, title, body, kind="summary", rev=0, **kwargs):
        return self.call(
            "apply_knowledge_change",
            kind="memory.put",
            record_id=key,
            expected_revision=rev,
            idempotency_key=f"put-{key}-{rev}",
            title=title,
            text=body,
            memory_kind=kind,
            visibility="private",
            evidence=[],
            **kwargs,
        )

    def close(self):
        self.child.stdin.close()
        self.child.wait(timeout=10)
        self.child.stdout.close()


def evaluate(base):
    ws = base / "workspace"
    docs = base / "docs"
    docs.mkdir()
    (docs / "reference.md").write_text("General engineering handbook.", encoding="utf8")
    subprocess.run(
        [
            BIN / "kb.exe",
            "ingest",
            "--data-dir",
            ws,
            "--root",
            docs,
            "--embedding",
            "test",
        ],
        stdout=subprocess.DEVNULL,
        check=True,
        timeout=60,
    )
    profile = dict(
        version=1,
        workspace_id="desktop",
        scope_id="desktop",
        principal_id="local-user",
        data_dir=str(ws),
        kb_path=str(BIN / "kb.exe"),
        whole_workspace=True,
        allow_memory=True,
        allow_excerpts=True,
        allow_write=True,
    )

    def connect(name, **overrides):
        path = base / (name + ".json")
        path.write_text(json.dumps(dict(profile, **overrides)), encoding="utf8")
        return Session(path)

    author = connect("author")
    for i, (topic, _, *_) in enumerate(CASES):
        author.put(f"old{i}", topic, "Obsolete setting v0.", "decision")
    for phase, role in enumerate(ROLES):
        for i, (topic, _, *bodies) in enumerate(CASES):
            extra = (
                dict(supersedes=f"old{i}", supersedes_revision=1) if phase == 0 else {}
            )
            author.put(
                f"step{i}-{phase}", topic + " " + role, bodies[phase], role, **extra
            )
    # Repeated captures, same terms across projects and >100 newer unrelated records.
    for i, (topic, cue, *bodies) in enumerate(CASES):
        for j in range(2):
            author.put(f"repeat{i}-{j}", topic + " handoff", bodies[1], "handoff")
        author.put(f"noise{i}", "Sandbox", f"Investigate {cue} in a different context.")
    for i in range(112):
        author.put(f"entry{i}", "Routine notes", f"Daily build log number {i}.")
    author.close()
    db = ws / "agent-records.sqlite3"
    reader = connect("reader")
    results = {}
    for mode in ["lexical", "organized"]:
        samples = []
        for topic, cue, *bodies in CASES:
            for query in [topic, topic + " " + cue]:
                start = time.perf_counter()
                result = reader.call("recall_memories", mode=mode, query=query, limit=3)
                latency = round((time.perf_counter() - start) * 1000, 2)
                hits = result["citations"]
                assert len(hits) <= 3
                recovered = set()
                for hit in hits:
                    full = reader.call(
                        "get_evidence",
                        object_id=hit["object_id"],
                        file_version=hit["file_version"],
                    )
                    assert (
                        full["text"] == hit["excerpt"]
                        and "Obsolete" not in full["text"]
                    )
                    if full["text"] in bodies:
                        recovered.add(bodies.index(full["text"]))
                groups = result.get("topics", [])
                samples.append(
                    dict(
                        query=query,
                        ms=latency,
                        hits=len(hits),
                        matched=len(recovered),
                        wrong=sum(h["excerpt"] not in bodies for h in hits),
                        duplicates=len(hits) - len(set(h["excerpt"] for h in hits)),
                        collapsed_nodes=len(hits)
                        - sum(len(g["members"]) - 1 for g in groups),
                    )
                )
        results[mode] = dict(
            samples=samples,
            required=len(samples) * 3,
            found=sum(s["matched"] for s in samples),
            complete=sum(s["matched"] == 3 for s in samples),
            duplicates=sum(s["duplicates"] for s in samples),
            wrong=sum(s["wrong"] for s in samples),
            hits=sum(s["hits"] for s in samples),
            median_ms=statistics.median(s["ms"] for s in samples),
        )
    integrated = reader.call("search_knowledge", query="Kestrel failover", limit=6)
    memories = [
        h for h in integrated["citations"] if h["object_id"].startswith("memory:")
    ]
    assert len(memories) == 2 and any(
        h["object_id"] == "memory:step1-0" for h in memories
    )
    assert any(h["match_basis"] == "related" for h in memories)
    semantic = reader.call(
        "recall_memories", query="Kestrel failover", mode="semantic", limit=10
    )
    assert any(h["object_id"] == "memory:step1-0" for h in semantic["citations"])
    for override in [dict(scope_id="other"), dict(principal_id="peer")]:
        peer = connect("peer", **override)
        assert not peer.call("recall_memories", query="Cirrus")["citations"]
        peer.close()
    assert not reader.call("recall_memories", query="nevermatched")["citations"]
    reader.put(
        "step0-0",
        "Cirrus decision",
        "Restart with an empty checkpoint.",
        "decision",
        rev=1,
    )
    updated = reader.call("recall_memories", query="Cirrus")
    assert any(h["excerpt"].startswith("Restart with") for h in updated["citations"])
    assert "power cut" not in json.dumps(updated)
    reader.call(
        "apply_knowledge_change",
        kind="memory.retract",
        record_id="step0-0",
        expected_revision=2,
        idempotency_key="remove-decision",
    )
    assert "Restart with" not in json.dumps(
        reader.call("recall_memories", query="Cirrus")
    )
    reader.close()
    with closing(sqlite3.connect(db)) as c:
        results["indexed_heads"] = c.execute(
            "SELECT count(*) FROM memory_topics_v1 WHERE token=0"
        ).fetchone()[0]
        assert results["indexed_heads"] >= 128
        assert not c.execute(
            "SELECT count(*) FROM memory_topics_v1 WHERE id='step0-0'"
        ).fetchone()[0]

    # Simulate an upgrade from a workspace with no topic postings. The index
    # is disposable; rebuilding it must not change any authoritative revision.
    def heads(c):
        return c.execute("SELECT * FROM memory_heads ORDER BY id").fetchall()

    with closing(sqlite3.connect(db)) as c:
        original = heads(c)
        c.execute("DELETE FROM memory_topics_v1")
        c.execute("DELETE FROM memory_topic_runs_v1")
        c.commit()
    readonly = connect("readonly", allow_write=False)
    assert readonly.call("recall_memories", query="Kestrel")["citations"]
    readonly.close()
    with closing(sqlite3.connect(db)) as c:
        assert c.execute("SELECT count(*) FROM memory_topics_v1").fetchone()[0] == 0
    client = connect("maintenance")
    pages = []
    timings = []
    for _ in range(4):
        start = time.perf_counter()
        client.call("recall_memories", query="Kestrel")
        timings.append(round(1000 * (time.perf_counter() - start), 2))
        with closing(sqlite3.connect(db)) as c:
            pages.append(
                c.execute(
                    "SELECT count(*) FROM memory_topics_v1 WHERE token=0"
                ).fetchone()[0]
            )
            assert original == heads(c)
    assert pages == [64, 128, 159, 159], pages
    results["rebuild_heads"] = pages
    results["rebuild_query_ms"] = timings
    with closing(sqlite3.connect(db)) as c:
        results["index_rows"] = c.execute(
            "SELECT count(*) FROM memory_topics_v1"
        ).fetchone()[0]
        # Measure allocated pages in an in-memory clone. Windows Python
        # SQLite builds may not ship the optional dbstat virtual table.
        with closing(sqlite3.connect(":memory:")) as clone:
            c.backup(clone)

            def used_bytes():
                pages = clone.execute("PRAGMA page_count").fetchone()[0]
                free = clone.execute("PRAGMA freelist_count").fetchone()[0]
                return (pages - free) * clone.execute("PRAGMA page_size").fetchone()[0]

            before = used_bytes()
            clone.execute("DROP TABLE memory_topics_v1")
            clone.execute("DROP TABLE memory_topic_runs_v1")
            results["index_bytes"] = before - used_bytes()
    client.put("blue1", "Blueberry decision", "Deploy on a weekday.", "decision")
    client.put("blue2", "Blueberry decision", "Deploy on Sunday.", "decision")
    conflict = client.call("recall_memories", query="Blueberry")
    assert (
        len(conflict["citations"]) == 2 and conflict["topics"][0]["multiple_decisions"]
    )
    client.close()
    masked = connect("masked", allow_excerpts=False, allow_write=False)
    hidden = masked.call("recall_memories", query="Blueberry")
    assert "topics" not in hidden and "Sunday" not in json.dumps(hidden)
    masked.close()
    # Simulate the passage of time on this disposable copy. Reclaiming one
    # page of expired postings must not block reclamation of the next page.
    with closing(sqlite3.connect(db)) as c:
        c.execute("UPDATE memory_revisions SET expires=1 WHERE id LIKE 'entry%'")
        c.commit()
    sweeper = connect("expire")
    for expected in [48, 0]:
        with closing(sqlite3.connect(db)) as c:
            c.execute("UPDATE memory_topic_runs_v1 SET stamp=1")
            c.commit()
        assert not sweeper.call("recall_memories", query="Routine")["citations"]
        with closing(sqlite3.connect(db)) as c:
            remaining = c.execute(
                "SELECT count(*) FROM memory_topics_v1 WHERE token=0 AND id LIKE 'entry%'"
            ).fetchone()[0]
            assert remaining == expected, remaining
    sweeper.close()
    results["checks"] = [
        "search_knowledge",
        "semantic_candidate",
        "expiry_multiple_pages",
        "bounded_rebuild",
        "read_only",
        "no_excerpts",
        "multiple_decisions",
        "reopen",
        "original_revision",
        "supersession",
        "update",
        "withdrawal",
        "private",
        "project",
        "negative",
    ]
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="kb-topics-") as directory:
        result = evaluate(Path(directory))
    if args.output:
        args.output.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
        )
    for mode in ("lexical", "organized"):
        print(mode, {k: v for k, v in result[mode].items() if k != "samples"})
    assert result["organized"]["found"] == 48
    assert result["organized"]["complete"] == 16
    assert all(s["collapsed_nodes"] == 1 for s in result["organized"]["samples"])
    assert result["organized"]["wrong"] <= result["lexical"]["wrong"]
