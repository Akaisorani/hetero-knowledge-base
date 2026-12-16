"""Local-only smoke test of the real desktop source tree and the warm reader."""

import json
from pathlib import Path
import subprocess
import tempfile
import time
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
KB = ROOT / "target/release/kb.exe"
CASES = [
    ("resource_policy", "scheduler.rs"),
    ("JOB_OBJECT_LIMIT_JOB_MEMORY", "background_scan.rs"),
    ("release_reader", "resident.rs"),
    ("observe_sources", "source_watch.rs"),
    ("cancel_enrichment", "main.rs"),
]


def run(data, *args):
    return json.loads(
        subprocess.check_output([KB, *args, "--data-dir", data], cwd=ROOT)
    )


def benchmark(data):
    start = time.monotonic()
    report = run(
        data,
        "ingest",
        "--root",
        ROOT / "apps/desktop/src",
        "--extensions",
        "rs",
        "--model-dir",
        ROOT / ".local/models/multilingual-e5-small",
    )
    result = dict(
        files=report["scan"]["added"],
        objects=report["objects"],
        build_ms=round((time.monotonic() - start) * 1000),
    )
    with subprocess.Popen(
        [KB, "__desktop-read"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=ROOT
    ) as worker:

        def request(action, *args):
            worker.stdin.write(json.dumps([action, *args]).encode() + b"\n")
            worker.stdin.flush()
            return json.loads(worker.stdout.readline())

        # Read-only protocol: an indexing request cannot be executed on this pipe.
        assert "error" in request("ingest", "blocked", "--data-dir", str(data))
        for mode in ["lexical", "hybrid"]:
            times = []
            ranks = []
            loads = []
            for query, target in CASES:
                start = time.monotonic()
                response = request(
                    "search",
                    query,
                    "--data-dir",
                    str(data),
                    "--top-k",
                    "5",
                    "--hops",
                    "0",
                    "--retrieval-mode",
                    mode,
                )["ok"]
                times.append(round((time.monotonic() - start) * 1000, 1))
                loads.append(round(response["timings"]["model_load_ms"], 1))
                rank = None
                for i, hit in enumerate(response["evidence"], 1):
                    if Path(hit["source"]["path"]).name != target:
                        continue
                    record = run(
                        data,
                        "evidence",
                        "--object-id",
                        hit["object_id"],
                        "--file-version",
                        str(hit["source"]["version"]),
                    )
                    if record["status"] == "current" and query in record["text"]:
                        rank = i
                        break
                ranks.append(rank)
            result[mode] = dict(
                query_ms=times, load_ms=loads, ranks=ranks, median_ms=median(times)
            )
        worker.stdin.close()
        assert worker.wait(timeout=15) == 0
    print(json.dumps(result))
    assert (
        result["hybrid"]["load_ms"][0] > 0 and max(result["hybrid"]["load_ms"][1:]) < 5
    )
    for mode in ("lexical", "hybrid"):
        assert all(rank is not None for rank in result[mode]["ranks"]), result
    return result


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable assertions")
    with tempfile.TemporaryDirectory() as d:
        results = benchmark(Path(d) / "repo")
    (ROOT / "docs/measurements/reader-software.json").write_text(
        json.dumps(results, indent=2) + "\n"
    )
