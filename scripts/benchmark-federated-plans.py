"""Differential execution against an isolated, preloaded PostgreSQL database."""
import argparse
import json
import os
import statistics
import subprocess
from pathlib import Path

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "federation"
CASES = json.loads((FIX / "cases.json").read_text(encoding="utf8"))


def execute(binary, *args, env):
    command = [str(binary), *map(str, args)]
    result = subprocess.run(command, env=env, capture_output=True, timeout=180)
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf8", errors="replace")[:600])
    return json.loads(result.stdout)


def values(data):
    return [[row[k] for k in data["columns"]] for row in data["rows"]]


def measure(binary, sql, args, env):
    result = execute(binary, "sql", "--fraud-dir", args.work / "fraud",
                     "--mode", "benchmark", "--timeout-ms", 120000, "--repeats",
                     args.repeats, "--query", sql, env=env)
    trials = result["trials"]
    first = trials[0]["cumulative_operators"]
    counters = first["relational"]
    return dict(hash=result["multiset_sha256"], rows=trials[0]["rows"],
                median_ms=round(statistics.median(t["elapsed_ms"] for t in trials[1:]), 2),
                plan_ms=round(result["planning_ms"], 2),
                requests=counters["native_requests"], transferred=counters["output_rows"],
                arrow_bytes=counters["arrow_memory_bytes"], graph_calls=first["graph"]["native_calls"],
                choices=counters.get("decisions", []))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, help="Optional old binary. Otherwise use pushdown off.")
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--only", nargs="+", choices=CASES)
    parser.add_argument("--llm-key-file", type=Path, help="Opt in to sending synthetic questions and catalog to DeepSeek")
    args = parser.parse_args()
    args.work.mkdir(exist_ok=True, parents=True)
    env = dict(os.environ, KB_ENGINE_MANIFEST=str(FIX / "campaign.json"), KB_SQL_PUSHDOWN="on", KB_SQL_ADAPTIVE="on")
    env.pop("KB_ENGINE_MANIFESTS", None)
    if not env.get("KB_TEST_POSTGRES_DSN"):
        parser.error("Set KB_TEST_POSTGRES_DSN for the synthetic database")
    if not (args.work / "fraud").exists():
        execute(args.kb, "fraud-init", "--fraud-dir", args.work / "fraud", "--users", 8192, env=env)
    manifest = json.loads(Path(env["KB_ENGINE_MANIFEST"]).read_text())
    for conn in manifest["connections"]:
        for table in conn["tables"]:
            table.pop("optimizer", None)
    legacy = args.work / "baseline.json"
    legacy.write_text(json.dumps(manifest), encoding="utf8")
    before = dict(env, KB_ENGINE_MANIFEST=str(legacy), KB_SQL_PUSHDOWN="on" if args.baseline else "off")
    report = {}
    for i, key in enumerate(args.only or CASES):
        pair = [("before", args.baseline or args.kb, before), ("after", args.kb, env)]
        item = report[key] = {}
        for label, binary, settings in pair[::(-1 if i % 2 else 1)]:
            item[label] = measure(binary, CASES[key], args, settings)
        a, b = item["before"], item["after"]
        if a["hash"] != b["hash"]:
            raise RuntimeError(f"result mismatch for {key}")
        print(key, *[(x["median_ms"], x["requests"], x["transferred"], x["arrow_bytes"]) for x in (a, b)],
              [d["strategy"] for d in b["choices"]], flush=True)
        (args.work / "plans.json").write_text(json.dumps(report, indent=2))
    if args.llm_key_file:
        questions = json.loads((FIX / "questions.json").read_text(encoding="utf8"))
        failed = []
        for key, question in zip(("selective", "trend", "graph", "months", "two_hop"), questions, strict=True):
            sql = CASES[key]
            common = ["--fraud-dir", args.work / "fraud", "--data-dir", args.work / "empty", "--timeout-ms", 120000]
            gold = execute(args.kb, "sql", *common, "--query", sql, env=env)
            if not gold["rows"]:
                raise RuntimeError("Empty reference")
            for label, binary, settings in pair:
                answer = execute(binary, "ask", *common, "--question", question,
                                 "--model", "deepseek-flash", "--protocol", "chat_completions",
                                 "--api-url", "https://api.deepseek.com", "--key-file", args.llm_key_file, env=settings)
                ok = answer.get("status") == "ok" and values(answer["result"]) == values(gold)
                print(key, label, "exact", ok, "attempts", answer.get("attempts"), flush=True)
                (args.work / f"{key}-{label}.json").write_text(json.dumps(answer))
                if label=="after" and not ok:
                    failed.append(key)
        if failed:
            raise RuntimeError(f"NL2SQL result mismatch: {failed}")


if __name__ == "__main__":
    main()
