"""Fresh CPU-only E5 imports with identical inputs, isolated workspaces and vector search checks."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import runpy
from statistics import median
import subprocess
import tempfile
import time

import psutil

fixture = runpy.run_path(str(Path(__file__).with_name("benchmark-e5-batches.py")))


def index(cli, source, workspace, model, workers):
    env = dict(os.environ, KB_ONNX_DEVICE="cpu")
    for name in ("KB_DESKTOP_WORK", "KB_ONNX_STATUS_DIR", "KB_ORT_PROFILE_DIR",
                 "KB_E5_WORKERS", "KB_E5_BATCH_SIZE", "KB_SCAN_THREADS"):
        env.pop(name, None)
    if workers:
        env["KB_E5_WORKERS"] = str(workers)
    args = [cli, "ingest", "--root", source, "--data-dir", workspace,
            "--extensions", "md", "--model-dir", model]
    start = time.monotonic()
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr, \
            subprocess.Popen(args, env=env, stdout=stdout, stderr=stderr) as proc:
        pid = psutil.Process(proc.pid)
        peak = 0
        while proc.poll() is None:
            if time.monotonic() - start > 900:
                proc.kill()
                raise TimeoutError("CPU indexing timeout")
            try:
                peak = max(peak, pid.memory_info().rss)
            except psutil.NoSuchProcess:
                break
            time.sleep(.05)
        if proc.wait():
            stderr.seek(0)
            raise RuntimeError(stderr.read().decode("utf8", "replace")[-1000:])
        elapsed = round(1000 * (time.monotonic() - start))
        stdout.seek(0)
        result = json.load(stdout)
    assert not result["scan"]["failed_paths"], result
    stats = workspace / "generations" / f'g{result["generation"]}' / "vector-build.json"
    build = json.loads(stats.read_bytes())
    assert build["backend"] == "cpu" and build["encoded"] > 0, build
    return dict(elapsed_ms=elapsed, peak_mib=round(peak / 2**20), **build)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--exe", type=Path, default=fixture["DEFAULT_CLI"])
    parser.add_argument("--model", type=Path, default=fixture["MODEL"])
    parser.add_argument("--kind", choices=["short", "bulk", "mixed"], default="bulk")
    parser.add_argument("--size", type=int, default=384)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--workers", type=int, nargs="*", default=[])
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if not (6 <= args.size <= 2048 and 1 <= args.repeats <= 10):
        parser.error("6..2048 files and 1..10 repeats required")
    plans = {"before": (args.before, None), "auto": (args.exe, None)}
    for workers in args.workers:
        plans[str(workers)] = (args.exe, workers)
    rows = {k: [] for k in plans}
    hashes = {}
    for name, (exe, _) in plans.items():
        with exe.open("rb") as stream:
            hashes[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    with tempfile.TemporaryDirectory(prefix="hkb-cpu-") as tmp:
        root = Path(tmp)
        source = root / "inputs"
        fixture["make_corpus"](source, args.size, args.kind)
        for path in source.iterdir():
            path.read_bytes()
        for rep in range(args.repeats):
            for name in (reversed(plans) if rep % 2 else plans):
                exe, count = plans[name]
                row = index(exe, source, root / f"{name}-{rep}", args.model, count)
                rows[name].append(row)
                print(name, rep, row, flush=True)
        top = {}
        for name, (exe, _) in plans.items():
            response, _, _ = fixture["run"](exe, ["search", fixture["QUESTION"],
                "--retrieval-mode", "vector", "--hops", "0", "--top-k", "5",
                "--data-dir", root / f"{name}-0"], "cpu", None)
            top[name] = [Path(o["source"]["path"]).name for o in response["evidence"]]
        summary = {k: {field: median(r[field] for r in runs) for field in
                       ("elapsed_ms", "model_open_ms", "encode_ms", "write_ms", "peak_mib")}
                   for k, runs in rows.items()}
        report = dict(cpu_count=os.cpu_count(), system=platform.system(), arch=platform.machine(),
                      sha256=hashes, kind=args.kind,
                      files=args.size, medians=summary, runs=rows, top5=top)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
        print(summary, top)
        assert top["before"] and all(v == top["before"] for v in top.values()), top


if __name__ == "__main__":
    main()
