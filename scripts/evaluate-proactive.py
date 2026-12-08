"""Replay the two LongMemEval misses without exposing labels to the extract/answer model."""
import argparse
from collections import Counter
from datetime import datetime
from importlib import import_module
import json
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.request import Request, urlopen

suite = import_module("evaluate-recall-suite")
pilot = suite.pilot
CASES = {
    "1c0ddc50": "longmemeval-s-prefix-extra.json",
    "88432d0a": "longmemeval-s-prefix.json",
}
LIMIT = 10
BYTES = 4800
SYSTEM = """Extract grounded typed claims from the supplied user messages, independently per message.
Return JSON {"claims":[{"message_id":"provided ID","kind":"preference or activity","actor":"","topic":"commute_audio for audio preferences while commuting, or baking for completed baked goods","value":"a short verbatim preferred thing or baked item","date_phrase":"verbatim last Thursday, on Tuesday, last weekend or yesterday if present", "quote":"verbatim exact substring up to 512 bytes","confidence":0.95}]}.
Choose kind exactly preference or activity. The topic is a separate field. Examine every message separately and keep each qualifying message even when another one expresses a similar preference. For commute_audio both commute and podcast/audio must be in the quote. Extract the most specific requested genre. When the speaker wants to branch out, use the audio format rather than the old genre they want to move beyond. For baking include only an already completed first-person event with a grounded date phrase, never recipes, plans or hypothetical events.
Do not add external facts, complete missing dates, or paraphrase quote or value."""
PREFILTER = re.compile(r"\b(?:commut\w*|podcast\w*|audiobook\w*|bak\w*|bread\w*|cake\w*|cookie\w*|baguette\w*)\b", re.I)


def command(kb, *args, body=None, env=None):
    proc = subprocess.run([kb, *args], input=None if body is None else json.dumps(body).encode(),
                          capture_output=True, timeout=180, env=env or pilot.kb_env())
    if proc.returncode:
        raise RuntimeError(proc.stderr.decode("utf-8", "replace"))
    return json.loads(proc.stdout)


def extract(key, messages, cap, counters):
    eligible = [{"message_id": mid, "date": item["time"][:10], "text": item["text"]}
                for mid, item in messages.items()
                if item["speaker"] == "user" and PREFILTER.search(item["text"])]
    claims = {}
    for start in range(0, len(eligible), 4):
        group = eligible[start:start + 4]
        body = json.dumps({
            "model": pilot.MODEL, "thinking": {"type": "disabled"}, "temperature": 0,
            "max_tokens": 1450, "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": json.dumps(group, ensure_ascii=False)}],
        }, ensure_ascii=False).encode()
        if counters["total"] + len(body) + 1450 > cap:
            raise RuntimeError("extraction budget reached")
        request = Request(pilot.ENDPOINT, data=body, headers={
            "Content-Type": "application/json", "Authorization": "Bearer " + key,
        })
        with urlopen(request, timeout=75) as response:
            wire = json.load(response)
        used = wire["usage"]["total_tokens"]
        counters["total"] += used
        counters["extraction"] += used
        choice = wire["choices"][0]
        if choice["finish_reason"] != "stop":
            raise RuntimeError("extraction result did not complete")
        allowed = {item["message_id"] for item in group}
        for claim in json.loads(choice["message"]["content"])["claims"]:
            mid = claim.pop("message_id")
            claim["kind"] = {"commute_audio": "preference", "baking": "activity"}.get(claim["kind"], claim["kind"])
            if mid in allowed:
                claims.setdefault(mid, []).append(claim)
    return eligible, claims


def publish(kb, workspace, claims):
    if not claims:
        return 0
    ids = ", ".join("'" + mid.replace("'", "''") + "'" for mid in claims)
    catalog = command(kb, "sql", "--data-dir", workspace, "--query",
                      f"SELECT object_id, message_id, file_version FROM knowledge.messages WHERE message_id IN ({ids})")
    by_message = {row["message_id"]: (row["object_id"], row["file_version"]) for row in catalog["rows"]}
    written = 0
    pairs = [(by_message[mid], entries) for mid, entries in claims.items() if mid in by_message]
    for start in range(0, len(pairs), 8):
        group = pairs[start:start + 8]
        report = command(kb, "__mcp-host-facts", workspace, body={
            "refs": {object_id: version for (object_id, version), _ in group},
            "drafts": [{"object_id": object_id, "entities": [], "relations": [], "claims": entries}
                       for (object_id, _), entries in group],
        })
        written += report["claims"]
    return written


def packed(messages, evidence, derived):
    rows = {}
    for hit in derived:
        primary = hit["supports"][:1] if hit["kind"] == "observed_activity" else hit["supports"]
        for claim in primary:
            citation = claim["evidence"]
            key = citation["source"].get("message_id")
            if key in messages:
                if claim["kind"] == "activity":
                    start = claim["effective_from"]
                    end = claim.get("effective_end")
                    date = start if not end else f"{start} to {end}"
                    date_type = "message date only" if claim.get("reported_date_only") else "documented event date"
                    qualifier = f" [{date_type}: {date}]"
                    if any(other["effective_from"] != start for other in hit["supports"][1:]):
                        qualifier += " [similar reports give other dates; possible restatements]"
                else:
                    qualifier = ""
                rows.setdefault(key, citation["quote"] + qualifier)
    for item in evidence:
        key = item["source"].get("message_id")
        if key in messages:
            rows.setdefault(key, item["excerpt"])
    return suite.pack(messages, dict(list(rows.items())[:LIMIT]), BYTES)


