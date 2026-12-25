"""Benchmark isolated, fresh CPU imports. Only input files enter the source.

Read and parse intervals come from the CLI's first progress event for each stage.
Parse includes source reconciliation and relationship construction. Test embeddings
isolate parser costs. Supply --model-dir to include local E5 CPU inference.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
from statistics import median
import subprocess
import tempfile
from threading import Event, Thread, Timer
import time
from zipfile import ZipFile, ZIP_DEFLATED

try:
    import psutil
except ImportError:
    psutil = None


def corpus(source, count, lines):
    source.mkdir()
    for i in range(count):
        name = source / f"policy-{i:05}"
        if i % 20 == 0:
            text = "".join(f"<p><r><t>Procedure {i} review point {j}</t></r></p>" for j in range(lines))
            with ZipFile(name.with_suffix(".docx"), "w", ZIP_DEFLATED) as archive:
                archive.writestr("word/document.xml", f"<document><body>{text}</body></document>")
        elif i % 20 == 1:
            name.with_suffix(".csv").write_text(
                "batch,cost\n" + "".join(f"{i}-{j},{i * j}\n" for j in range(lines)), encoding="utf8")
        elif i % 5 == 2:
            name.with_suffix(".md").write_text(
                f"# Release procedure {i}\n" + "".join(
                    f"Step {j} requires approval from group {i} before dispatch.\n" for j in range(lines)),
                encoding="utf8")
        else:
            marker = "# QUARTZREVIEW\n" if i == 3 else ""
            name.with_suffix(".py").write_text(
                marker + "".join(
                    f"if amount > {i + j} and status != 'revoked':\n    approval[{j}] = group[{i}]\n"
                    for j in range(lines)), encoding="utf8")
    (source / "secrets.json").write_text('{"label":"INGESTCANARY"}', encoding="utf8")


def run(exe, source, data, count, model, threads):
    env = dict(os.environ, KB_SCAN_PROGRESS="1", KB_ONNX_DEVICE="cpu")
    for key in ("KB_DESKTOP_WORK", "KB_SCAN_THREADS", "KB_ONNX_STATUS_DIR", "KB_ORT_PROFILE_DIR"):
        env.pop(key, None)
    if threads:
        env["KB_SCAN_THREADS"] = str(threads)
    args = [exe, "ingest", "--root", source, "--data-dir", data]
    args += ["--model-dir", model] if model else ["--embedding", "test"]
    stages = {}
    stopped = Event()
    peak = 0

    def sample(pid):
        nonlocal peak
        if psutil is None:
            return
        try:
            process = psutil.Process(pid)
            while not stopped.wait(0.02):
                info = process.memory_info()
                peak = max(peak, getattr(info, "peak_wset", info.rss))
        except psutil.Error:
            pass

    start = time.perf_counter()
    with tempfile.TemporaryFile() as out, subprocess.Popen(
            args, env=env, stdout=out, stderr=subprocess.PIPE) as proc:
        spawned = time.perf_counter()
        timeout = Timer(900, proc.kill)
        sampler = Thread(target=sample, args=(proc.pid,))
        sampler.start()
        timeout.start()
        try:
            messages = []
            for line in proc.stderr:
                if line.startswith(b"KB_SCAN_PROGRESS "):
                    stages.setdefault(json.loads(line.split(b" ", 1)[1])["stage"], time.perf_counter())
                else:
                    messages.append(line)
            if proc.wait():
                raise RuntimeError(b"".join(messages[-10:]).decode("utf8", "replace"))
            end = time.perf_counter()
        finally:
            timeout.cancel()
            stopped.set()
            sampler.join()
        out.seek(0)
        result = json.load(out)
    scan = result["scan"]
    if scan["failed_paths"] or scan["indexed"] != count or scan["added"] != count:
        raise AssertionError(scan)
    path = data / "generations" / f'g{result["generation"]}' / "vector-build.json"
    build = json.loads(path.read_bytes())
    if model and build["backend"] != "cpu":
        raise AssertionError(build)
    for query, wanted in (("QUARTZREVIEW", ["policy-00003.py"]), ("INGESTCANARY", [])):
        reply = subprocess.check_output(
            [exe, "search", query, "--data-dir", data, "--retrieval-mode", "lexical", "--hops", "0"],
            env=env, timeout=120)
        evidence = json.loads(reply)["evidence"]
        hits = sorted({Path(hit["source"]["path"]).name for hit in evidence})
        if hits != wanted:
            raise AssertionError((query, hits, wanted))
        if wanted and not any(query in hit["excerpt"] for hit in evidence):
            raise AssertionError("matched file lacked the expected evidence")

    def elapsed(a, b):
        return round((stages[b] - stages[a]) * 1000, 2)

    return dict(files=scan["indexed"], objects=result["objects"], read_bytes=scan["read_bytes"],
                failed_paths=scan["failed_paths"], sampled_peak_mib=round(peak / 2**20, 2) if peak else None,
                spawn_ms=round((spawned - start) * 1000, 2), indexing_ms=elapsed("discover", "complete"),
                discover_ms=elapsed("discover", "read"), read_ms=elapsed("read", "parse"),
                parse_relations_ms=elapsed("parse", "publish"), scan_ms=elapsed("discover", "publish"),
                vectors_ms=build["total_ms"], encode_ms=build["encode_ms"],
                publish_ms=elapsed("publish", "complete"), total_ms=round((end - start) * 1000, 2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--before", type=Path)
    parser.add_argument("--threads", type=int, nargs="+", default=[1, 0], help="0 selects automatic")
    parser.add_argument("--size", type=int, default=256)
    parser.add_argument("--lines", type=int, default=48)
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if min(args.threads) < 0 or args.size < 4 or args.lines < 1 or args.repeats < 1:
        parser.error("Use at least 4 files, 1 line, 1 repetition and non-negative thread counts.")
    plans = {"before": (args.before, 0)} if args.before else {}
    plans.update({f"threads-{n or 'auto'}": (args.exe, n) for n in args.threads})
    results = {key: [] for key in plans}
    expected = None
    with tempfile.TemporaryDirectory(prefix="kb-cpu-") as temporary:
        source = Path(temporary) / "input"
        corpus(source, args.size, args.lines)
        # Equalize the input file cache. A newly created directory can incur
        # first-read costs before any of the worker settings are compared.
        for file in source.iterdir():
            file.read_bytes()
        for rep in range(args.repeats):
            for name in (reversed(plans) if rep % 2 else plans):
                exe, threads = plans[name]
                with tempfile.TemporaryDirectory(dir=temporary) as root:
                    row = run(exe.resolve(), source, Path(root) / "db", args.size, args.model_dir, threads)
                counts = row["objects"], row["read_bytes"]
                if expected is not None and counts != expected:
                    raise AssertionError((counts, expected))
                expected = counts
                results[name].append(row)
                print(rep, name, row, flush=True)
    medians = {name: {k: median(r[k] for r in rows) for k in rows[0] if all(r[k] is not None for r in rows)}
               for name, rows in results.items()}
    print("PASS", medians)
    if args.output:
        binaries = {"candidate": args.exe}
        if args.before:
            binaries["before"] = args.before
        hashes = {}
        for name, path in binaries.items():
            digest = hashlib.sha256()
            with path.open("rb") as reader:
                for chunk in iter(lambda: reader.read(1024 * 1024), b""):
                    digest.update(chunk)
            hashes[name] = digest.hexdigest()
        args.output.write_text(json.dumps(dict(
            model="e5" if args.model_dir else "test", lines=args.lines, input_warmed=True,
            system=platform.system(), arch=platform.machine(), exe_sha256=hashes,
            logical_cpus=os.cpu_count(), medians=medians, runs=results), indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
