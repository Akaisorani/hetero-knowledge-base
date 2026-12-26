"""Run against an isolated ordinary index created by scripts/og_source_eval.py."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from memory_scenario import mcp


def check(bridge, kb, data):
    with TemporaryDirectory() as home:
        profile = Path(home) / "local.json"

        def grant(excerpts):
            profile.write_text(json.dumps(dict(version=1, workspace_id="kernel", scope_id="local",
                principal_id="reviewer", data_dir=str(data), kb_path=str(kb), whole_workspace=True,
                allow_excerpts=excerpts, allow_memory=False, allow_write=False)), encoding="utf8")

        grant(True)
        question = "RecordTransactionCommit 里 XLogWaitFlush 和 SyncRepWaitForLSN 的先后顺序及条件是什么？"
        args = dict(query=question, retrieval_mode="hybrid", graph=False, limit=5)
        result = mcp(bridge, profile, "search_knowledge", args)
        matches = [r for r in result["citations"] if r["file_name"] == "xact.cpp"
                   and r["start_line"] <= 1823 and r["end_line"] >= 1836]
        assert matches, "missing transaction commit branch"
        hit = matches[0]
        text = hit["excerpt"]
        assert 0 <= text.index("XLogWaitFlush(commitRecLSN)") < text.index("SyncRepWaitForLSN(commitRecLSN")
        ref = {key: hit[key] for key in ("object_id", "file_version")}
        proof = mcp(bridge, profile, "get_evidence", ref)
        start, end = hit["excerpt_start_byte"], hit["excerpt_end_byte"]
        assert 0 < start < end <= len(proof["excerpt"].encode()) <= 2000
        assert proof["excerpt"].encode()[start:end] == text.encode()
        assert proof["object_id"] == ref["object_id"] and proof["file_version"] == ref["file_version"]
        lookup = dict(query="SyncRepWaitForLSN", retrieval_mode="lexical", graph=False, limit=1)
        entry = mcp(bridge, profile, "search_knowledge", lookup)["citations"][0]
        assert entry["file_name"] == "syncrep.cpp" and entry["start_line"] <= 241 <= entry["end_line"]
        grant(False)
        hidden = mcp(bridge, profile, "search_knowledge", args)["citations"]
        fields = {"text", "excerpt", "excerpt_start_byte", "excerpt_end_byte", "file_name"}
        assert hidden and all(fields.isdisjoint(item) for item in hidden)
        assert fields.isdisjoint(mcp(bridge, profile, "get_evidence", ref))
        print("PASS MCP hybrid commit order, versioned evidence, lexical definition, metadata-only visibility")


if __name__ == "__main__":
    check(*(Path(name).resolve(strict=True) for name in sys.argv[1:]))
