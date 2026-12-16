"""Isolated E5 timing and reuse checks. Requires a staged kb.exe and local E5 weights."""
import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / ".local/models/multilingual-e5-small"
DEFAULT_CLI = ROOT / "target/release/kb.exe"
QUESTION = "What were the outcomes of the renewable energy storage project?"
SUBJECTS = ("a renewable energy storage project", "a searchable document index",
            "a historic music archive")


def make_corpus(directory, size, kind):
    directory.mkdir()
    for i in range(size):
        subject = SUBJECTS[i % len(SUBJECTS)]
        phases = dict(bulk=12, short=0, mixed=(1, 2, 5, 7, 9, 16, 26, 45)[i % 8])[kind]
        text = f"Review number {i} concerns {subject}. " + "".join(
            f"Phase {j} documents the scope of {subject}, owners and outcomes. "
            for j in range(phases))
        (directory / f"record-{i}.md").write_text(text, encoding="utf8")


def run(exe, args, device, batch):
    env = dict(os.environ, KB_ONNX_DEVICE=device)
    for name in ("KB_E5_BATCH_SIZE", "KB_ORT_PROFILE_DIR", "KB_ONNX_STATUS_DIR", "KB_DESKTOP_WORK"):
        env.pop(name, None)
    if batch is not None:
        env["KB_E5_BATCH_SIZE"] = str(batch)
    start = time.perf_counter()
    with subprocess.Popen([exe, *args], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        spawned = time.perf_counter()
        try:
            stdout, stderr = proc.communicate(timeout=600)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
        end = time.perf_counter()
        if proc.returncode:
            raise RuntimeError(stderr.decode("utf8", "replace")[-1000:])
    return json.loads(stdout), round(1000 * (end - start)), round(1000 * (spawned - start))


def index(exe, source, workspace, device, batch):
    result, elapsed, spawn_ms = run(exe, ["ingest", "--data-dir", workspace, "--root", source,
                               "--extensions", "md", "--model-dir", MODEL], device, batch)
    assert not result["scan"]["failed_paths"]
    path = workspace / "generations" / f'g{result["generation"]}' / "vector-build.json"
    stats = json.loads(path.read_bytes())
    if stats.get("backend") and stats["encoded"]:
        expected = "cpu" if device == "cpu" else "dml:" + device
        assert stats["backend"] == expected, stats
    return dict(elapsed_ms=elapsed, spawn_ms=spawn_ms, **stats)


def verify(exe, source, reference, workspace, device):
    def search(ws):
        result, _, _ = run(exe, ["search", QUESTION, "--retrieval-mode", "vector",
                              "--hops", "0", "--top-k", "5", "--data-dir", ws], "cpu", None)
        return [Path(hit["source"]["path"]).name for hit in result["evidence"]]
    old, new = search(reference), search(workspace)
    assert old and old == new, (old, new)
    (source / "copy.md").write_bytes((source / "record-0.md").read_bytes())
    duplicate = index(exe, source, workspace, device, None)
    assert duplicate["encoded"] == 0 and duplicate["calls"] == 0, duplicate
    (source / "copy.md").write_text("A new glossary entry for the Atlas project.", encoding="utf8")
    delta = index(exe, source, workspace, device, None)
    assert delta["encoded"] == delta["calls"] == 1 and delta["reused"] > 0, delta
    return dict(top5=new, duplicate=duplicate, delta=delta)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", type=Path, default=DEFAULT_CLI)
    parser.add_argument("--before", type=Path, help="Optional staged pre-batch CLI")
    parser.add_argument("--device", default="0")
    parser.add_argument("--size", type=int, default=96)
    parser.add_argument("--kind", choices=["bulk", "mixed", "short"], default="bulk")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--sweep", action="store_true")
    parser.add_argument("--output", type=Path)
    opts = parser.parse_args()
    if not 6 <= opts.size <= 2048 or not 1 <= opts.repeats <= 10:
        parser.error("Use 6 to 2048 files and 1 to 10 repeats.")
    plans = {"cpu": (opts.exe, "cpu", None), "gpu-1": (opts.exe, opts.device, 1)}
    if opts.before:
        plans["old-cpu"] = (opts.before, "cpu", None)
        plans["old-gpu"] = (opts.before, opts.device, None)
    if opts.sweep:
        for rows in (2, 4, 8, 16, 32, 64):
            plans["gpu-" + str(rows)] = (opts.exe, opts.device, rows)
    plans["gpu-auto"] = (opts.exe, opts.device, None)
    runs = {name: [] for name in plans}
    with tempfile.TemporaryDirectory(dir=ROOT / ".local", prefix="e5-run-") as scratch:
        root = Path(scratch)
        source = root / "corpus"
        make_corpus(source, opts.size, opts.kind)
        for rep in range(opts.repeats):
            # Reverse the order to reduce bias from initial disk and driver warm-up.
            for name in (reversed(plans) if rep % 2 else plans):
                exe, device, batch = plans[name]
                result = index(exe, source, root / f"{name}-{rep}", device, batch)
                runs[name].append(result)
                print(rep, name, result, flush=True)
        checks = verify(opts.exe, source, root / ("old-gpu-0" if opts.before else "gpu-1-0"),
                        root / "gpu-auto-0", opts.device)
        medians = {k: statistics.median(r["elapsed_ms"] for r in v) for k, v in runs.items()}
        summary = dict(files=opts.size, kind=opts.kind, median_ms=medians, runs=runs, checks=checks)
        print("PASS", medians, checks["top5"])
        if opts.output:
            opts.output.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
