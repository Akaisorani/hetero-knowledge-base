"""Replay evidence retrieval on the recorded LoCoMo and LongMemEval-S samples."""

import argparse
from collections import Counter
from importlib import import_module
import json
from pathlib import Path
import statistics
import subprocess
import tempfile

suite = import_module("evaluate-recall-suite")
pilot = suite.pilot
MODES = {
    "contextual": ("contextual", 0, 10),
    "contextual_graph": ("contextual", 1, 10),
    "guided": ("guided", 0, 10),
    "guided_graph": ("guided", 2, 10),
    "guided_wide": ("guided", 0, 40),
}


def load_long(root, measurement):
    datasets = [
        ("longmemeval_s_initial", "longmemeval-s-prefix.json"),
        ("longmemeval_s_preferences", "longmemeval-s-prefix-extra.json"),
        ("longmemeval_s_temporal", "longmemeval-s-temporal-sample.json"),
    ]
    for key, filename in datasets:
        yield from suite.longmemeval(root / filename, measurement["captures"][key]["cases"])


def replay(kb, directory, messages, questions, modes):
    requests = [
        {"id": f"{index}/{name}", "mode": mode, "hops": hops, "top_k": size, "limit": size,
         "query": question["question"]}
        for index, question in enumerate(questions)
        for name, (mode, hops, size) in modes.items()
    ]
    path = directory / "cases.json"
    pilot.dump(path, requests)
    result = subprocess.run([kb, "search-suite", path, "--data-dir", directory / "workspace"],
                            capture_output=True, check=True, timeout=240, env=pilot.kb_env())
    bundles = {row["id"]: row for line in result.stdout.splitlines() if (row := json.loads(line))}
    for index, question in enumerate(questions):
        row = {"id": question["id"], "category": question["category"], "query": question["question"],
               "gold": question["gold"], "arms": {}}
        gold = set(question["gold"])
        for name in modes:
            response = bundles[f"{index}/{name}"]
            bundle = response["bundle"]
            hits = {item["source"]["message_id"]: item for item in bundle["evidence"] if item["kind"] == "message"}
            shown, _ = suite.pack(messages, {k: item["excerpt"] for k, item in hits.items()})
            row["arms"][name] = {"ids": list(hits), "gold_shown": sorted(gold.intersection(shown)),
                                 "gold_ranked": sorted(gold.intersection(hits)),
                                 "graph_pruned": bundle["graph_pruned"],
                                 "graph_depth_shown": max((hits[key]["depth"] for key in shown), default=0),
                "prepared_shown": sorted(key for key in shown if hits[key].get("preparation")),
                                 "ms": round(response["ms"], 2)}
        row["miss_diagnosis"] = {
            key: "evidence budget" if key in row["arms"]["guided_graph"]["gold_ranked"]
            else "retrievable at wider budget" if key in row["arms"]["guided_wide"]["gold_ranked"]
            else "outside measured candidate pool"
            for key in sorted(gold.difference(row["arms"]["guided_graph"]["gold_shown"]))
        }
        yield row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture-root", type=Path,
                        default=pilot.ROOT / ".local/evaluations/suite-20261203")
    parser.add_argument("--locomo", type=Path, default=pilot.ROOT / ".local/evaluations/locomo/locomo10.json")
    parser.add_argument("--kb", type=Path, default=pilot.ROOT / "target/debug/kb.exe")
    parser.add_argument("--model", type=Path, default=pilot.ROOT / ".local/models/multilingual-e5-small")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--prepared", action="store_true",
                        help="compare prepared retrieval with guided retrieval")
    args = parser.parse_args()
    measurement = json.loads((pilot.ROOT / "docs/measurements/recall-suite.json").read_bytes())
    modes = MODES | ({"prepared": ("prepared", 0, 10), "prepared_graph": ("prepared", 2, 10)}
                     if args.prepared else {})
    captured = {"kb_sha256": pilot.sha(args.kb), "model_sha256": pilot.sha(args.model / "model.onnx"),
                "token_usage": 0, "context_bytes": suite.CONTEXT_BYTES, "benchmarks": {}}
    with tempfile.TemporaryDirectory(prefix="kb-guided-eval-") as tmp:
        for benchmark, groups in [
            ("locomo", suite.locomo(args.locomo)),
            ("longmemeval_s", load_long(args.fixture_root, measurement)),
        ]:
            rows = []
            for name, messages, questions in groups:
                directory = Path(tmp) / name
                pilot.import_dialog(args.kb.resolve(), args.model.resolve(), directory, messages, provider=benchmark)
                rows.extend(replay(args.kb.resolve(), directory, messages, questions, modes))
            annotated = [row for row in rows if row["gold"] and row["category"] not in {"unanswerable", "abstention"}]
            summary = {}
            for mode in modes:
                cases = [row["arms"][mode] for row in annotated]
                single = sum(bool(row["gold_shown"]) for row in cases)
                complete = sum(len(arm["gold_shown"]) == len(row["gold"]) for arm, row in zip(cases, annotated, strict=True))
                summary[mode] = {"with_gold": single, "with_all_gold": complete,
                                 "gold_shown": sum(len(row["gold_shown"]) for row in cases),
                                 "pruned": sum(row["graph_pruned"] for row in cases),
                                 "median_ms": round(statistics.median([row["ms"] for row in cases]), 2)}
            captured["benchmarks"][benchmark] = {
                "cases": rows, "annotated": len(annotated), "summary": summary,
                "guided_misses": dict(Counter(reason for row in annotated for reason in row["miss_diagnosis"].values())),
            }
            pilot.dump(args.report, captured)
            print(benchmark, json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
