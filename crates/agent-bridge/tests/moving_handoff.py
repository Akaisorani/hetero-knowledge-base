"""Household move, four simulated weeks. Only temporary inputs are indexed."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from memory_scenario import mcp


def scenario(bridge, kb, root):
    src, db = root / "inputs", root / "workspace"
    src.mkdir()
    profile = root / "profile.json"
    profile.write_text(json.dumps(dict(
        version=1, workspace_id="home", scope_id="move", principal_id="tenant",
        data_dir=str(db), kb_path=str(kb), whole_workspace=True,
        allow_excerpts=True, allow_memory=True, allow_write=True,
    )), encoding="utf8")

    def publish(**records):
        for key, text in records.items():
            (src / f"{key}.md").write_text(text, encoding="utf8")
        data = subprocess.check_output([kb, "ingest", "--root", src, "--data-dir", db,
                                        "--embedding", "test"], stderr=subprocess.PIPE, timeout=60)
        assert not json.loads(data)["scan"]["failed_paths"]
        sql = "SELECT filename,object_id,file_version FROM knowledge.current_objects WHERE kind='chunk'"
        rows = json.loads(subprocess.check_output([kb, "sql", "--query", sql, "--data-dir", db],
                                                  timeout=40))["rows"]
        return {Path(row.pop("filename")).stem: row for row in rows}

    refs = publish(
        lease="Week 1: Apartment lease signed. Ask property office for loading bay access.",
        gate="Week 2: Reserve the freight elevator at Gate 5 on Monday.",
        water="Week 1: Water service. Online application, identity review, confirmation.",
        power="Week 1: Power service. Online application, identity review, confirmation.",
        gas="Week 2: Gas service. Apply online and request identity review.",
        fiber="Week 3: Broadband requires an in-person inspection first. Use the appointment register.",
        district="Week 4: District heating now requires an on-site review before confirmation.",
        solar="Week 4: Solar service now requires an on-site review before confirmation.",
    )

    def call(task, name, **args):
        family = "movers" if task == "truck" else "utilities"
        return mcp(bridge, profile, name, dict(task_id=task, family=family, **args))

    def step(task, rev, doc, route, summary, next_action="", state="active", **kw):
        call(task, "save_task_step", expected_revision=rev, route=route, summary=summary,
             next=next_action, state=state, evidence=[refs[doc]], **kw)

    checks = {}
    old_action = "Send the truck to Gate 5 on Monday."
    step("truck", 0, "lease", "lexical", "Lease signed.", old_action)
    step("truck", 1, "gate", "verify", "Reserved Gate 5.", "Check access card.")
    refs.update(publish(gate="Week 3: Gate 5 closed. Monday slot void. Gate 7 Thursday assigned."))
    prior = call("truck", "resume_task")
    assert prior["state"] == "recheck" and prior["resume_at"] == 2
    checks["no_stale_instruction"] = old_action not in str(prior)
    step("truck", 2, "gate", "verify", "Gate 7 confirmed.", "Confirm Thursday access.", replace_from=2)
    updated = call("truck", "resume_task")
    checks["one_current_instruction"] = (old_action not in str(updated)
                                         and updated["next"] == "Confirm Thursday access."
                                         and updated["steps"][-1]["next"] == updated["next"])
    for task in ("water", "power"):
        step(task, 0, task, "lexical", "Application identified.", "Review identity.")
        step(task, 1, task, "verify", "Requirements checked.", "Confirm status.")
        step(task, 2, task, "hybrid", "Confirmation reviewed.", state="success")
    checks["closed_handoff"] = all(not row["next"] for row in call("water", "resume_task")["steps"])
    step("gas", 0, "gas", "lexical", "Located gas application.", "Review gas requirements.")
    strategy = call("gas", "resume_task")["strategy"]
    checks["matching_prefix"] = (strategy and strategy["routes"] == ["lexical", "verify", "hybrid"]
                                 and strategy.get("remaining_routes") == ["verify", "hybrid"])
    step("fiber", 0, "fiber", "sql", "Appointment required.", "Check inspection slot.")
    checks["divergent_prefix"] = call("fiber", "resume_task")["strategy"] is None
    refs.update(publish(power="Week 4: Local network upgrade. All changes require an inspection."))
    checks["invalidated_training"] = call("gas", "resume_task")["strategy"] is None
    refs.update(publish(power="Week 4: Local network upgrade complete. Online changes accepted."))
    step("power-new", 0, "power", "lexical", "Application identified.", "Review identity.")
    step("power-new", 1, "power", "verify", "Requirements checked.", "Confirm status.")
    step("power-new", 2, "power", "hybrid", "Confirmation reviewed.", state="success")
    assert call("gas", "resume_task")["strategy"]["remaining_routes"] == ["verify", "hybrid"]
    for task in ("district", "solar"):
        step(task, 0, task, "lexical", "Located application.", "Review inspection.")
        step(task, 1, task, "sql", "Checked appointment.", "Confirm inspection.")
        step(task, 2, task, "verify", "Inspection verified.", state="success")
        suggested = call("gas", "resume_task")["strategy"]
        if task == "district":
            checks["conflicting_recent_path"] = suggested is None
        else:
            checks["confirmed_new_path"] = suggested and suggested["remaining_routes"] == ["sql", "verify"]
    failed = [name for name, ok in checks.items() if not ok]
    print(f"{len(checks)-len(failed)}/{len(checks)} moving checks passed; failures {failed}", flush=True)
    assert not failed


if __name__ == "__main__":
    with TemporaryDirectory() as scratch:
        scenario(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(scratch))
