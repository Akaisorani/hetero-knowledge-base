"""End-to-end MCP handoff. Each tool call uses a new host process.
Synthetic issues have different code and acceptance evidence. No answer is
copied from a completed issue into the next one.
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from host_scenario import setup
from memory_scenario import mcp

bridge, kb = map(lambda v: Path(v).resolve(), sys.argv[1:])
with tempfile.TemporaryDirectory() as d:
    root = Path(d)
    data, profile, _ = setup(root, kb)
    profile.update(allow_write=True)
    profile_path = root / "profile.json"
    profile_path.write_text(json.dumps(profile))
    src = root / "source"
    for i in range(4):
        key = f"OPS-{100 + i}"
        (src / f"code{i}.md").write_text(
            f"{key} implementation retry delay {i + 1} seconds"
        )
        (src / f"test{i}.md").write_text(
            f"{key} regression tests passed after {i + 1} seconds"
        )
        (src / f"decision{i}.md").write_text(f"{key} design approval by team {i + 1}")
    subprocess.run(
        [kb, "ingest", "--root", src, "--data-dir", data, "--embedding", "test"],
        check=True,
        capture_output=True,
    )

    def call(name, **args):
        return mcp(bridge, profile_path, name, args)

    for i in range(4):
        session = dict(task_id=f"delivery-{i}", family="release-readiness")
        start = call("resume_task", **session)
        routes = ["sql", "prepared", "verify"]
        if i >= 2:
            routes = start["strategy"]["routes"]
            assert start["strategy"]["requires_new_evidence"] and not start["steps"]
        assert routes == ["sql", "prepared", "verify"]
        issue = f"OPS-{100 + i}"
        for stage, route in enumerate(routes):
            resume = call("resume_task", **session)
            assert resume["resume_at"] == stage + 1
            if route == "sql":
                docs = call(
                    "query_sql",
                    sql="SELECT object_id,file_version,filename FROM knowledge.current_objects WHERE evidence_key=$1 ORDER BY filename",
                    params=[issue.lower()],
                )["rows"]
                assert len(docs) == 3, docs
                refs = [
                    dict(object_id=r["object_id"], file_version=r["file_version"])
                    for r in docs
                ]
            elif route == "prepared":
                hits = call(
                    "search_knowledge",
                    query=issue + " design approval",
                    retrieval_mode="prepared",
                    graph=True,
                    limit=5,
                    compile_context=True,
                )
                assert any(issue in c["excerpt"] for c in hits["citations"]), hits
                refs = resume["steps"][0]["evidence"]
            else:
                refs = resume["steps"][0]["evidence"]
                excerpts = [call("get_evidence", **ref)["excerpt"] for ref in refs]
                assert all(issue in e for e in excerpts)
                assert f"retry delay {i + 1} seconds" in excerpts[0]
                assert (
                    f"team {i + 1}" in excerpts[1]
                    and f"passed after {i + 1} seconds" in excerpts[2]
                )
            step = call(
                "save_task_step",
                **session,
                expected_revision=resume["revision"],
                state="success" if stage == 2 else "active",
                route=route,
                summary=f"checked {issue} {route}",
                next="verify next evidence role",
                evidence=refs,
            )
            assert step["revision"] == stage + 1
        print(issue, "learned" if i >= 2 else "training", "PASS")
    assert (data / "plan-feedback.sqlite3").exists()
