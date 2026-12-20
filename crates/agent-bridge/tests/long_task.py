"""Cross-process MCP checkpoints, revocation and transfer to a new task."""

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
    data, profile, tasks = setup(root, kb)
    profile.update(allow_write=True)
    file = root / "profile.json"
    other = root / "other.json"
    file.write_text(json.dumps(profile))
    base = tasks[3][1]

    def refresh():
        subprocess.run(
            [
                kb,
                "ingest",
                "--root",
                root / "source",
                "--data-dir",
                data,
                "--embedding",
                "test",
            ],
            check=True,
            capture_output=True,
        )
        rows = json.loads(
            subprocess.check_output(
                [
                    kb,
                    "sql",
                    "--query",
                    "SELECT object_id,file_version FROM knowledge.current_objects WHERE filename='decision.md' AND kind='chunk'",
                    "--data-dir",
                    data,
                ]
            )
        )["rows"]
        return rows[0]

    decision = root / "source" / "decision.md"
    decision.write_text("Synthetic Orion owner June")
    ref = refresh()
    family = "incident-followup"

    def start(id):
        return dict(task_id=id, family=family)

    def resume(id, source=file):
        return mcp(bridge, source, "resume_task", start(id))

    def step(id, rev, route, proof, state="active", expected=None, **extras):
        args = dict(
            start(id),
            route=route,
            expected_revision=rev,
            summary=f"checked-{rev}",
            next="check current owner",
            state=state,
            evidence=[proof],
            **extras,
        )
        return mcp(bridge, file, "save_task_step", args, expected)

    routes = ["lexical", "graph", "verify"]
    for task in ["alpha", "beta"]:
        assert resume(task)["strategy"] is None
        for n, route in enumerate(routes):
            result = step(
                task,
                n,
                route,
                base if n == 0 else ref,
                "success" if n == 2 else "active",
            )
            assert result["revision"] == n + 1
        assert resume(task)["state"] == "success"
    assert resume("gamma")["strategy"]["routes"] == routes
    for key, value in [("principal_id", "peer"), ("scope_id", "other")]:
        other.write_text(json.dumps(dict(profile, **{key: value})))
        assert (
            resume("alpha", other)["state"] == "new"
            and resume("gamma", other)["strategy"] is None
        )
    other.write_text(json.dumps(dict(profile, allow_write=False)))
    mcp(bridge, other, "save_task_step", {}, "permission_denied")
    step("gamma", 0, "lexical", base)
    step("gamma", 0, "lexical", base, expected="revision_conflict")
    step("gamma", 1, "graph", ref)
    assert [
        r["task_id"] for r in mcp(bridge, file, "list_active_tasks", {})["tasks"]
    ] == ["gamma"]
    assert mcp(bridge, other, "list_active_tasks", {})["tasks"][0]["task_id"] == "gamma"
    step("guard", 0, "lexical", base, state="failed")
    assert resume("delta")["strategy"] is None
    assert mcp(bridge, file, "forget_task", dict(task_id="guard", expected_revision=1))[
        "removed"
    ]
    assert resume("delta")["strategy"]["routes"] == routes
    assert resume("gamma")["steps"][1]["next"] == "check current owner"
    decision.write_text("Synthetic Orion owner May")
    saved = resume("gamma")
    assert (
        saved["state"] == "recheck"
        and len(saved["steps"]) == 1
        and saved["resume_at"] == 2
    )
    assert resume("new")["strategy"] is None
    step("gamma", 2, "verify", base, expected="stale_evidence")
    current = refresh()
    step("gamma", 2, "hybrid", current, replace_from=2)
    assert resume("gamma")["revision"] == 3
    for seq in range(3, 19):
        step("gamma", seq, "verify", current, "success" if seq == 18 else "active")
    assert len(resume("gamma")["steps"]) == 18
    print(
        "PASS independent sessions, repeated strategies, CAS, 18-step recovery, changed evidence, identity and scope"
    )
