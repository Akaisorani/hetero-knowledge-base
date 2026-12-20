"""Replay six unmodified drafts from two rounds on the same synthetic question.
Use only the isolated campaign fixture, E5 and its dedicated summary index.
"""
import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import time

fixture = Path(__file__).resolve().parents[1]/"fixtures"/"federation"
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("kb")
parser.add_argument("library")
parser.add_argument("--baseline", help="Previous engine without filename. Only the first three queries apply.")
parser.add_argument("--repeats", type=int, choices=range(1, 11), default=1)
args = parser.parse_args()
env = dict(os.environ, KB_ENGINE_MANIFEST=str(fixture/"campaign.json"))
env.pop("KB_ENGINE_MANIFESTS", None)


def call(exe, command, *opts):
    return json.loads(subprocess.check_output([exe, command, "--data-dir", args.library, *opts],
                                              env=env, timeout=100))


expected = None
for number, draft in enumerate(json.loads((fixture/"nl-drafts.json").read_text(encoding="utf8")), 1):
    runs = [(args.kb,"costed")]
    if number <= 3 and args.baseline:
        runs.insert(0,(args.baseline,"analyzed"))
    for binary, mode in runs:
        times = []
        for _ in range(args.repeats):
            started = time.perf_counter()
            report = call(binary, "sql", "--mode", mode, "--query", draft["sql"], "--timeout-ms","90000",
                          "--params",json.dumps(draft["params"], ensure_ascii=False))
            times.append((time.perf_counter()-started)*1000)
            row, = report["rows"]
            ordered = [row[k] for k in report["columns"]]
            assert ordered[:3] == [7,212880000,202211456], ordered
            expected = expected or ordered
            assert ordered == expected, ordered
            stats = report["multimodal"]
            if mode == "costed":
                assert stats["relational"]["output_rows"] <= 400, stats
                assert stats["vector"]["native_calls"] == 1, stats
        proof = call(binary, "evidence", "--object-id", ordered[-2], "--file-version", str(ordered[-1]))
        assert proof["status"]=="current" and "212880000" in proof["text"] and "202211456" in proof["text"]
        print(number,mode,stats["relational"]["output_rows"],stats["vector"]["native_calls"],
              round(statistics.median(times),2), "ms",flush=True)
