"""Synthetic MCP host. Verify cross-session routing without depending on a vendor API."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from memory_scenario import mcp


def session(
    bridge, profile, question, terms, *, learn=False, allow=None, confidence=0.97
):
    with subprocess.Popen(
        [bridge, "--profile", profile],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf8",
    ) as child:

        def send(**message):
            child.stdin.write(json.dumps(dict(jsonrpc="2.0", **message)) + "\n")
            child.stdin.flush()

        try:
            send(
                id=1,
                method="initialize",
                params={
                    "protocolVersion": "2025-11-25",
                    "capabilities": {"sampling": {}},
                },
            )
            assert json.loads(child.stdout.readline())["id"] == 1
            send(method="notifications/initialized")
            request = {"question": question}
            if allow is not None:
                request["use_procedures"] = allow
            if not learn:
                request["task"] = "answer"
            method = "learn_procedure_from_task" if learn else "run_host_agent"
            send(
                id=2, method="tools/call", params={"name": method, "arguments": request}
            )
            for line in child.stdout:
                event = json.loads(line)
                if event.get("method") != "sampling/createMessage":
                    assert not event["result"].get("isError"), event
                    return event["result"]["structuredContent"]
                packet = json.loads(event["params"]["messages"][0]["content"]["text"])
                task = packet["task"]
                if task == "draft_claims":
                    output = {
                        "claims": [
                            {"id": term, "statement": term + " is confirmed."}
                            for term in terms
                        ]
                    }
                elif task == "review_claims":
                    reviews = []
                    for claim in packet["claims"]:
                        term = claim["id"]
                        quote = term + " is confirmed."
                        source = next(
                            (s for s in packet["sources"] if quote in s["excerpt"]),
                            None,
                        )
                        evidence = (
                            [{"source": source["source"], "quote": quote}]
                            if source
                            else []
                        )
                        reviews.append({"id": term, "evidence": evidence, "need": None})
                    output = {"reviews": reviews}
                elif task == "audit_claims":
                    output = {"supported_ids": [c["id"] for c in packet["claims"]]}
                elif task == "draft_procedure":
                    output = {
                        "title": "Reconcile two independent records",
                        "procedure": {
                            "trigger": "Reconcile " + " and ".join(terms),
                            "steps": [
                                "Find both original records.",
                                "Compare their applicable period.",
                            ],
                            "verify": "Check both current originals.",
                            "cues": terms,
                            "evidence_roles": terms,
                        },
                    }
                else:
                    assert task == "assess_procedure"
                    output = dict(
                        reusable=True,
                        observed=True,
                        read_only=True,
                        confidence=confidence,
                    )
                send(
                    id=event["id"],
                    result={
                        "role": "assistant",
                        "content": {"type": "text", "text": json.dumps(output)},
                    },
                )
            raise AssertionError("missing tool response")
        finally:
            child.terminate()


def exercise(kb, bridge, terms):
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        source = root / "source"
        source.mkdir()
        workspace = root / "workspace"
        profile = root / "profile.json"
        settings = dict(
            version=1,
            workspace_id="adaptive",
            scope_id="project",
            principal_id="writer",
            data_dir=str(workspace),
            kb_path=str(kb),
            whole_workspace=True,
            allow_excerpts=True,
            allow_memory=True,
            allow_write=True,
        )
        profile.write_text(json.dumps(settings), encoding="utf8")
        for term in terms:
            (source / (term + ".md")).write_text(
                term + " is confirmed.", encoding="utf8"
            )
        subprocess.run(
            [
                kb,
                "ingest",
                "--root",
                source,
                "--data-dir",
                workspace,
                "--embedding",
                "test",
            ],
            check=True,
            capture_output=True,
        )
        task = "Compare " + " with ".join(terms)
        low = session(bridge, profile, task, terms, learn=True, confidence=0.4)
        assert low["learning"]["status"] == "review_required", low
        assert not mcp(
            bridge, profile, "recall_memories", {"memory_kind": "procedure"}
        )["citations"]
        saved = session(bridge, profile, task, terms, learn=True)
        assert saved["learning"]["status"] == "learned", saved
        new_task = "Check " + " alongside ".join(reversed(terms))
        reused = session(bridge, profile, new_task, terms)
        assert reused["procedures_consulted"][0]["procedure"]["evidence_roles"] == terms
        assert (
            session(bridge, profile, new_task, terms, learn=True)["learning"]["status"]
            == "current"
        )
        assert not session(bridge, profile, new_task, terms, allow=False)[
            "procedures_consulted"
        ]
        assert not session(bridge, profile, terms[0] + " price", terms)[
            "procedures_consulted"
        ]
        (source / (terms[1] + ".md")).write_text("Withdrawn.", encoding="utf8")
        assert not session(bridge, profile, new_task, terms)["procedures_consulted"]
        print("PASS", terms, "review, learn, reuse, opt-out, unrelated, stale")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", type=Path, default=Path("target/debug/kb.exe"))
    parser.add_argument(
        "--bridge", type=Path, default=Path("target/debug/kb-agent-bridge.exe")
    )
    args = parser.parse_args()
    for terms in [
        ["inspections", "warranty"],
        ["shipment", "invoice"],
        ["rehearsal", "booking"],
    ]:
        exercise(args.kb.resolve(), args.bridge.resolve(), terms)
