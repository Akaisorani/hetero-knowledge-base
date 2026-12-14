"""Physical mixed-source test, with a bounded disposable directory. Requires FFmpeg, Pillow and psutil."""

import argparse
import json
import os
import math
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
import psutil
from PIL import Image, ImageDraw


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kb", type=Path, default=Path("target/release/kb.exe"))
    ap.add_argument(
        "--model", type=Path, default=Path(".local/models/multilingual-e5-small")
    )
    ap.add_argument("--ffmpeg", type=Path, required=True)
    ap.add_argument("--gib", type=int, choices=[1, 100], default=1)
    ap.add_argument("--repeats", type=int, choices=[1, 10, 20], default=1)
    args = ap.parse_args()
    ff = args.ffmpeg.resolve(strict=True)
    env = dict(
        os.environ,
        KB_FFMPEG_PATH=str(ff),
        KB_FFPROBE_PATH=str(ff.with_name("ffprobe" + ff.suffix)),
    )
    env.pop("KB_OCR_TESSERACT", None)
    peak = tree_peak = 0

    def run(*cmd):
        nonlocal peak, tree_peak
        with tempfile.TemporaryFile() as log, tempfile.TemporaryFile() as output:
            with subprocess.Popen(
                [args.kb, *cmd], env=env, stdout=output, stderr=log
            ) as child:
                proc = psutil.Process(child.pid)
                while child.poll() is None:
                    try:
                        rss = proc.memory_info().rss
                        peak = max(peak, rss)
                        for sub in proc.children(recursive=True):
                            try:
                                rss += sub.memory_info().rss
                            except psutil.NoSuchProcess:
                                pass
                        tree_peak = max(tree_peak, rss)
                    except psutil.NoSuchProcess:
                        child.wait()
                        break
                    time.sleep(0.05)
                if child.returncode:
                    log.seek(0)
                    raise RuntimeError(log.read().decode(errors="replace")[-900:])
                output.seek(0)
                return json.load(output)

    Path(".local").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=".local", prefix="mixed-scale-") as folder:
        root = Path(folder).resolve()
        assert shutil.disk_usage(root).free > (args.gib + 30) * 2**30
        src = root / "src"
        src.mkdir()
        ws = root / "workspace"
        count = 10 if args.gib == 100 else 1
        frames = (args.gib * 2**30 // count) // (2048 * 1024 * 3) + 1
        for i in range(count):
            file = src / f"meeting{i}.mov"
            subprocess.run(
                [
                    ff,
                    "-nostdin",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    f"color=c=0x{0x3355AA + 101 * i:06x}:s=2048x1024:r=60",
                    "-frames:v",
                    str(frames),
                    "-c:v",
                    "rawvideo",
                    "-pix_fmt",
                    "rgb24",
                    "-threads",
                    "1",
                    file,
                ],
                check=True,
            )
            assert file.stat().st_size >= frames * 2048 * 1024 * 3
            file.with_suffix(".srt").write_text(
                f"1\n00:00:00,100 --> 00:00:01,900\nMEETING_{i}_BIRCH approved note.\n",
                encoding="utf8",
            )
            print("media", i + 1, file.stat().st_size, flush=True)
        for i in range(120):
            (src / f"spec{i}.md").write_text(
                f"# Design SPEC_{i}_ZINC\nDecision: pair review required.",
                encoding="utf8",
            )
        for i in range(6):
            img = Image.new("RGB", (800, 600), "white")
            ImageDraw.Draw(img).text((100, 120), f"Project {i}", fill="black")
            img.save(src / f"chart{i}.png")
            img.save(src / f"report{i}.pdf")
        (src / "ledger.csv").write_text("id,owner\nARCHIVE_ZINC,guest", encoding="utf8")
        started = time.monotonic()
        sid = run(
            "large-source",
            "register",
            ws,
            src,
            "mov,md,pdf,png,csv",
            args.model.resolve(),
            "--files-per-part",
            "32",
        )["source_id"]
        first = run("large-source", "scan", ws, sid, "--steps", "1")
        assert first["remaining"] > 0
        result = run("large-source", "scan", ws, sid)
        elapsed = time.monotonic() - started
        print(
            "scan",
            result["files"],
            result["objects"],
            result["report"]["read_bytes"],
            flush=True,
        )
        assert (
            result["report"]["read_bytes"] >= args.gib * 2**30
            and result["report"]["failed_paths"] == 0
        ), result["report"]
        assert result["files"] == 133 + count, result

        def find(query):
            found = run(
                "search",
                query,
                "--data-dir",
                ws,
                "--source-id",
                sid,
                "--retrieval-mode",
                "lexical",
                "--top-k",
                "1",
                "--limit",
                "1",
                "--hops",
                "0",
            )
            return found["evidence"][0]

        lookups = []
        refs = {}
        for query in ["SPEC_73_ZINC", "MEETING_0_BIRCH", "ARCHIVE_ZINC"]:
            obj = find(query)
            refs[query] = obj["object_id"]
            ref = run(
                "evidence",
                "--object-id",
                obj["object_id"],
                "--file-version",
                str(obj["source"]["version"]),
                "--data-dir",
                ws,
            )
            assert (
                ref["status"] == "current"
                and query in ref["text"]
                and ref["source"]["source_id"] == sid
            )
        for _ in range(args.repeats):
            for query, expected in refs.items():
                t = time.monotonic()
                assert find(query)["object_id"] == expected
                lookups.append(round((time.monotonic() - t) * 1000, 2))
        lookups.sort()
        (src / "spec73.md").write_text("SPEC_73_ZINC revised", encoding="utf8")
        update_started = time.monotonic()
        refresh = run("large-source", "scan", ws, sid, "--refresh")
        assert refresh["report"]["read_files"] == 1, refresh
        print(
            json.dumps(
                dict(
                    status="PASS",
                    files=result["files"],
                    read_bytes=result["report"]["read_bytes"],
                    objects=result["objects"],
                    parts=result["published"],
                    peak_worker_rss=peak,
                    peak_process_tree_rss=tree_peak,
                    refresh_seconds=round(time.monotonic() - update_started, 2),
                    warm_lexical_samples=len(lookups),
                    warm_lexical_p50_ms=lookups[math.ceil(len(lookups) * 0.50) - 1],
                    warm_lexical_p95_ms=lookups[math.ceil(len(lookups) * 0.95) - 1],
                    scan_seconds=round(elapsed, 2),
                    workspace_bytes=sum(
                        f.stat().st_size for f in ws.rglob("*") if f.is_file()
                    ),
                    refresh_files=1,
                    verified=3,
                )
            )
        )


if __name__ == "__main__":
    main()
