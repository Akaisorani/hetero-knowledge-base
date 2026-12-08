"""Verify claim repair, quote integrity, and procedure reuse over MCP."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from memory_scenario import mcp


SUPPORT = "Calibration tolerance is three millimeters."
LOOKUP = "Calibrated tolerance spindle FR17"


def hosting(bridge, profile, *, use_procedures, draft_from_host=False):
    with subprocess.Popen([str(bridge), "--profile", str(profile)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True, encoding="utf8") as child:
        def send(**message):
            child.stdin.write(json.dumps(dict(jsonrpc="2.0", **message)) + "\n")
            child.stdin.flush()

        try:
            send(id=1, method="initialize", params={"protocolVersion": "2025-11-25", "capabilities": {"sampling": {}}})
            assert json.loads(child.stdout.readline())["id"] == 1
            send(method="notifications/initialized")
            drafts = [{"id": "tolerance", "statement": SUPPORT},
                      {"id": "fabricated", "statement": "Calibration also guarantees zero wear."}]
            request = {"task": "answer", "question": LOOKUP}
            if use_procedures is not None:
                request["use_procedures"] = use_procedures
            if not draft_from_host:
                request["draft_claims"] = drafts
            send(id=2, method="tools/call", params={"name": "run_host_agent", "arguments": request})
            reviews = 0
            drafted = False
            for line in child.stdout:
                event = json.loads(line)
                if event.get("method") != "sampling/createMessage":
                    assert event["id"] == 2 and not event["result"].get("isError"), event
                    assert drafted == draft_from_host
                    return event["result"]["structuredContent"], reviews
                packet = json.loads(event["params"]["messages"][0]["content"]["text"])
                if packet["task"] == "draft_claims":
                    if use_procedures:
                        assert packet["procedure_hints"][0]["procedure"]["verify"] == "Read calibration.md."
                    drafted = True
                    output = {"claims": drafts}
                elif packet["task"] == "audit_claims":
                    output = {"supported_ids": [claim["id"] for claim in packet["claims"] if claim["id"] == "tolerance"]}
                elif reviews == 0 and not use_procedures:
                    assert packet["task"] == "review_claims"
                    reviews += 1
                    output = {"citations": [0]}
                else:
                    assert packet["task"] == "review_claims"
                    reviews += 1
                    output = {"reviews": []}
                    for draft in packet["claims"]:
                        source = next((item["source"] for item in packet["sources"]
                                       if SUPPORT in item["excerpt"]
                                       and draft["id"] not in item.get("rejected_for", [])), None)
                        output["reviews"].append({"id": draft["id"], "need": None, "evidence":
                            [] if source is None else [{"source": source, "quote": SUPPORT}]})
                send(id=event["id"], result={"role":"assistant","content":{"type":"text","text":json.dumps(output)}})
            raise AssertionError("host closed early")
        finally:
            child.terminate()


def exercise(bridge, kb):
    with tempfile.TemporaryDirectory(prefix="heterokb-grounding-") as temp:
        root = Path(temp)
        source, workspace = root / "source", root / "workspace"
        source.mkdir()
        fact = source / "calibration.md"
        fact.write_text(f"# {LOOKUP}\n\n{SUPPORT}\n", encoding="utf8")
        (source / "planning.md").write_text("The spindle is used for calibration. Its detailed tolerance is in the calibration record.", encoding="utf8")
        long_quote = "QUARTZ_REVIEW uses a sealed gauge."
        long_prefix = "Context line is unrelated. " * 31 + "\n\n"
        (source / "details.md").write_text(long_prefix + long_quote + "\n", encoding="utf8")
        subprocess.run([kb, "ingest", "--root", source, "--data-dir", workspace, "--embedding", "test"],
                       check=True, capture_output=True, timeout=30)
        profile = root / "profile.json"
        settings = dict(version=1, workspace_id="grounding", scope_id="project", principal_id="writer",
                        data_dir=str(workspace), kb_path=str(kb), whole_workspace=True, allow_excerpts=True,
                        allow_memory=True, allow_write=True)
        profile.write_text(json.dumps(settings), encoding="utf8")
        def tool(name, args, expected=None):
            return mcp(bridge, profile, name, args, expected)
        found = tool("search_knowledge", {"query": LOOKUP, "retrieval_mode": "prepared", "compile_context": True})
        evidence = next(row for row in found["context"]["citations"] if SUPPORT in row["excerpt"])
        ref = {k: evidence[k] for k in ("object_id", "file_version")}
        claim = {"id": "tolerance", "statement": SUPPORT}
        raw = tool("check_claim_citations", {
            "claims": [dict(claim, evidence=[dict(ref, quote=SUPPORT)])], "generation": found["generation"],
        })["claims"][0]
        assert raw["status"] == "quotes_verified" and raw["evidence"][0]["start_line"] == 3, raw
        long_hit = next(row for row in tool("search_knowledge", {"query":"QUARTZ_REVIEW","retrieval_mode":"lexical",
                        "graph":False})["citations"] if row["file_name"] == "details.md")
        long_ref = {key:long_hit[key] for key in ("object_id","file_version")}
        assert long_quote not in tool("get_evidence",long_ref)["excerpt"]
        long_verified = tool("check_claim_citations", {"claims":[{"id":"long","statement":long_quote,
                    "evidence":[dict(long_ref,quote=long_quote)]}]})["claims"][0]
        assert long_verified["status"] == "quotes_verified", long_verified
        quote = long_verified["evidence"][0]
        parsed = json.loads(subprocess.check_output([kb,"evidence","--data-dir",workspace,
                            "--object-id",long_ref["object_id"],"--file-version",str(long_ref["file_version"])]))
        assert quote["start_byte"] > 600,quote
        assert parsed["text"].encode()[quote["start_byte"]:quote["end_byte"]].decode() == long_quote,quote
        assert "text" not in quote and "excerpt" not in quote
        fake = tool("check_claim_citations", {
            "claims": [dict(claim, evidence=[dict(ref, quote="Zero wear.")], gap_query=LOOKUP)], "follow_up": True,
        })
        assert fake["claims"][0]["evidence"] == [] and fake["claims"][0]["status"] == "needs_evidence", fake
        assert fake["follow_up_searches"] == 1 and fake["claims"][0]["candidates"], fake
        stale_generation = dict(claim, evidence=[dict(ref, quote=SUPPORT)])
        tool("check_claim_citations", {"claims": [stale_generation], "generation": -1}, "scope_changed")
        first, reviewed = hosting(bridge, profile, use_procedures=False)
        assert 2 <= reviewed <= 3 and first["follow_up_searches"] > 0, first
        assert first["claims"][0]["status"] == "supported" and first["claims"][1]["status"] == "uncertain", first
        assert first["claims"][1]["evidence"] == []

        routine = {"trigger": LOOKUP, "steps": ["Search the calibrated spindle report.",
                    "Copy the exact measured tolerance after verifying the revision."], "verify": "Read calibration.md."}
        proposal = tool("prepare_agent_task", {"task": "procedure", "question": "Propose a reusable audit.", "evidence": [ref]})
        assert proposal["task"] == "procedure" and SUPPORT in proposal["evidence"][0]["excerpt"]
        assert tool("recall_memories", {"memory_kind": "procedure"})["citations"] == []
        change = dict(kind="memory.put", memory_kind="procedure", record_id="spindle-audit",
                      expected_revision=0, idempotency_key="create-spindle-audit", title="Spindle tolerance audit",
                      visibility="project", procedure=routine, evidence=[ref])
        tool("apply_knowledge_change", dict(change, evidence=[]), "invalid_arguments")
        saved = tool("apply_knowledge_change", change)
        duplicate = tool("apply_knowledge_change", change)
        assert saved["revision"] == 1 and saved["job_id"] == duplicate["job_id"], saved
        memory = {"object_id": saved["object_id"], "file_version": 1}
        assert tool("get_evidence", memory)["procedure"] == routine
        assert tool("recall_memories", {"memory_kind": "verification"})["citations"] == []
        as_proof = tool("check_claim_citations", {"claims": [dict(claim, evidence=[dict(memory, quote="Read calibration.md.")])]})
        assert as_proof["claims"][0]["status"] == "needs_evidence", as_proof
        profile.write_text(json.dumps(dict(settings, principal_id="new-device", allow_write=False)), encoding="utf8")
        reused, reviewed = hosting(bridge, profile, use_procedures=True, draft_from_host=True)
        assert reused["procedures_consulted"][0]["object_id"] == saved["object_id"], reused
        assert reused["claims"][0]["status"] == "supported" and reused["claims"][1]["status"] == "uncertain", reused
        assert reused["follow_up_searches"] < first["follow_up_searches"], (first, reused)
        plain, _ = hosting(bridge, profile, use_procedures=None)
        assert plain["procedures_consulted"] == [], plain
        profile.write_text(json.dumps(dict(settings, scope_id="unrelated")), encoding="utf8")
        assert tool("recall_memories", {"memory_kind": "procedure"})["citations"] == []
        profile.write_text(json.dumps(dict(settings, allow_excerpts=False, allow_memory=False)), encoding="utf8")
        tool("check_claim_citations", {"claims":[claim]}, "permission_denied")
        profile.write_text(json.dumps(settings), encoding="utf8")
        fact.write_text(f"# {LOOKUP}\n\nCalibration tolerance is four millimeters.\n", encoding="utf8")
        assert tool("recall_memories", {"memory_kind": "procedure"})["citations"] == []
        assert tool("check_claim_citations", {"claims":[stale_generation]})["claims"][0]["status"] == "needs_evidence"
        print(json.dumps(dict(status="PASS", targeted_searches=first["follow_up_searches"],
                              searches_after_procedure=reused["follow_up_searches"], procedure_reused=True,
                              plain_question_without_procedure=True, read_scope=True,
                              stale_proof_rejected=True, wrong_quote_rejected=True)))


def adaptive(bridge, kb):
    good = "Production acceptance requires the cavity to be sealed."
    wrong = "Training acceptance requires the cavity to be painted."
    key = "GASKET_AUDIT_SENTINEL"
    with tempfile.TemporaryDirectory(prefix="heterokb-adaptive-") as temp:
        root = Path(temp)
        source, workspace = root / "source", root / "workspace"
        source.mkdir()
        (source / "training.md").write_text("# Cavity training acceptance TRAINING_POLICY_SENTINEL\n\n" + wrong, encoding="utf8")
        (source / "record.md").write_text(f"# {key}\n\n{good}", encoding="utf8")
        for i in range(12):
            (source / f"course-{i}.md").write_text(
                f"Cavity training acceptance exercise {i} uses training materials.", encoding="utf8")
        subprocess.run([kb, "ingest", "--root", source, "--data-dir", workspace, "--embedding", "test"],
                       check=True, capture_output=True, timeout=30)
        profile = root / "profile.json"
        profile.write_text(json.dumps(dict(version=1, workspace_id="adaptive", scope_id="project",
                           principal_id="user", data_dir=str(workspace), kb_path=str(kb),
                           whole_workspace=True, allow_excerpts=True)), encoding="utf8")
        with subprocess.Popen([bridge, "--profile", profile], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True, encoding="utf8") as child:
            def send(**message):
                child.stdin.write(json.dumps(dict(jsonrpc="2.0", **message)) + "\n")
                child.stdin.flush()
            try:
                send(id=1, method="initialize", params={"protocolVersion":"2025-11-25", "capabilities":{"sampling":{}}})
                assert json.loads(child.stdout.readline())["id"] == 1
                send(method="notifications/initialized")
                send(id=2, method="tools/call", params={"name":"run_host_agent", "arguments":{
                    "task":"answer", "question":"Cavity training acceptance and its production counterpart",
                    "draft_claims":[{"id":"acceptance","statement":"TRAINING_POLICY_SENTINEL"}],
                }})
                reviews = 0
                for line in child.stdout:
                    event = json.loads(line)
                    if event.get("method") != "sampling/createMessage":
                        assert not event["result"].get("isError"), event
                        result = event["result"]["structuredContent"]
                        trace = result["retrieval_diagnostics"][0]
                        assert reviews == 3 and result["status"] == "answered", result
                        assert result["claims"][0]["evidence"][0]["quote"] == good, result
                        assert [a["direction"] for a in trace["attempts"]] == ["lexical","contextual"], trace
                        assert trace["attempts"][0]["trigger"] == "semantic_rejection" and trace["rejected_sources"] == 1, trace
                        print(json.dumps({"status":"PASS", "alternate_route":True, "repeat_rejected_source":False,
                                          "attempts":trace["attempts"]}))
                        return
                    packet = json.loads(event["params"]["messages"][0]["content"]["text"])
                    if packet["task"] == "audit_claims":
                        actual = packet["claims"][0]["evidence"][0]["quote"]
                        output = {"supported_ids":["acceptance"] if actual == good else []}
                    else:
                        assert packet["task"] == "review_claims", packet
                        reviews += 1
                        row = {"id":"acceptance", "evidence":[], "need":None}
                        if reviews == 1:
                            item = next(s for s in packet["sources"] if wrong in s["excerpt"])
                            row["evidence"] = [{"source":item["source"],"quote":wrong}]
                        else:
                            assert all(wrong not in s["excerpt"] for s in packet["sources"]), packet
                            if reviews == 2:
                                row.update(need=key, direction="lexical")
                            else:
                                item = next(s for s in packet["sources"] if good in s["excerpt"])
                                row["evidence"] = [{"source":item["source"],"quote":good}]
                        # Ask to re-use a failed route. The Agent must pivot to contextual.
                        if reviews == 1:
                            row.update(direction="lexical")
                        output = {"reviews":[row]}
                    send(id=event["id"], result={"role":"assistant","content":{"type":"text","text":json.dumps(output)}})
            finally:
                child.terminate()
        raise AssertionError("host closed before recovery")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", type=Path, required=True)
    parser.add_argument("--bridge", type=Path, required=True)
    args = parser.parse_args()
    exercise(args.bridge.resolve(strict=True), args.kb.resolve(strict=True))
    adaptive(args.bridge.resolve(strict=True), args.kb.resolve(strict=True))