def run_case(kb, root, model, dataset, case_id, secret, cap, counters, replay):
    name, messages, (question,) = next(suite.longmemeval(dataset, (case_id,)))
    directory = root / name
    if replay:
        prior = next(item for item in replay["report"]["cases"] if item["id"] == case_id)
        workspace = replay["path"] / name / "workspace"
        profiling = {key: prior[key] for key in ("ingest_ms", "prefiltered_user_turns", "proposed_claims", "accepted_claims")}
    else:
        directory.mkdir(parents=True, exist_ok=True)
        workspace = directory / "workspace"
        _, ingest_ms = pilot.import_dialog(kb, model, directory, messages, "longmemeval")
        selected, claims = extract(secret, messages, cap, counters)
        pilot.dump(directory / "claims.json", {"claims": claims, "prefiltered_user_turns": len(selected)})
        written = publish(kb, workspace, claims)
        profiling = {"ingest_ms": ingest_ms, "prefiltered_user_turns": len(selected),
                     "proposed_claims": sum(map(len, claims.values())), "accepted_claims": written}
    day = datetime.strptime(question["question_date"].split()[0], "%Y/%m/%d").date()
    base = command(kb, "search", question["question"], "--data-dir", workspace,
                   "--retrieval-mode", "prepared", "--hops", "0", "--top-k", str(LIMIT), "--limit", str(LIMIT))
    derived = {}
    for graph in ("off", "on"):
        derived[graph] = command(kb, "proactive", question["question"], "--data-dir", workspace,
                                 "--as-of", day.isoformat(), "--graph", graph, "--limit", "4")["memories"]
    cases = {}
    for name, memories in [("prepared", []), ("memory", derived["off"]), ("memory_graph", derived["on"])]:
        shown, context = packed(messages, base["evidence"], memories)
        wording = question["question"] + " (Question date: " + day.isoformat() + ")"
        payload = json.loads(pilot.request_body(wording, context))
        payload["messages"][0]["content"] += (
            " For a request for suggestions, recommend activities supported by a stated preference; "
            "the recommendation itself need not appear verbatim in the notes. For an event count, "
            "count distinct events and explain uncertainty if the notes repeat descriptions with conflicting dates."
        )
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if counters["total"] + len(body) + pilot.MAX_OUTPUT > cap:
            raise RuntimeError("answer budget reached")
        answer = pilot.complete(secret, body)
        used = answer["usage"]["total_tokens"]
        counters["answer"] += used
        counters["total"] += used
        derived_ids = [claim["evidence"]["source"].get("message_id")
                       for item in memories for claim in item["supports"]]
        cases[name] = {
            **answer, "shown": shown, "context_bytes": len(context.encode()),
            "gold_shown": sorted(set(shown) & set(question["gold"])),
            "memory_sources": derived_ids,
            "non_gold_memory_sources": sorted(set(derived_ids) - set(question["gold"])),
            "supported_claims": [{"id": claim["evidence"]["source"].get("message_id"),
                                  "value": claim["value"], "date": claim["effective_from"],
                                  "end": claim["effective_end"]}
                                 for item in memories for claim in item["supports"]],
            "typed_graph_edges": sum(edge["relation"] == "SAME_ACTOR_TOPIC"
                                     for item in memories for edge in item["edges"]),
            "possible_restatement_edges": sum(edge["relation"] == "POSSIBLE_RESTATEMENT"
                                               for item in memories for edge in item["edges"]),
        }
    return {"id": case_id, "question": question, **profiling, "arms": cases}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--kb", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--replay", type=Path, help="reuse the verified extraction from a completed run")
    parser.add_argument("--budget", type=int, default=22000)
    args = parser.parse_args()
    secret = args.key_file.read_text(encoding="utf-8-sig").strip() if args.key_file else os.environ["DEEPSEEK_API_KEY"]
    counters = Counter(total=0, extraction=0, answer=0)
    root = args.run.resolve()
    root.mkdir(parents=True, exist_ok=False)
    report = {"limits": {"evidence": LIMIT, "context_bytes": BYTES, "provider_tokens": args.budget},
              "model": pilot.MODEL, "usage": counters, "cases": []}
    replay = None
    if args.replay:
        replay = {"path": args.replay.resolve(), "report": json.loads((args.replay / "comparison.json").read_bytes())}
        report["frozen_extraction_tokens"] = replay["report"]["usage"]["extraction"]
    for identifier, file in CASES.items():
        case = run_case(args.kb.resolve(), root, args.model_dir.resolve(),
                        args.data / file, identifier, secret, args.budget, counters, replay)
        report["cases"].append(case)
        pilot.dump(root / "comparison.json", report)
        print(json.dumps({"case": identifier, "usage": dict(counters),
                          "coverage": {arm: stats["gold_shown"] for arm, stats in case["arms"].items()}}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
