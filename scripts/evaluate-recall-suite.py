"""Paired retrieval and answer comparisons on three public memory benchmarks."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import random
import statistics
import subprocess
import tempfile

from importlib import import_module

pilot = import_module("evaluate-agent-memory")
ROOT = pilot.ROOT
SEED = 20261203
LIMIT = 10
CONTEXT_BYTES = 4_800
RETRIEVERS = {
    "vector": ("vector", 0),
    "lexical": ("lexical", 0),
    "contextual": ("contextual", 0),
    "contextual_graph": ("contextual", 1),
}
CURRENT_RETRIEVERS = {
    "contextual": ("contextual", 0),
    "prepared": ("prepared", 0),
    "prepared_graph": ("prepared", 2),
}


def add_message(messages, group, key, speaker, time, text):
    messages[key] = {"group": group, "speaker": speaker, "time": time.isoformat(),
                     "order": len(messages), "text": text.strip() or "(empty)"}


def locomo(path):
    dataset = pilot.load_data(path)
    used = {name for name, _, _ in pilot.select_cases(dataset)}
    rng = random.Random(SEED)
    for dialog in dataset:
        name = dialog["sample_id"]
        if name in used:
            continue
        messages = pilot.turns(dialog)
        previous = Counter()
        for key, turn in messages.items():
            session = key.split(":")[0]
            previous[session] += 1
            turn["time"] = (datetime.fromisoformat(turn["time"]) +
                            timedelta(seconds=previous[session])).isoformat()
            turn["group"] = session
        questions = []
        for category, label in pilot.CATEGORIES.items():
            candidates = [(i, q) for i, q in enumerate(dialog["qa"]) if q["category"] == category]
            if candidates:
                index, row = rng.choice(candidates)
                gold = [key for key in row["evidence"] if key in messages]
                questions.append({
                    "id": f"{name}/{index}", "category": label, "question": row["question"],
                    "answers": [str(row.get("answer", pilot.ABSTAIN))], "gold": gold,
                    "wide": len(questions) == 0,
                })
        yield name, messages, questions


def longmemeval(path, case_ids=()):
    dataset = json.loads(path.read_bytes())
    if case_ids:
        entries = {row["question_id"]: row for row in dataset}
        dataset = [entries[identifier] for identifier in case_ids]
    groups = defaultdict(list)
    for row in dataset:
        kind = "abstention" if row["question_id"].endswith("_abs") else row["question_type"]
        groups[kind].append(row)
    rng = random.Random(SEED)
    for kind, candidates in sorted(groups.items()):
        selected = candidates if case_ids else rng.sample(candidates, min(2, len(candidates)))
        for offset, row in enumerate(selected):
            messages = {}
            gold = set(row["answer_session_ids"])
            evidence = []
            haystack = zip(row["haystack_session_ids"], row["haystack_dates"], row["haystack_sessions"], strict=True)
            for session_index, (session, date, turns) in enumerate(haystack):
                date = datetime.strptime(date.split(" ")[0], "%Y/%m/%d").replace(tzinfo=timezone.utc)
                for index, turn in enumerate(turns):
                    key = f"s{session_index}t{index}"
                    add_message(messages, f"session-{session_index}", key, turn["role"],
                                date + timedelta(seconds=index), turn["content"])
                    if session in gold and turn.get("has_answer", turn["role"] == "user"):
                        evidence.append(key)
            yield f"long-{row['question_id']}", messages, [{
                "id": row["question_id"], "category": kind, "question": row["question"],
                "question_date": row["question_date"],
                "answers": [pilot.ABSTAIN if kind == "abstention" else str(row["answer"])],
                "gold": evidence, "wide": offset == 0,
            }]


def memoryagentbench(path):
    import pyarrow.parquet as pq

    rng = random.Random(SEED)
    table = pq.read_table(path)
    for row in table.to_pylist():
        name = row["metadata"]["source"]
        if "6k" not in name and "32k" not in name:
            continue
        messages = {}
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        for index, line in enumerate(row["context"].splitlines()):
            if line.strip():
                # The dataset gives ordered facts, not evidence links or timestamps.
                add_message(messages, f"batch-{index // 250}", f"f{index}", "source",
                            start + timedelta(days=index // 250, seconds=index % 250), line)
        questions = []
        for index in rng.sample(range(len(row["questions"])), 4):
            questions.append({
                "id": row["metadata"]["qa_pair_ids"][index], "category": name,
                "question": row["questions"][index], "answers": row["answers"][index],
                "gold": [], "wide": len(questions) == 0,
            })
        yield name, messages, questions


def render(key, message, text):
    return f"[{key}] {message['time'][:10]} {message['speaker']}: {text}"


def pack(messages, excerpts, limit=CONTEXT_BYTES):
    ids, used = [], 0
    for key, text in excerpts.items():
        size = len(render(key, messages[key], text).encode("utf-8")) + 1
        if used + size <= limit:
            ids.append(key)
            used += size
    ids.sort(key=lambda key: messages[key]["order"])
    return ids, "\n".join(render(key, messages[key], excerpts[key]) for key in ids)


def full_context(messages):
    return "\n".join(render(key, value, value["text"]) for key, value in messages.items())


def native_search(kb, directory, questions, retrievers=RETRIEVERS):
    suite = [{
        "id": f"{index}/{arm}", "mode": mode, "query": question["question"],
        "top_k": LIMIT, "limit": LIMIT, "hops": hops,
    } for index, question in enumerate(questions) for arm, (mode, hops) in retrievers.items()]
    request = directory / "suite.json"
    pilot.dump(request, suite)
    output = subprocess.run([kb, "search-suite", request, "--data-dir", directory / "workspace"],
                            env=pilot.kb_env(), check=True, capture_output=True, timeout=240).stdout
    return {row["id"]: row for line in output.splitlines() if (row := json.loads(line))}


def graph_counts(kb, directory):
    query = ("SELECT e.rel, COUNT(*) AS n FROM knowledge.messages m CROSS JOIN LATERAL "
             "GRAPH_TABLE (knowledge.graph MATCH (a:Object)-[r:Link]->(b:Object) "
             "WHERE a.id = m.object_id COLUMNS (r.relation AS rel)) AS e GROUP BY e.rel ORDER BY e.rel")
    cmd = [kb, "sql", "--data-dir", directory / "workspace", "--query", query]
    result = subprocess.run(cmd, env=pilot.kb_env(), capture_output=True, timeout=30)
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", "replace"))
    return json.loads(result.stdout)["rows"]


def evaluate(kb, key, directory, messages, questions, report, pool, budget, save, bench,
             retrievers=RETRIEVERS, bounded_only=False):
    results = native_search(kb, directory, questions, retrievers)
    for index, question in enumerate(questions):
        contexts = {"none": ([], "")}
        diagnostics = {}
        for arm in retrievers:
            result = results[f"{index}/{arm}"]
            bundle = result["bundle"]
            rows = {item["source"]["message_id"]: item for item in bundle["evidence"]
                    if item["kind"] == "message"}
            shown, context = pack(messages, {k: row["excerpt"] for k, row in rows.items()})
            contexts[arm] = shown, context
            diagnostics[arm] = {
                "graph_rows_shown": sum(rows[k]["depth"] > 0 for k in shown),
                "graph_evidence": [k for k in shown if rows[k]["depth"] > 0],
                "graph_batches": bundle["graph_batches"], "graph_truncated": bundle["graph_truncated"],
                "search_ms": round(result["ms"], 2),
            }
        if question["wide"] and not bounded_only:
            full = full_context(messages)
            if len(full.encode("utf-8")) <= 450_000:
                contexts["full"] = list(messages), full
            if question["gold"]:
                contexts["oracle"] = pack(messages, {k: messages[k]["text"] for k in question["gold"]})
        wording = question["question"]
        if report["include_question_date"] and question.get("question_date"):
            wording += f" (Question date: {question['question_date']})"
        payloads = {arm: pilot.request_body(wording, context) for arm, (_, context) in contexts.items()}
        upper = sum(len(body) + pilot.MAX_OUTPUT + 256 for body in payloads.values())
        if upper > budget - report["tokens"]:
            for arm in ("full", "oracle"):
                payloads.pop(arm, None)
            if sum(len(body) + pilot.MAX_OUTPUT + 256 for body in payloads.values()) > budget - report["tokens"]:
                return False
        pending = {arm: pool.submit(pilot.complete, key, body) for arm, body in payloads.items()}
        case = {"benchmark": bench, **question, "arms": {}}
        report["cases"].append(case)
        for arm, future in pending.items():
            answer = future.result()
            report["tokens"] += answer["usage"]["total_tokens"]
            shown, context = contexts[arm]
            expected = question["answers"]
            answer.update({
                "context_bytes": len(context.encode("utf-8")), "shown_count": len(shown),
                "shown": shown,
                "gold_shown": sorted(set(shown) & set(question["gold"])),
                "valid_citations": [k for k in answer["citations"] if k in shown],
                "normalized_correct": any(
                    Counter(pilot.score_tokens(answer["answer"])) == Counter(pilot.score_tokens(ref))
                    for ref in expected),
                "token_f1": max(pilot.token_f1(answer["answer"], ref) for ref in expected),
                **diagnostics.get(arm, {}),
            })
            case["arms"][arm] = answer
            save()
        print(bench, question["id"], report["tokens"], flush=True)
    return True


def summary(cases):
    grouped = defaultdict(list)
    for case in cases:
        for arm, answer in case["arms"].items():
            grouped[(case["benchmark"], arm)].append((case, answer))
    result = defaultdict(dict)
    for (bench, arm), rows in grouped.items():
        annotated = [(case, row) for case, row in rows if case["gold"] and
                     pilot.ABSTAIN not in case["answers"]]
        result[bench][arm] = {
            "n": len(rows), "correct": sum(row["normalized_correct"] for _, row in rows),
            "mean_token_f1": round(statistics.mean(row["token_f1"] for _, row in rows), 4),
            "annotated": len(annotated), "any_gold": sum(bool(row["gold_shown"]) for _, row in annotated),
            "all_gold": sum(len(row["gold_shown"]) == len(set(case["gold"])) for case, row in annotated),
            "with_graph_context": sum(row.get("graph_rows_shown", 0) > 0 for _, row in rows),
            "tokens": sum(row["usage"]["total_tokens"] for _, row in rows),
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("benchmark", choices=["locomo", "longmemeval", "memoryagentbench"])
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--kb", type=Path, default=ROOT / "target/debug/kb.exe")
    parser.add_argument("--model-dir", type=Path, default=ROOT / ".local/models/multilingual-e5-small")
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--budget", type=int, default=250_000)
    parser.add_argument("--graph-audit", action="store_true",
                        help="only count LadybugDB relations for the old and new LoCoMo imports")
    parser.add_argument("--include-question-date", action="store_true")
    parser.add_argument("--current", action="store_true",
                        help="compare contextual, prepared, and prepared with guided graph expansion")
    parser.add_argument("--bounded-only", action="store_true",
                        help="skip full-history and gold-evidence arms")
    parser.add_argument("--case-id", action="append", default=[],
                        help="repeat LongMemEval IDs from recall-suite.json to replay an exact sample")
    args = parser.parse_args()
    if args.report.exists():
        parser.error("choose a new report path")
    key = args.key_file.read_text(encoding="utf-8-sig").strip() if args.key_file else os.getenv("DEEPSEEK_API_KEY")
    if args.graph_audit and args.benchmark != "locomo":
        parser.error("--graph-audit requires locomo")
    if args.case_id and args.benchmark != "longmemeval":
        parser.error("--case-id currently selects LongMemEval questions")
    if not key and not args.graph_audit:
        parser.error("missing DeepSeek key")
    load = {"locomo": locomo, "longmemeval": longmemeval, "memoryagentbench": memoryagentbench}
    if args.benchmark == "locomo":
        pilot.load_data(args.dataset)
    report = {"status": "running", "seed": SEED, "benchmark": args.benchmark,
              "kb_sha256": pilot.sha(args.kb), "dataset_sha256": pilot.sha(args.dataset),
              "e5_sha256": pilot.sha(args.model_dir / "model.onnx"), "token_budget": args.budget,
              "context_bytes": CONTEXT_BYTES, "limit": LIMIT, "tokens": 0, "cases": [], "graphs": {},
              "model": pilot.MODEL, "prompt": pilot.SYSTEM,
              "include_question_date": args.include_question_date,
              "retrievers": CURRENT_RETRIEVERS if args.current else RETRIEVERS,
              "bounded_only": args.bounded_only}

    def save():
        pilot.dump(args.report, report)

    try:
        with tempfile.TemporaryDirectory(prefix="heterokb-recall-") as working, ThreadPoolExecutor(4) as pool:
            if args.graph_audit:
                original = pilot.load_data(args.dataset)
                selected = {name for name, _, _ in pilot.select_cases(original)}
                for dialog in original:
                    name = dialog["sample_id"]
                    if name not in selected:
                        continue
                    directory = Path(working) / ("original-" + name)
                    pilot.import_dialog(args.kb.resolve(), args.model_dir.resolve(),
                                        directory, pilot.turns(dialog))
                    report["graphs"][directory.name] = graph_counts(args.kb.resolve(), directory)
                    save()
            corpus = (longmemeval(args.dataset, args.case_id) if args.case_id
                      else load[args.benchmark](args.dataset))
            for name, messages, questions in corpus:
                directory = Path(working) / name
                pilot.import_dialog(args.kb.resolve(), args.model_dir.resolve(), directory, messages,
                                    provider=args.benchmark, split_groups=args.benchmark == "memoryagentbench")
                if args.benchmark == "locomo":
                    report["graphs"][name] = graph_counts(args.kb.resolve(), directory)
                if args.graph_audit:
                    save()
                    continue
                if not evaluate(args.kb.resolve(), key, directory, messages, questions,
                                report, pool, args.budget, save, args.benchmark,
                                report["retrievers"], args.bounded_only):
                    report["status"] = "budget_stop"
                    break
            else:
                report["status"] = "complete"
    except Exception as error:
        report["status"] = "failed"
        report["error"] = str(error)
        raise
    finally:
        report["summary"] = summary(report["cases"])
        save()


if __name__ == "__main__":
    main()
