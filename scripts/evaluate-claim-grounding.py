"""Exercise the real MCP claim reviewer with a bounded DeepSeek Sampling client."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
import json
from pathlib import Path
import re
from shutil import copytree
import subprocess


workflow = import_module("evaluate-dev-workflow")
pilot = workflow.pilot
FIXTURE = Path("fixtures/claim-grounding-holdout")


def mq(proc, **message):
    proc.stdin.write(json.dumps(dict(jsonrpc="2.0", **message), ensure_ascii=False) + "\n")
    proc.stdin.flush()


def review(kb, profile, case, key, usage, cap, *, tool="run_host_agent", arguments=None):
    samples = []
    command = [kb] if Path(kb).stem == "kb-agent-bridge" else [kb, "mcp"]
    with subprocess.Popen([*command, "--profile", profile], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True, encoding="utf8", env=pilot.kb_env()) as proc:
        try:
            mq(proc, method="initialize", id=1, params={
                "capabilities": {"sampling": {}}, "protocolVersion": "2025-11-25",
            })
            assert json.loads(proc.stdout.readline())["id"] == 1
            mq(proc, method="notifications/initialized")
            mq(proc, method="tools/call", id=2, params={
                "name": tool, "arguments": arguments if arguments is not None else {
                    "task": "answer", "question": case["question"], "use_procedures": False,
                    "draft_claims": [{k: item[k] for k in ("id", "statement")} for item in case["items"]],
                },
            })
            for line in proc.stdout:
                frame = json.loads(line)
                if frame.get("method") != "sampling/createMessage":
                    assert frame["id"] == 2 and not frame["result"].get("isError"), frame
                    return frame["result"]["structuredContent"], samples
                sample = frame["params"]
                packet = sample["messages"][0]["content"]["text"]
                body = json.loads(pilot.request_body("", ""))
                body["max_tokens"] = sample["maxTokens"]
                body["messages"] = [
                    {"role": "system", "content": sample["systemPrompt"]},
                    {"role": "user", "content": packet},
                ]
                payload = json.dumps(body, ensure_ascii=False).encode()
                if usage[0] + len(payload) + body["max_tokens"] > cap:
                    raise RuntimeError("token cap reached before next Sampling request")
                response = pilot.complete(key, payload)
                usage[0] += response["usage"]["total_tokens"]
                samples.append(dict(packet=json.loads(packet), response=response))
                mq(proc, id=frame["id"], result={"role": "assistant",
                   "content": {"type": "text", "text": response["answer"]},
                   "model": response["model"], "stopReason": "endTurn"})
            raise RuntimeError("Sampling endpoint closed without an answer")
        finally:
            proc.terminate()


def judge(item, answer):
    def support(slot):
        for proof in answer["evidence"]:
            name = proof.get("message_id") or proof.get("file_name")
            quote = proof["quote"]
            if name and name.endswith(".sql"):
                quote = " ".join(quote.split())
            if any(name == file and re.search(pattern, quote, re.I) for file, pattern in slot):
                return True
        return False
    found = [support(slot) for slot in item["proof"]]
    success = ((answer["status"] == "supported" and all(found)) if found
               else answer["status"] == "uncertain" and not answer["evidence"])
    return dict(pass_=success, slots=found, expected_supported=bool(item["proof"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", type=Path, required=True)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--budget", type=int, default=30_000)
    parser.add_argument("--holdout", type=Path, default=FIXTURE / "cases.json")
    parser.add_argument("--no-replay", action="store_true")
    a = parser.parse_args()
    work, kb, model = (path.resolve() for path in (a.work, a.kb, a.model_dir))
    work.mkdir(parents=True)
    key = a.key_file.read_text(encoding="utf-8-sig").strip()
    old = {case["id"]: case for path in ("cases.json", "final-check.json")
           for case in json.loads((Path("fixtures/cross-session-holdout") / path).read_bytes())}
    replay = json.loads((FIXTURE / "replay.json").read_bytes())
    for case in replay:
        original = old[case["id"]]
        case["question"] = original["question"]
        for item in case["items"]:
            item["proof"] = original["claims"][item["id"]]["proof"]
    cases = [] if a.no_replay else [(case, "replay") for case in replay]
    cases.extend((case, "holdout") for case in json.loads(a.holdout.read_bytes()))

    def prepare(project):
        root = work / project
        corpus = a.corpus / project
        source, workspace = root / "source", root / "workspace"
        copytree(FIXTURE / "harbor" if project == "harbor" else corpus / "source", source)
        workflow.ready(kb, source, workspace, model)
        if (corpus / "update").exists():
            copytree(corpus / "update", source, dirs_exist_ok=True)
            workflow.ready(kb, source, workspace, model)
        profile = root / "profile.json"
        pilot.dump(profile, dict(version=1, workspace_id="grounding", scope_id=project,
                                 principal_id="benchmark", data_dir=str(workspace),
                                 whole_workspace=True, allow_excerpts=True))
        return profile

    report = dict(status="running", kb=pilot.sha(kb), model=pilot.MODEL, cases=[])
    usage = [0]
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = {project: pool.submit(prepare, project) for project in {case["project"] for case, _ in cases}}
        try:
            for case, split in cases:
                result, samples = review(kb, jobs[case["project"]].result(), case, key, usage, a.budget)
                answers = {answer["id"]: answer for answer in result["claims"]}
                scores = {item["id"]: judge(item, answers[item["id"]]) for item in case["items"]}
                report["cases"].append(dict(id=case["id"], split=split, result=result, samples=samples, scores=scores))
                print(case["id"], result["follow_up_searches"], {name: score["pass_"] for name, score in scores.items()}, flush=True)
                report["tokens"] = usage[0]
                pilot.dump(work / "report.json", report)
            report["status"] = "complete"
        finally:
            report["tokens"] = usage[0]
            pilot.dump(work / "report.json", report)


if __name__ == "__main__":
    main()
