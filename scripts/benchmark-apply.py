"""Compare the three exact Apply strategies on the same published workspace and SQL."""
import argparse
from collections import Counter
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import time


def compare(executable, workspace, query, fraud, repeats):
    args = [str(executable), "sql", "--data-dir", str(workspace), "--file", str(query),
            "--timeout-ms", "180000"]
    if fraud:
        args.extend(["--fraud-dir", str(fraud)])
    modes = ["batched", "scalar", "materialized"]
    reference = None
    runs = {mode: [] for mode in modes}
    for iteration in range(repeats + 1):
        for index in range(len(modes)):
            mode = modes[(index + iteration) % len(modes)]
            started = time.perf_counter()
            raw = subprocess.check_output(args, env={**os.environ, "KB_SQL_APPLY_STRATEGY": mode})
            wall_ms = (time.perf_counter() - started) * 1000
            result = json.loads(raw)
            rows = Counter(json.dumps(row, sort_keys=True, ensure_ascii=False) for row in result["rows"])
            if not rows:
                raise RuntimeError("test query produced no evidence")
            if reference is None:
                reference = rows
            elif rows != reference:
                raise RuntimeError(f"{mode}: result multiset differs from reference")
            stats = result["multimodal"]
            if stats["apply_strategy"] != mode:
                raise RuntimeError(f"executable did not select {mode}")
            runs[mode].append({"wall_ms": wall_ms, "engine_ms": result["elapsed_ms"],
                               "rows": len(result["rows"]), "operators": stats})
    summary = {}
    for mode, entries in runs.items():
        elapsed = sorted(entry["wall_ms"] for entry in entries[1:])
        summary[mode] = {"first_process_ms": entries[0]["wall_ms"], "p50_ms": statistics.median(elapsed),
                         "p95_ms": elapsed[math.ceil(.95 * len(elapsed)) - 1]}
    return {"sql": query.name, "sql_sha256": hashlib.sha256(query.read_bytes()).hexdigest(),
            "repeats": repeats, "timing": "fresh CLI per run, first run separated, OS caches may be warm",
            "summary": summary, "runs": runs}


def warm(executable, workspace, query, fraud, repeats):
    args = [str(executable), "sql", "--data-dir", str(workspace), "--file", str(query),
            "--mode", "benchmark", "--timeout-ms", "300000", "--repeats", str(repeats)]
    if fraud:
        args.extend(["--fraud-dir", str(fraud)])
    modes = {}
    expected = None
    for mode in ("batched", "scalar", "materialized"):
        raw = subprocess.check_output(args, env={**os.environ, "KB_SQL_APPLY_STRATEGY": mode})
        result = json.loads(raw)
        if expected is not None and expected != result["multiset_sha256"]:
            raise RuntimeError("in-process replay differed between strategies")
        expected = result["multiset_sha256"]
        entries = sorted(trial["elapsed_ms"] for trial in result["trials"][1:])
        result["p50_ms"] = statistics.median(entries)
        result["p95_ms"] = entries[math.ceil(.95 * len(entries)) - 1]
        modes[mode] = result
    return modes


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--sql", type=Path, required=True)
    parser.add_argument("--fraud", type=Path)
    parser.add_argument("--repeats", type=int, default=5, choices=range(1, 11))
    parser.add_argument("--warm-only", action="store_true",
                        help="Measure first execution and same-process replays only")
    parser.add_argument("--output", type=Path, required=True)
    opt = parser.parse_args()
    args = (opt.kb.resolve(), opt.workspace, opt.sql, opt.fraud, opt.repeats)
    report = {} if opt.warm_only else compare(*args)
    report["in_process"] = warm(*args)
    opt.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({mode: entry["p50_ms"] for mode, entry in report["in_process"].items()}))
