"""Offline Windows regression suite for cold imports, incremental writes and model residency.
Needs staged E5 and SigLIP assets, psutil, Pillow, NumPy. All documents are synthetic.
"""

import argparse
import json
import os
from pathlib import Path
import runpy
import shutil
import sqlite3
from statistics import median
import ctypes
import subprocess
import tempfile
import threading
import time

import psutil

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / ".local/models"
E5 = runpy.run_path(str(Path(__file__).with_name("benchmark-e5-batches.py")))
CLI = E5["DEFAULT_CLI"]


def nvml_reader():
    """Whole first NVIDIA adapter, including other processes. Never attribute it to kb.exe."""
    try:
        lib = ctypes.WinDLL(str(Path(os.environ["SystemRoot"]) / "System32/nvml.dll"))
        handle = ctypes.c_void_p()
        if lib.nvmlInit_v2() or lib.nvmlDeviceGetHandleByIndex_v2(
            0, ctypes.byref(handle)
        ):
            return None

        def used():
            memory = (ctypes.c_ulonglong * 3)()
            if not lib.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(memory)):
                return round(memory[2] / 2**20)
            return 0

        return used
    except (AttributeError, OSError, KeyError):
        return None


GPU = nvml_reader()


class Trial:
    def __init__(self, exe, device, batch=None):
        self.exe = exe
        self.env = dict(os.environ, KB_ONNX_DEVICE=device)
        for key in (
            "KB_ONNX_STATUS_DIR",
            "KB_ORT_PROFILE_DIR",
            "KB_DESKTOP_WORK",
            "KB_E5_BATCH_SIZE",
            "KB_VISION_BATCH_SIZE",
        ):
            self.env.pop(key, None)
        if batch:
            self.env["KB_VISION_BATCH_SIZE"] = str(batch)
        for tool in ("ffmpeg", "ffprobe"):
            binary = next(
                (ROOT / ".tools").glob("ffmpeg*/*/bin/" + tool + ".exe"), None
            )
            if binary:
                self.env.setdefault("KB_" + tool.upper() + "_PATH", str(binary))
        self.proc = None

    def close(self):
        if self.proc:
            self.proc.stdin.close()
            self.proc.wait(timeout=15)
            self.proc.stdout.close()
            self.proc = None

    def run(self, args, resident=False):
        args = list(map(str, args))
        vram = [GPU() if GPU else 0]
        start = time.perf_counter()
        if not resident or not self.proc:
            proc = subprocess.Popen(
                [self.exe, *(["__desktop-index"] if resident else args)],
                env=self.env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
            )
            if resident:
                self.proc = proc
        else:
            proc = self.proc
        launch_ms = round(1000 * (time.perf_counter() - start))
        peak = [0]
        stop = threading.Event()

        def measure():
            try:
                process = psutil.Process(proc.pid)
                while not stop.is_set():
                    peak[0] = max(peak[0], process.memory_info().rss)
                    if GPU:
                        vram.append(GPU())
                    stop.wait(0.025)
            except psutil.Error:
                pass

        monitor = threading.Thread(target=measure, daemon=True)
        monitor.start()
        watchdog = threading.Timer(300, proc.kill)
        watchdog.start()
        try:
            if resident:
                proc.stdin.write(json.dumps(args).encode() + b"\n")
                proc.stdin.flush()
                value = json.loads(proc.stdout.readline())
                assert "ok" in value, value
                body = value["ok"]
            else:
                out, _ = proc.communicate()
                assert not proc.returncode, proc.returncode
                body = json.loads(out)
            return body, {
                "ms": round(1000 * (time.perf_counter() - start)),
                "launch_ms": launch_ms,
                "rss_mib": round(peak[0] / 2**20),
                "adapter_start_mib": vram[0],
                "adapter_peak_mib": max(vram),
            }
        finally:
            watchdog.cancel()
            stop.set()
            monitor.join()


def text_trial(work, device, name, exe, size, edits):
    source = work / "source"
    if not source.exists():
        E5["make_corpus"](source, size, "mixed")
    # Always restore exactly the same corpus and paths before starting the next run.
    first = source / "record-0.md"
    old = first.read_bytes()
    ws = work / (device + "-" + name)
    runner = Trial(exe, device)
    rows = []
    try:
        for i in range(edits + 1):
            if i:
                first.write_text(
                    "Renewable energy storage project confirmed outcome " + str(i),
                    encoding="utf8",
                )
            result, cost = runner.run(
                [
                    "ingest",
                    "--data-dir",
                    ws,
                    "--root",
                    source,
                    "--extensions",
                    "md",
                    "--model-dir",
                    E5["MODEL"],
                ],
                resident=name == "resident",
            )
            assert not result["scan"]["failed_paths"]
            base = ws / "generations" / f"g{result['generation']}"
            stats = json.loads((base / "vector-build.json").read_bytes())
            assert stats["backend"] == (
                "cpu" if device == "cpu" else "dml:" + device
            ), stats
            if i:
                assert stats["encoded"] == 1, stats
                if name != "previous":
                    assert stats["incremental"] and stats["rows_written"] == 1, stats
                    assert not stats["cached_vectors"], stats
            physical = sum(
                f.stat().st_size for f in (base / "vectors").rglob("*") if f.is_file()
            )
            rows.append(
                dict(
                    **cost,
                    **stats,
                    vector_bytes=physical,
                    unshared_bytes=physical - stats.get("linked_bytes", 0),
                )
            )
        if name == "resident":
            # A rejected request must not terminate the pipe or replay any writes.
            proc = runner.proc
            proc.stdin.write(b'["status"]\n')
            proc.stdin.flush()
            assert "error" in json.loads(proc.stdout.readline())
            unchanged, _ = runner.run(
                ["ingest", "--data-dir", ws, "--root", source, "--extensions", "md"],
                resident=True,
            )
            assert unchanged["reused_generation"]
            assert unchanged["generation"] == result["generation"]
            assert all(r["model_open_ms"] < 100 for r in rows[1:]), rows
        runner.close()
        result, _ = runner.run(
            [
                "search",
                E5["QUESTION"],
                "--retrieval-mode",
                "vector",
                "--hops",
                "0",
                "--top-k",
                "5",
                "--data-dir",
                ws,
            ]
        )
        # Different workspace IDs can permute exact ties. Preserve all non-tied ranks.
        top = [
            (Path(hit["source"]["path"]).name, hit["score"])
            for hit in result["evidence"]
        ]
        top.sort(key=lambda item: (-item[1], item[0]))
        assert len(top) == 5 and not result.get("missing_objects"), top
        print(
            device,
            name,
            "cold",
            rows[0]["ms"],
            "edit",
            [r["ms"] for r in rows[1:]],
            "top",
            top,
            flush=True,
        )
        return dict(rows=rows, top=top)
    finally:
        runner.close()
        first.write_bytes(old)


