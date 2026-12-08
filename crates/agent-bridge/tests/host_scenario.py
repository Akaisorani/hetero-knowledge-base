"""Native query fixture shared by the real host loops."""
import json
import subprocess

QUOTE = "The synthetic frosted spindle test passed."


def setup(root, kb):
    docs = root / "source"
    docs.mkdir()
    (docs / "result.md").write_text(QUOTE, encoding="utf8")
    data = root / "workspace"
    subprocess.run([str(kb), "ingest", "--root", str(docs), "--data-dir", str(data),
                    "--embedding", "test"], cwd=root, capture_output=True, check=True, timeout=40)
    profile = dict(version=1, workspace_id="demo", scope_id="project", principal_id="reviewer",
                   data_dir=str(data), kb_path=str(kb), whole_workspace=True, allow_excerpts=True,
                   allow_sql=True, allow_memory=True)
    report = subprocess.check_output([str(kb), "search", QUOTE, "--data-dir", str(data),
                                      "--baseline", "--top-k", "1", "--limit", "1"], cwd=root, timeout=30)
    evidence = json.loads(report)["evidence"][0]
    reference = {"object_id":evidence["object_id"], "file_version":evidence["source"]["version"]}
    statements = [
        ("search_knowledge", {"query": QUOTE, "limit": 3}),
        ("prepare_agent_task", {"task": "query", "question": "Show the frosted spindle evidence."}),
        ("query_sql", {"sql": "SELECT object_id, file_version, excerpt FROM knowledge.current_objects "
                              "WHERE kind = 'chunk' AND excerpt LIKE $1 LIMIT 10",
                       "params": ["%frosted spindle%"]}),
        ("get_evidence", reference),
        ("prepare_agent_task", {"task":"summarize","question":"Summarize the selected test.",
                                "evidence":[reference]}),
        ("prepare_agent_task", {"task":"intake","question":"Suggest the source type.",
                                "evidence":[reference]}),
        ("prepare_agent_task", {"task":"build","question":"Propose facts from the selected test.",
                                "evidence":[reference]}),
    ]
    return data, profile, statements


def validate(results, keys):
    first, task, sql, readback, *packets = (results.get(key, "") for key in keys)
    assert QUOTE in first, results
    assert all(v in task for v in ("model_route", "host", "catalog", "guide")), results
    assert all(v in sql for v in ("object_id", "file_version", QUOTE)), results
    assert QUOTE in readback and "file_version" in readback, results
    assert len(packets) == 3 and all(QUOTE in packet and kind in packet and "ready_for_host_model" in packet
                                    for kind, packet in zip(("summarize","intake","build"),packets)), results
