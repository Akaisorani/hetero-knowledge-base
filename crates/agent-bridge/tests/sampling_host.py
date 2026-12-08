"""Loopback MCP Sampling client and evidence-validated host fact publication."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from host_scenario import QUOTE, setup
from memory_scenario import mcp


def exercise(bridge, kb):
    with tempfile.TemporaryDirectory(prefix="heterokb-sampling-") as temp:
        root = Path(temp)
        data, settings, tasks = setup(root, kb)
        anchor = "violet spindle configuration kickoff"
        graph_answer = "Calibration tolerance is three millimeters."
        def message(key, content, minute=None, author="test-user"):
            row = {"message_id": key, "role": "member", "author_id": author, "content": content}
            if minute is not None:
                row["created_at"] = f"2026-12-03T12:{minute:02}:00Z"
            return row
        (root / "source" / "dialog.json").write_text(json.dumps({
            "conversations": [
                {"conv_id": "topic", "messages": [message("root", anchor, 1), message("answer", graph_answer, 2)]},
                {"conv_id": "decoys", "messages": [
                    message(f"decoy-{index}", f"Unrelated planning note {anchor} duplicate {index}.")
                    for index in range(16)
                ]},
                {"conv_id": "screenplay", "messages": [
                    message("film", "I finished my first Orchid screenplay this morning.", 5, "Ada"),
                    message("topic", "What's it about?", 6, "Maya"),
                    message("genre", "A mix of mystery and romance.", 7, "Ada"),
                ]},
            ],
        }), encoding="utf8")
        subprocess.run([str(kb), "ingest", "--root", str(root / "source"), "--data-dir",
                        str(data), "--embedding", "test"], cwd=root, capture_output=True, check=True, timeout=40)
        profile = root / "scope.json"
        profile.write_text(json.dumps(settings), encoding="utf8")
        with subprocess.Popen([str(bridge), "--profile", str(profile)], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True, encoding="utf8") as child:
            def send(**message):
                child.stdin.write(json.dumps(dict(jsonrpc="2.0", **message)) + "\n")
                child.stdin.flush()

            def receive():
                return json.loads(child.stdout.readline())

            try:
                send(id=1, method="initialize", params={"protocolVersion":"2025-11-25","capabilities":{"sampling":{}}})
                assert receive()["id"] == 1
                send(method="notifications/initialized")
                send(id=2, method="tools/list")
                tools = {v["name"] for v in receive()["result"]["tools"]}
                assert "run_host_agent" in tools and "query_knowledge" not in tools
                send(id=3, method="tools/call", params={"name":"run_host_agent","arguments":tasks[1][1]})
                for answer in ("not a structured draft", json.dumps(tasks[2][1])):
                    msg = receive()
                    assert msg["method"] == "sampling/createMessage" and len(msg["params"]["messages"]) == 1
                    send(id=msg["id"], result={"role":"assistant","content":{"type":"text","text":answer},
                                               "model":"fixture","stopReason":"endTurn"})
                result = receive()["result"]["structuredContent"]
                assert result["model_route"] == "host" and result["rows"][0]["excerpt"] == QUOTE
                send(id=4, method="tools/call", params={"name":"run_host_agent","arguments":tasks[4][1]})
                msg = receive()
                assert msg["method"] == "sampling/createMessage" and QUOTE in json.dumps(msg)
                send(id=msg["id"], error={"code":-1,"message":"User declined"})
                declined = receive()["result"]
                assert declined["isError"] and declined["content"][0]["text"] == "host_model_declined"
                send(id=5, method="tools/call", params={"name":"run_host_agent","arguments":tasks[1][1]})
                sampled = receive()
                assert sampled["method"] == "sampling/createMessage"
                send(method="notifications/cancelled", params={"requestId":5})
                send(id=6, method="ping")
                assert receive()["id"] == 6, "cancelled sampling returned a tool result"
                send(id=7, method="tools/call", params={"name":"run_host_agent",
                     "arguments":{"task":"rerank","question":anchor}})
                request = receive()
                assert request["method"] == "sampling/createMessage"
                packet = json.loads(request["params"]["messages"][0]["content"]["text"])
                assert packet["task"] == "rerank" and packet["can_follow_up"]
                focus = next(row["candidate"] for row in packet["candidates"] if row["excerpt"] == anchor)
                assert not any(row["excerpt"] == graph_answer for row in packet["candidates"])
                send(id=request["id"], result={"role":"assistant","content":{"type":"text","text":json.dumps({
                    "keep": [focus], "follow_up": {"candidate":focus,"query":"calibration tolerance"},
                })}})
                request = receive()
                assert request["method"] == "sampling/createMessage"
                packet = json.loads(request["params"]["messages"][0]["content"]["text"])
                assert not packet["can_follow_up"]
                selected = next((row["candidate"] for row in packet["candidates"] if row["excerpt"] == graph_answer), None)
                assert selected is not None, packet
                send(id=request["id"], result={"role":"assistant","content":{"type":"text","text":json.dumps({
                    "keep": [selected], "follow_up": None,
                })}})
                ranked = receive()["result"]["structuredContent"]
                assert ranked["follow_up_used"] and len(ranked["citations"]) == 1
                assert ranked["citations"][0]["message_id"] == "answer"
                send(id=8, method="tools/call", params={"name":"run_host_agent",
                     "arguments":{"task":"rerank","question":anchor}})
                request = receive()
                send(id=request["id"], result={"role":"assistant","content":{
                    "type":"text","text":'{"keep":[9999],"follow_up":null}',
                }})
                invalid = receive()["result"]
                assert invalid["isError"] and invalid["content"][0]["text"] == "invalid_model_output"
                send(id=9, method="tools/call", params={"name": "run_host_agent", "arguments": {
                    "task": "rerank", "retrieval_mode": "prepared", "question": "What genre is Ada's Orchid screenplay?",
                }})
                request = receive()
                packet = json.loads(request["params"]["messages"][0]["content"]["text"])
                candidate = next(row for row in packet["candidates"]
                                 if row["excerpt"] == "A mix of mystery and romance.")
                assert candidate["preparation"]["kind"] == "topic_reply"
                assert len(candidate["preparation"]["summary_quotes"]) == 3
                send(id=request["id"], result={"role":"assistant","content":{
                    "type":"text","text":json.dumps({"keep":[candidate["candidate"]],"follow_up":None}),
                }})
                prepared = receive()["result"]["structuredContent"]
                assert prepared["citations"][0]["message_id"] == "genre"
            finally:
                child.terminate()
        mcp(bridge,profile,"run_host_agent",tasks[1][1], "host_model_unavailable")
        evidence = tasks[3][1]
        drafts = [dict(object_id=evidence["object_id"], entities=[
            dict(name="frosted spindle", kind="component", quote=QUOTE, confidence=0.9)], relations=[])]
        args = dict(evidence=[evidence], drafts=drafts)
        mcp(bridge,profile,"publish_host_facts",args, "permission_denied")
        profile.write_text(json.dumps(dict(settings,allow_write=True,allow_host_facts=True)), encoding="utf8")
        fabricated = [dict(drafts[0],entities=[dict(drafts[0]["entities"][0],quote="Invented frosted spindle quote.")])]
        mcp(bridge,profile,"publish_host_facts",dict(args,drafts=fabricated), "query_failed")
        assert mcp(bridge,profile,"publish_host_facts",args)["entities"] == 1
        assert mcp(bridge,profile,"publish_host_facts",args)["entities"] == 0
        facts = mcp(bridge,profile,"query_sql",{
            "sql":"SELECT name, model FROM knowledge.entities WHERE name=$1 LIMIT 10",
            "params":["frosted spindle"]})["rows"]
        assert facts == [{"name":"frosted spindle","model":"host-model"}], facts
        print("PASS sampling, bounded guided rerank and follow-up, refusal, and validated fact publication.")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--bridge",type=Path,required=True)
    p.add_argument("--kb",type=Path,required=True)
    options = p.parse_args()
    exercise(options.bridge.resolve(strict=True),options.kb.resolve(strict=True))
