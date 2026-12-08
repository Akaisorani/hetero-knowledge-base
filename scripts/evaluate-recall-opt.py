"""Compare the same Prepared queries before and after a retrieval change."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from importlib import import_module
import json
import os
from pathlib import Path

suite = import_module("evaluate-recall-suite")
pilot = suite.pilot
RULES = {"direct": ("prepared", 0), "graph": ("prepared", 2)}


def locomo_cases(dataset, ids):
    by_dialog = {}
    for ident in ids:
        dialog, offset = ident.rsplit("/", 1)
        by_dialog.setdefault(dialog, []).append((ident, int(offset)))
    for dialog in pilot.load_data(dataset):
        name = dialog["sample_id"]
        if name not in by_dialog:
            continue
        messages = pilot.turns(dialog)
        previous = Counter()
        for key, message in messages.items():
            session = key.split(":")[0]
            previous[session] += 1
            message["time"] = (datetime.fromisoformat(message["time"]) +
                               timedelta(seconds=previous[session])).isoformat()
            message["group"] = session
        cases = []
        for ident, offset in by_dialog[name]:
            row = dialog["qa"][offset]
            cases.append({"id": ident, "question": row["question"], "answers": [str(row["answer"])],
                          "gold": [key for key in row["evidence"] if key in messages]})
        yield name, messages, cases


def retrieve(build, directory, questions):
    return suite.native_search(build, directory, questions, RULES)


def context(messages, bundle):
    evidence = {r["source"]["message_id"]: r for r in bundle["evidence"]
                if r["kind"] == "message" and r["source"]["message_id"] in messages}
    shown, text = suite.pack(messages, {key: row["excerpt"] for key, row in evidence.items()})
    return shown, text, evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("benchmark", choices=("locomo","longmemeval"))
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--after", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--budget", type=int, default=65000)
    args = parser.parse_args()
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=False)
    selection = json.loads(args.selection.read_bytes())
    builds = {"before": args.before.resolve(), "after": args.after.resolve()}
    assert pilot.sha(builds["before"]) == selection["baseline_sha256"]
    cases = (locomo_cases if args.benchmark == "locomo" else suite.longmemeval)(
        args.dataset, selection[args.benchmark])
    secret = args.key_file.read_text(encoding="utf-8-sig").strip() if args.key_file else os.environ["DEEPSEEK_API_KEY"]
    report = {"status":"running", "benchmark":args.benchmark, "builds":{a:pilot.sha(k) for a,k in builds.items()},
              "dataset_sha256":pilot.sha(args.dataset), "model":pilot.MODEL,
              "tokens":0, "cases":[], "limit":suite.LIMIT, "context_bytes":suite.CONTEXT_BYTES}
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            for name, messages, questions in cases:
                directory = work / name
                pilot.import_dialog(builds["before"], args.model_dir.resolve(), directory, messages, args.benchmark)
                results = {build: retrieve(path, directory, questions) for build,path in builds.items()}
                for index, q in enumerate(questions):
                    question = q["question"]
                    if q.get("question_date"):
                        question += " (Question date: " + q["question_date"] + ")"
                    inputs = {}
                    for build, runs in results.items():
                        for arm in RULES:
                            result = runs[f"{index}/{arm}"]
                            shown, text, evidence = context(messages,result["bundle"])
                            body = pilot.request_body(question, text)
                            inputs[f"{build}_{arm}"] = (shown, evidence, body, len(text.encode()), result["ms"])
                    upper = sum(len(row[2]) + pilot.MAX_OUTPUT + 256 for row in inputs.values())
                    if report["tokens"] + upper > args.budget:
                        raise RuntimeError("budget exhausted before next paired question")
                    row = {**q, "benchmark": args.benchmark, "arms":{}}
                    report["cases"].append(row)
                    pending = {arm:pool.submit(pilot.complete,secret,data[2]) for arm,data in inputs.items()}
                    for arm, future in pending.items():
                        answer = future.result()
                        shown, evidence, _, context_bytes, ms = inputs[arm]
                        report["tokens"] += answer["usage"]["total_tokens"]
                        answer.update({
                            "shown": shown, "shown_count": len(shown), "context_bytes": context_bytes,
                            "gold_shown": sorted(set(shown)&set(q["gold"])),
                            "gold_ranked": sorted(set(evidence)&set(q["gold"])),
                            "token_f1": max(pilot.token_f1(answer["answer"], reference) for reference in q["answers"]),
                            "normalized_correct": any(Counter(pilot.score_tokens(answer["answer"])) == Counter(pilot.score_tokens(reference)) for reference in q["answers"]),
                            "graph_rows_shown": sum(evidence[key]["depth"]>0 for key in shown),
                            "search_ms": round(ms,2),
                        })
                        row["arms"][arm] = answer
                    pilot.dump(work / "report.json",report)
                    print(q["id"],report["tokens"],flush=True)
        assert {q["id"] for q in report["cases"]} == set(selection[args.benchmark])
        report["status"] = "complete"
    except Exception as error:
        report["status"] = "failed"
        report["error"] = str(error)
        raise
    finally:
        report["summary"] = suite.summary(report["cases"])
        pilot.dump(work / "report.json",report)


if __name__ == "__main__":
    main()
