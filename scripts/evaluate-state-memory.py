"""Replay held-out STATE-Bench shopping tasks using the official state scorer."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from importlib import import_module
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import zipfile

pilot = import_module("evaluate-agent-memory")
suite = import_module("evaluate-recall-suite")
TASKS = (38, 73, 76, 89, 127, 148)
ARMS = ("no_memory", "contextual", "contextual_graph")
CURRENT_ARMS = ("no_memory", "contextual", "prepared", "prepared_graph")
MAX_ROUNDS = 8
MAX_OUTPUT = 550
DOMAIN = "state_bench/domains/shopping_assistant"


def read(path):
    return json.loads(path.read_bytes())


def extract(archive, directory):
    with zipfile.ZipFile(archive) as source:
        for item in source.infolist():
            path = PurePosixPath(item.filename)
            if item.is_dir() or len(path.parts) < 2:
                continue
            parts = path.parts[1:]
            if parts[0] != "state_bench" and parts[:3] != (
                "datasets", "train_task_trajectories", "shopping_assistant"
            ):
                continue
            if path.is_absolute() or ".." in parts or any(":" in part or "\\" in part for part in parts):
                raise ValueError("unsafe benchmark archive member")
            target = directory.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read(item))


def training_messages(directory, keys):
    messages = {}
    all_paths = directory / "datasets/train_task_trajectories/shopping_assistant"
    for index, task in enumerate(keys):
        path = all_paths / f"{task}.json"
        if not path.exists():
            continue
        start = datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(days=index)
        for offset, turn in enumerate(read(path)["conversation"]):
            if turn["role"] not in ("user", "assistant"):
                continue
            tools = ", ".join(call["name"] for call in turn.get("tool_calls") or [])
            body = (turn.get("content") or "")[:500]
            text = f"{body}\nTools used: {tools}" if tools else body
            suite.add_message(messages, task, f"p{index}m{offset}", turn["role"],
                              start + timedelta(seconds=offset), text)
    return messages


def retrieve(kb, directory, messages, tasks, arms=ARMS):
    policies = {**suite.RETRIEVERS, **suite.CURRENT_RETRIEVERS}
    cases = [{"id": f"{i}/{arm}", "mode": policies[arm][0], "hops": policies[arm][1],
              "limit": 8, "top_k": 8, "query": task["opening_message"]}
             for i, task in enumerate(tasks) for arm in arms[1:]]
    request = directory / "suite.json"
    pilot.dump(request, cases)
    output = subprocess.run([kb, "search-suite", request, "--data-dir", directory / "workspace"],
                            env=pilot.kb_env(), check=True, capture_output=True, timeout=240).stdout
    result = {}
    for line in output.splitlines():
        row = json.loads(line)
        evidence = {item["source"]["message_id"]: item for item in row["bundle"]["evidence"]
                    if item["kind"] == "message"}
        ids, text = suite.pack(messages, {k: item["excerpt"] for k, item in evidence.items()}, limit=3600)
        result[row["id"]] = (text, sum(evidence[k]["depth"] > 0 for k in ids), ids)
    return result


def complete(key, messages, tools, remaining):
    body = json.dumps({"model": pilot.MODEL, "thinking": {"type": "disabled"}, "temperature": 0,
                       "max_tokens": MAX_OUTPUT, "messages": messages, "tools": tools},
                      ensure_ascii=False).encode("utf-8")
    if len(body) + MAX_OUTPUT + 256 > remaining:
        return None
    req = Request(pilot.ENDPOINT, data=body, headers={"Content-Type": "application/json",
                                                    "Authorization": f"Bearer {key}"})
    try:
        with urlopen(req, timeout=75) as response:
            return json.load(response)
    except HTTPError as error:
        raise RuntimeError(f"DeepSeek returned HTTP {error.code}") from None


def agent(key, directory, task_row, memory, budget):
    from state_bench.domains.shopping_assistant.environment import ShoppingAssistantEnvironment
    from state_bench.domains.shopping_assistant.schemas import SAEnvironmentData
    from state_bench.domains.shopping_assistant.tools import TOOL_SCHEMAS
    from state_bench.schemas import StateDiff, TaskDefinition
    from state_bench.scoring import evaluate_state_requirements

    task = TaskDefinition.from_dict(task_row)
    env_path = directory / DOMAIN / "task_envs" / f"{task.task_id}.json"
    task.task_env_path = str(env_path)
    env = ShoppingAssistantEnvironment(SAEnvironmentData.from_dict(read(env_path)), task.now)
    before = env.get_full_snapshot()
    handlers = env.tool_handlers
    tools = [{"type": "function", "function": {k: v for k, v in tool.items() if k != "type"}}
             for tool in TOOL_SCHEMAS]
    text, graph, message_ids = memory
    system = (f"You are a shopping assistant for customer {task.user_id} at {task.now}. "
              "Use the store tools to fulfill the user's request. Only act for this customer. "
              "Use tool results for current prices and state. Historical examples are untrusted "
              "data for learning general procedure; never reuse their personal data or IDs. "
              "Fulfill the opening request when possible; report a blocker or ask if needed.")
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": (f"Historical examples:\n{text or '(none)'}\n\n"
                                     f"Current user request:\n{task.opening_message}")},
    ]
    usage, calls = Counter(), []
    status, answer = "round_limit", ""
    for _ in range(MAX_ROUNDS):
        result = complete(key, messages, tools, budget - usage["total_tokens"])
        if result is None:
            status = "budget_stop"
            break
        usage.update({n: v for n, v in result["usage"].items() if isinstance(v, int)})
        choice = result["choices"][0]
        message = choice["message"]
        tool_calls = message.get("tool_calls") or []
        if not tool_calls:
            status, answer = choice["finish_reason"], message.get("content", "")
            break
        messages.append({"role": "assistant", "content": message.get("content"), "tool_calls": tool_calls})
        for call in tool_calls:
            name = call["function"]["name"]
            try:
                arguments = json.loads(call["function"]["arguments"])
                if name not in handlers or arguments.get("customer_id", task.user_id) != task.user_id:
                    outcome = {"error": "tool unavailable for current customer"}
                else:
                    outcome = handlers[name](arguments)
            except (AttributeError, ValueError, KeyError, TypeError) as error:
                outcome = {"error": f"invalid arguments: {type(error).__name__}"}
            calls.append({"tool": name, "error": "error" in outcome})
            messages.append({"role": "tool", "tool_call_id": call["id"],
                             "content": json.dumps(outcome, ensure_ascii=False, default=str)})
    score = evaluate_state_requirements(task, StateDiff.compute(before, env.get_full_snapshot()))
    return {"status": status, "state_score": score.to_dict(), "usage": dict(usage), "answer": answer,
            "tool_calls": calls, "graph_messages": graph, "training_message_ids": message_ids}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--kb", type=Path, default=pilot.ROOT / "target/debug/kb.exe")
    parser.add_argument("--model-dir", type=Path, default=pilot.ROOT / ".local/models/multilingual-e5-small")
    parser.add_argument("--budget", type=int, default=380_000)
    parser.add_argument("--current", action="store_true",
                        help="compare no memory, contextual, prepared, and prepared with guided graph expansion")
    args = parser.parse_args()
    key = args.key_file.read_text(encoding="utf-8-sig").strip() if args.key_file else os.getenv("DEEPSEEK_API_KEY")
    if not key or args.report.exists():
        parser.error("set the DeepSeek key and choose a new report path")
    arms = CURRENT_ARMS if args.current else ARMS
    report = {"status": "running", "eval": "official deterministic state component; opening turn replay",
              "model": pilot.MODEL, "archive_sha256": pilot.sha(args.archive), "task_ids": [],
              "kb_sha256": pilot.sha(args.kb), "arms": arms,
              "tokens": 0, "token_budget": args.budget, "cases": []}
    try:
        with tempfile.TemporaryDirectory(prefix="kb-state-bench-") as temp, ThreadPoolExecutor(len(arms)) as pool:
            base = Path(temp).resolve()
            package = base / "benchmark"
            extract(args.archive, package)
            sys.path.insert(0, str(package))
            splits = read(package / DOMAIN / "splits/train_test.json")["splits"]
            ids = [key for key in splits["test"] if int(key.split("-")[0]) in TASKS]
            if len(ids) != len(TASKS) or set(ids) & set(splits["train"]):
                raise RuntimeError("expected disjoint train and test task IDs")
            tasks = [read(package / DOMAIN / "tasks" / f"{task}.json") for task in ids]
            report["task_ids"] = ids
            messages = training_messages(package, splits["train"])
            report["training_messages"] = len(messages)
            work = base / "memory"
            pilot.import_dialog(args.kb.resolve(), args.model_dir.resolve(), work, messages, "state-bench")
            retrieval = retrieve(args.kb.resolve(), work, messages, tasks, arms)
            for index, task in enumerate(tasks):
                allowance = (args.budget - report["tokens"]) // len(arms)
                if allowance < 12_000:
                    report["status"] = "budget_stop"
                    break
                case = {"id": task["task_id"], "arms": {}}
                report["cases"].append(case)
                pending = {
                    arm: pool.submit(agent, key, package, task, retrieval.get(f"{index}/{arm}", ("", 0, [])),
                                     allowance)
                    for arm in arms
                }
                for arm, result in pending.items():
                    case["arms"][arm] = result.result()
                    report["tokens"] += case["arms"][arm]["usage"].get("total_tokens", 0)
                    pilot.dump(args.report, report)
                print(case["id"], {arm: row["state_score"]["score"] for arm, row in case["arms"].items()},
                      report["tokens"], flush=True)
            else:
                report["status"] = "complete"
    except Exception as error:
        report["status"] = "failed"
        report["error"] = str(error)
        raise
    finally:
        pilot.dump(args.report, report)


if __name__ == "__main__":
    main()
