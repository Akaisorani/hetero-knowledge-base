"""Run held-out workflow receipts against the real local bridge, with a single-note baseline."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from memory_scenario import mcp
from agent_capture import locked

REPO = Path(__file__).resolve().parents[3]


def events(bridge, profile, project, case, variant=None):
    host = case["host"]
    artifact, test = case["artifact"], case["test"]
    names = case["function"]
    args = {"split_last": "total, parts", "accept_once": "key, prior",
            "bucket": "tenant, key", "delay": "attempt, limit"}[names]
    source = project / artifact
    source.write_text(f"def {names}({args}):\n    {case['implementation']}\n", encoding="utf-8")
    (project / test).write_text(
        f"from {source.stem} import {names}\n\n"
        + "\n".join(f"def test_case_{i}():\n    assert {expr}\n"
                    for i, expr in enumerate(case["assertions"])),
        encoding="utf-8",
    )
    original = hashlib.sha256(source.read_bytes()).hexdigest()
    command = f"python -m pytest {test}"
    tool = "Bash" if host == "codex" else "bash"
    test_args = dict(tool_name=tool, tool_use_id="suite", tool_input={"command": command})

    def send(name, **fields):
        data = dict(cwd=str(project), session_id=case["project"], hook_event_name=name,
                    turn_id="workflow", **fields)
        if variant == "baseline":
            data.pop("turn_id")
        subprocess.run([str(bridge), "--agent-capture", host, str(profile)], check=True,
                       capture_output=True, input=json.dumps(data).encode(), timeout=20)

    goal = case["request"] if variant != "optout" else case["request"] + " 不要保存"
    send("UserPromptSubmit", event_id="request", prompt=goal)
    if variant == "early_test":
        send("PreToolUse", **test_args)
    if host == "codex":
        edit = dict(tool_name="apply_patch", tool_use_id="patch",
                    tool_response=f"Success. Updated the following files:\nA {artifact}")
    else:
        edit = dict(tool_name="write", event_id="patch", tool_use_id="patch",
                    tool_response={"isError": False, "content": [
                        {"type": "text", "text": f"<path>{source}</path>\n<type>file</type>\n<content>\nCreated file\n</content>"},
                    ]})
    if variant != "missing_edit":
        send("PostToolUse", **edit)
    if variant not in {"early_test", "unpaired"}:
        send("PreToolUse", **test_args)
    completed = subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", test],
                               cwd=project, capture_output=True, text=True, timeout=35, check=True)
    line = next(line for line in completed.stdout.splitlines() if "2 passed" in line)
    send("PostToolUse", event_id="suite-result", **test_args,
         tool_response={"exit_code": completed.returncode, "output": completed.stdout})
    if variant == "changed_after":
        source.write_text(source.read_text(encoding="utf-8") + "\n# changed after the test\n", encoding="utf-8")
    if variant == "second_failed":
        rerun = dict(test_args, tool_use_id="failed-suite")
        send("PreToolUse", **rerun)
        send("PostToolUse", **rerun, tool_response={"exit_code": 1, "output": "1 failed"})
    if variant == "queue":
        data = project.parent / "workspace"
        with locked(data / "writer.lock"):
            send("Stop", completed=True)
            with closing(sqlite3.connect(data / "agent-capture.sqlite3")) as outbox:
                assert outbox.execute("SELECT count(*) FROM agent_capture_pending").fetchone() == (1,)
        subprocess.run([str(bridge), "--agent-capture", "drain", str(profile)], check=True, timeout=20)
    else:
        send("Stop", completed=variant != "aborted")
    send("Stop", completed=variant != "aborted")
    return [case["request"], artifact, original, test, line, "suite", "patch"]


def scenario(bridge, parent, case, variant):
    root = parent / (case["project"] + "-" + variant)
    data = root / "workspace"
    data.mkdir(parents=True)
    (data / ".knowledge-workspace").write_bytes(b"hetero-knowledge-base/workspace-v1\n")
    project = root / "project"
    project.mkdir()
    profile = root / "capture.json"
    profile.write_text(json.dumps({
        "version": 1, "workspace_id": "heldout", "scope_id": case["project"],
        "principal_id": "synthetic-owner", "data_dir": str(data), "auto_capture_root": str(project),
        "allow_write": True, "allow_excerpts": True, "allow_memory": True,
    }), encoding="utf-8")
    required = events(bridge, profile, project, case, variant)
    with closing(sqlite3.connect(data / "agent-records.sqlite3")) as db:
        count, = db.execute("SELECT count(*) FROM memory_revisions WHERE kind='summary' AND state='active'").fetchone()
    if variant not in {"baseline", "linked", "queue"}:
        assert count == 0, (case["project"], variant, count)
        return None
    assert count == (variant != "baseline"), (case["project"], variant, count)
    # Each query runs in a fresh stdio client, under the same budget for both systems.
    answer = mcp(bridge, profile, "recall_memories", {"query": case["query"], "limit": 1})
    for hit in answer["citations"]:
        proof = mcp(bridge, profile, "get_evidence", {"object_id": hit["object_id"], "file_version": hit["file_version"]})
        text = proof["text"]
        if all(needle in text for needle in required):
            return True
    return False


def verify(bridge):
    cases = json.loads((REPO / "fixtures/task-capture/heldout.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="kb-task-holdout-") as temp:
        parent = Path(temp).resolve()
        baseline = sum(scenario(bridge, parent, case, "baseline") for case in cases)
        linked = sum(scenario(bridge, parent, case, "linked") for case in cases)
        negatives = ("early_test", "unpaired", "changed_after", "second_failed", "optout", "missing_edit")
        for variant in negatives:
            scenario(bridge, parent, cases[0], variant)
        scenario(bridge, parent, cases[1], "aborted")
        assert scenario(bridge, parent, cases[1], "queue")
    assert linked == len(cases), (linked, len(cases))
    return {"heldout_tasks": len(cases), "top_k": 1, "baseline_complete_citations": baseline,
            "task_summary_complete_citations": linked, "negative_summaries": 0, "negative_cases": len(negatives) + 1,
            "recovered_deferred_summary": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bridge", required=True, type=lambda path: Path(path).resolve())
    result = verify(parser.parse_args().bridge)
    print(json.dumps(result))
