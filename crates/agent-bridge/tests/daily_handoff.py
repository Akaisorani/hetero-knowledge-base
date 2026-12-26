"""Synthetic cross-day travel desk. Every MCP call starts a fresh process.

Use: python -B crates/agent-bridge/tests/daily_handoff.py BRIDGE KB
Days are simulated via changed source documents, not system clock changes.
Only inputs/ is indexed. Profiles, test cases and expected results stay outside.
"""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from memory_scenario import mcp


def exercise(bridge, kb, root):
    source, data = root / "inputs", root / "workspace"
    source.mkdir()
    profile = dict(version=1, workspace_id="travel", scope_id="personal",
                   principal_id="assistant-owner", data_dir=str(data), kb_path=str(kb),
                   whole_workspace=True, allow_excerpts=True, allow_memory=True, allow_write=True)

    def account(name, **change):
        path = root / (name + ".json")
        path.write_text(json.dumps(dict(profile, **change)), encoding="utf8")
        return path

    owner = account("owner")
    peer = account("peer", principal_id="other")
    readonly = account("readonly", allow_write=False)
    disabled = account("disabled", allow_memory=False)

    def index(**docs):
        for stem, text in docs.items():
            (source / (stem + ".md")).write_text(text, encoding="utf8")
        result = subprocess.check_output([kb, "ingest", "--root", source, "--data-dir", data,
                                          "--embedding", "test"], stderr=subprocess.PIPE, timeout=60)
        assert not json.loads(result)["scan"]["failed_paths"]
        sql = "SELECT filename,object_id,file_version FROM knowledge.current_objects WHERE kind='chunk'"
        rows = json.loads(subprocess.check_output([kb, "sql", "--query", sql, "--data-dir", data],
                                                  timeout=40))["rows"]
        return {Path(r.pop("filename")).stem: r for r in rows}

    refs = index(
        request="2026-03-02. Visit warehouse W7 for inventory check. Collect receipts after return.",
        approval="2026-03-02. Request TR-17 is pending supervisor approval. Do not book yet.",
        budget="2026-03-02. Domestic train allowance 600 CNY. Hotel allowance 450 CNY.",
        expense="2026-03-03. ER-19 taxi reimbursement pending receipt verification.",
        cancel="2026-03-04. ER-19 was withdrawn by the owner. Stop the reimbursement review.",
        hotel="2026-03-02. Provisional hotel booking at W7, reference RH-41.",
    )
    family = "travel-office"

    def resume(task, who=owner, expected=None):
        return mcp(bridge, who, "resume_task", dict(task_id=task, family=family), expected)

    def step(task, rev, doc, summary, state="active", next_action="Check approval.",
             route="verify", who=owner, expected=None, **extra):
        args = dict(task_id=task, family=family, expected_revision=rev, state=state,
                    summary=summary, next=next_action, evidence=[refs[doc]], route=route, **extra)
        return mcp(bridge, who, "save_task_step", args, expected)

    def listing(who=owner):
        return {r["task_id"]: r for r in mcp(bridge, who, "list_active_tasks", {})["tasks"]}

    def existing_guards():
        step("hotel", 0, "request", "Matched the requested visit.")
        step("hotel", 1, "hotel", "Reviewed booking RH-41.")
        assert resume("hotel", peer)["state"] == "new" and not listing(peer)
        resume("hotel", disabled, "permission_denied")
        step("hotel", 2, "hotel", "Cannot update", who=readonly, expected="permission_denied")
        step("hotel", 1, "hotel", "Duplicate callback", expected="revision_conflict")
        refs.update(index(hotel="2026-03-03. RH-41 changed to hotel RH-42."))
        r = resume("hotel")
        assert r["state"] == "recheck" and r["resume_at"] == 2 and len(r["steps"]) == 1
        assert "RH-41" not in str(r)
        step("hotel", 2, "hotel", "Verified RH-42.", "success", replace_from=2)

    def wait_and_resume():
        step("visit", 0, "request", "Verified trip request.")
        step("visit", 1, "approval", "TR-17 pending.", "blocked", "Await supervisor approval.")
        step("visit", 2, "approval", "Missing next.", "blocked", "", expected="invalid_arguments")
        listed = listing(readonly)["visit"]
        assert listed["state"] == "blocked" and listed["revision"] == 2 and "TR-17" not in str(listed)
        assert "visit" not in listing(peer)
        r = resume("visit", readonly)
        assert r["state"] == "blocked" and r["next"] == "Await supervisor approval."
        assert r["strategy"] is None and r["revision"] == 2
        old = refs["approval"]
        refs.update(index(approval="2026-03-03. TR-17 approved. File receipts by Friday."))
        r = resume("visit")
        assert r["state"] == "recheck" and r["resume_at"] == 2 and r["next"] is None
        assert "pending" not in str(r) and old["object_id"] not in str(r)
        step("visit", 2, "approval", "Ignored obsolete approval", expected="stale_evidence")
        step("visit", 2, "approval", "Approval checked.", next_action="Review receipts.", replace_from=2)
        step("visit", 2, "approval", "Late callback", "blocked", expected="revision_conflict")
        assert resume("visit")["next"] == "Review receipts."
        step("visit", 3, "budget", "Checked train limit.", "success")
        assert "visit" not in listing() and resume("visit")["next"] is None

    def correct_handoff():
        step("allowance", 0, "request", "Checked trip purpose.")
        step("allowance", 1, "budget", "Train allowance is 450.")
        step("allowance", 2, "budget", "Prepared exception form for a 500 train fare.")
        step("allowance", 3, "budget", "Invalid position", replace_from=0, expected="invalid_arguments")
        step("allowance", 3, "budget", "Train allowance is 600.", replace_from=2,
             next_action="Match original train receipt.")
        r = resume("allowance")
        assert r["revision"] == 4 and len(r["steps"]) == 2 and r["resume_at"] == 3
        assert [s["summary"] for s in r["steps"]] == ["Checked trip purpose.", "Train allowance is 600."]
        assert r["next"] == "Match original train receipt."
        step("allowance", 3, "budget", "Old handoff", replace_from=2, expected="revision_conflict")
        step("allowance", 4, "budget", "Verified train fare.", "success")
        step("allowance", 5, "budget", "Overwrite completed run", replace_from=2,
             expected="revision_conflict")

    def withdrawn():
        step("claim", 0, "expense", "Started reimbursement review.", next_action="Queue payment.")
        refs.update(index(expense="2026-03-04. ER-19 withdrawn; see withdrawal record."))
        step("claim", 1, "cancel", "Claim withdrawn.", "cancelled", who=readonly,
             expected="permission_denied")
        step("claim", 1, "cancel", "Claim withdrawn.", "cancelled")
        r = resume("claim")
        assert r["state"] == "cancelled" and r["next"] is None and "Queue payment" not in str(r)
        assert r["cancellation"]["evidence"] == [refs["cancel"]]
        assert "claim" not in listing()
        refs.update(index(cancel="2026-03-05. ER-19 withdrawal archived."))
        r = resume("claim")
        assert r["state"] == "cancelled" and not r["steps"] and r["strategy"] is None
        assert r["cancellation"] is None and "Claim withdrawn" not in str(r)
        step("claim", 2, "expense", "Resume cancelled claim", replace_from=1,
             expected="revision_conflict")
        assert mcp(bridge, owner, "forget_task", dict(task_id="claim", expected_revision=2))["removed"]
        assert resume("claim")["state"] == "new"

    def route_transfer():
        nonlocal family
        family = "receipts"
        for task in ("week1", "week2"):
            step(task, 0, "request", "Matched request.", route="lexical")
            step(task, 1, "budget", "Awaiting original.", "blocked", "Request original.", route="graph")
            step(task, 2, "budget", "Checked evidence.", "success")
        step("waiting", 0, "budget", "Waiting.", "blocked", "Request invoice.")
        assert resume("waiting")["strategy"] is None
        r = resume("fresh")
        assert r["strategy"]["routes"] == ["lexical", "verify"] and not r["steps"]
        assert r["strategy"]["requires_new_evidence"]
        step("waiting", 1, "cancel", "Cancelled by owner.", "cancelled")
        assert resume("fresh")["strategy"] is None

    cases = [existing_guards, wait_and_resume, correct_handoff, withdrawn, route_transfer]
    failed = []
    for case in cases:
        try:
            case()
            print("PASS", case.__name__, flush=True)
        except (AssertionError, KeyError, TypeError) as error:
            failed.append(case.__name__)
            print("FAIL", case.__name__, str(error)[:180], flush=True)
    print(f"{len(cases)-len(failed)}/{len(cases)} synthetic scenarios passed", flush=True)
    assert not failed, failed


if __name__ == "__main__":
    with TemporaryDirectory() as scratch:
        exercise(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(scratch))