def vision_trial(work, device):
    from PIL import Image, ImageDraw

    src = work / ("pictures-" + device)
    src.mkdir()
    for i, color in enumerate(
        ("red", "blue", "green", "purple", "black", "orange", "yellow", "pink")
    ):
        for n, shape in enumerate(("ellipse", "rectangle", "triangle")):
            image = Image.new("RGB", (224, 224), "white")
            draw = ImageDraw.Draw(image)
            if n == 2:
                draw.polygon([(112, 16), (204, 200), (20, 200)], fill=color)
            else:
                getattr(draw, shape)((18 + i, 18, 206, 206 - i), fill=color)
            image.save(src / f"{color}-{shape}.png")
    model = MODELS / "siglip2-ba1f3b0"
    base = work / ("base-" + device)
    Trial(CLI, device).run(
        [
            "ingest",
            "--data-dir",
            base,
            "--root",
            src,
            "--extensions",
            "png",
            "--embedding",
            "test",
        ]
    )
    results = []
    reference = None
    import numpy as np

    def vectors(ws):
        db = sqlite3.connect(ws / "siglip2-vision-v1.sqlite3")
        try:
            return {
                key: np.frombuffer(data, dtype="<f4")
                for key, data in db.execute("SELECT id,vec FROM vectors")
            }
        finally:
            db.close()

    def measure(runner, batch, mode):
        ws = work / f"images-{device}-{mode}-{batch}"
        shutil.copytree(base, ws)
        value, cost = runner.run(
            ["vision-index", "--model-dir", model, "--data-dir", ws],
            resident=mode != "cold",
        )
        assert not value["failed"] and value["indexed"] == 24, value
        assert value["backend"] == "dml:" + device
        assert value["max_batch"] == batch and not value["batch_retries"]
        assert value["session_reused"] == (mode == "warm")
        current = vectors(ws)
        assert len(current) == 24
        nonlocal reference
        if reference is None:
            reference = current
        assert set(current) == set(reference)
        similarity = min(float(v @ reference[k]) for k, v in current.items())
        # Production must preserve every vector. Keep rejected experiments in the report.
        if mode != "cold" or batch == 1:
            assert similarity > 0.9999, similarity
        results.append(
            dict(
                **value,
                **cost,
                mode=mode,
                min_cosine=similarity,
                passes_quality=similarity > 0.98,
            )
        )
        print(device, mode, batch, cost, "min cosine", similarity, flush=True)

    for batch in [1, 4, 8, 16]:
        measure(Trial(CLI, device, batch), batch, "cold")
    runner = Trial(CLI, device)
    try:
        measure(runner, 1, "initial")
        measure(runner, 1, "warm")
    finally:
        runner.close()
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--size", type=int, default=96)
    parser.add_argument("--edits", type=int, default=3)
    parser.add_argument("--devices", nargs="+", default=["cpu", "0"])
    parser.add_argument("--suite", choices=["text", "vision", "all"], default="all")
    args = parser.parse_args()
    if not __debug__:
        parser.error("regression assertions require Python without -O")
    if args.size < 32 or not 3 <= args.edits <= 7:
        parser.error("use at least 32 documents and 3 to 7 edits before compaction")
    if args.suite == "vision" and not any(d != "cpu" for d in args.devices):
        parser.error("the SigLIP sweep needs a GPU device")
    (ROOT / ".local").mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="index-worker-", dir=ROOT / ".local"))
    print(work, flush=True)
    output = {}
    for device in args.devices:
        if args.suite != "vision":
            trials = [("cold", CLI), ("resident", CLI)]
            if args.previous:
                trials.insert(0, ("previous", args.previous.resolve()))
            reference = None
            for name, exe in trials:
                result = text_trial(work, device, name, exe, args.size, args.edits)
                if reference is None:
                    reference = result["top"]
                assert [p for p, _ in reference] == [p for p, _ in result["top"]]
                assert all(
                    abs(a - b) < 1e-5
                    for (_, a), (_, b) in zip(reference, result["top"])
                )
                output[device + "-" + name] = result
                (work / "metrics.json").write_text(json.dumps(output, indent=2))

            def edit_times(name, key):
                return median(r[key] for r in output[device + "-" + name]["rows"][1:])

            # A relative check on the same machine avoids a fixed hardware-dependent SLA.
            assert edit_times("resident", "ms") < edit_times("cold", "ms")
            assert edit_times("resident", "unshared_bytes") < edit_times(
                "resident", "vector_bytes"
            )
        if args.suite != "text" and device != "cpu":
            output["vision-" + device] = vision_trial(work, device)
            (work / "metrics.json").write_text(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
