"""Frozen software holdout with typed gold evidence and original-file readback."""
import argparse
import base64
from collections import Counter
import importlib.util
import io
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

from PIL import Image, ImageDraw

spec = importlib.util.spec_from_file_location("media_bench", Path(__file__).with_name("benchmark-mixed-media.py"))
media = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = media
spec.loader.exec_module(media)

CASES = (
    ("Alder cryostat", "maximum pressure", "16 kilopascals", "air pocket", "purple", (167, 51, 201), "triangle"),
    ("Mica spectrometer", "calibration interval", "42 minutes", "loose fiber", "yellow", (228, 195, 54), "circle"),
    ("Garnet mixer", "rotation limit", "73 rotations", "damaged bearing", "green", (45, 188, 102), "rectangle"),
    ("Nimbus relay", "minimum hold time", "28 seconds", "harness clamp", "orange", (231, 112, 35), "triangle"),
    ("Lotus pump", "recovery window", "34 minutes", "check valve", "blue", (44, 127, 225), "circle"),
    ("Cobalt sampler", "release temperature", "67 degrees", "missing gasket", "pink", (226, 78, 142), "rectangle"),
)

REPLICATION = (
    ("Orchid turbine", "minimum flow", "19 liters", "split coupling", "red", (221, 55, 68), "circle"),
    ("Saffron scanner", "retry interval", "51 seconds", "shield connector", "cyan", (48, 199, 206), "triangle"),
    ("Falcon chiller", "maximum temperature", "82 degrees", "sealed vent", "gold", (231, 165, 33), "rectangle"),
    ("Willow collector", "settle duration", "36 minutes", "crossed hoses", "violet", (143, 72, 213), "circle"),
)


def corpus(root, ffmpeg, sample):
    source = root / "source"
    source.mkdir()
    speech, cases = {}, []
    for index, (topic, setting, value, cause, color, rgb, shape) in enumerate(sample):
        key = 3100 + index * 13
        document, audio, video = f"{key}.md", f"{key+1}.wav", f"{key+2}.mp4"
        (source / document).write_text(f"The final approved {setting} for the {topic} is {value}.\n"
                                      "The old configuration was withdrawn after the trial.", encoding="utf-8")
        speech[audio] = f"We finished checking the {topic}. The root cause was a {cause}. Please tell maintenance."
        speech[f"{key+3}.wav"] = f"The {topic} was mentioned at the planning meeting. The check has not started."
        (source / f"{key+4}.md").write_text(f"Preliminary scope for the {topic}: review the {setting} after procurement.",
                                            encoding="utf-8")
        screen = Image.new("RGB", (360, 200), "#262c39")
        draw = ImageDraw.Draw(screen)
        if shape == "triangle":
            draw.polygon([(255, 40), (312, 156), (198, 156)], fill=rgb)
        elif shape == "circle":
            draw.ellipse((209, 52, 305, 148), fill=rgb)
        else:
            draw.rectangle((204, 55, 312, 145), fill=rgb)
        still = root / "still.png"
        screen.save(still)
        subprocess.run([str(ffmpeg), "-v", "error", "-f", "lavfi", "-i", "color=gray:s=360x200:r=8:d=3",
                        "-loop", "1", "-framerate", "8", "-t", "7", "-i", str(still),
                        "-filter_complex", "[0:v]setsar=1[a];[1:v]format=yuv420p,setsar=1[b];[a][b]concat=n=2:v=1:a=0",
                        "-c:v", "mpeg4", str(source / video)], check=True, timeout=30)
        (source / f"{key+5}.md").write_text(f"{topic} field test. Right-side {color} {shape} on the console during the final check. "
                                            f"[Archived clip]({video})", encoding="utf-8")
        cases.append((topic, f"For the {topic}, what {setting} was signed off, what did the operator say caused the failure, "
                      f"and which moment in the console video displays a {color} {shape} on the right?",
                      ((document, "text", value), (audio, "audio", cause), (video, "frame", rgb))))
    media.make_voices(source, speech)
    return source, cases


def main():
    parser = argparse.ArgumentParser()
    for name in ("old", "new", "ffmpeg", "whisper-cli", "whisper-model", "e5", "fixed", "key-file", "output"):
        parser.add_argument("--" + name, type=lambda path: Path(path).resolve(), required=True)
    parser.add_argument("--replication", action="store_true")
    parser.add_argument("--baseline-report", type=Path,
                        help="reuse old local and visual controls from the same frozen sample")
    args = parser.parse_args()
    env = {**os.environ, "KB_FFMPEG_PATH": str(args.ffmpeg),
           "KB_FFPROBE_PATH": str(args.ffmpeg.with_name("ffprobe.exe")),
           "KB_WHISPER_CLI": str(args.whisper_cli), "KB_WHISPER_MODEL": str(args.whisper_model),
           "KB_WHISPER_LANGUAGE": "en"}
    env.pop("KB_OCR_TESSERACT", None)
    with tempfile.TemporaryDirectory(prefix="kb-new-mixed-holdout-") as temp:
        folder = Path(temp)
        sample = REPLICATION if args.replication else CASES
        source, cases = corpus(folder, args.ffmpeg, sample)
        workspace = folder / "workspace"

        def run(kb, *cmd):
            start = time.perf_counter()
            out = subprocess.run([str(kb), *map(str, cmd), "--data-dir", str(workspace)],
                                 env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=210)
            if out.returncode:
                raise RuntimeError(out.stderr)
            return json.loads(out.stdout), round(time.perf_counter() - start, 3)

        scan, _ = run(args.new,"ingest","--root",source,"--model-dir",args.e5,"--extensions","md,wav,mp4")
        assert not scan["scan"]["failed_paths"], scan["scan"]
        visual, _ = run(args.new,"vision-index","--model-dir",args.fixed)
        assert not visual["failed"], visual
        records = []
        variants = {"local":(args.old,"off"), "old_visual":(args.old,"visual"),
                    "new_text":(args.new,"text"),"new_visual":(args.new,"visual")}
        baseline = {} if args.baseline_report is None else {
            case["name"]: case for case in json.loads(args.baseline_report.read_text(encoding="utf-8"))["cases"]
        }
        verified = {}
        for n, (topic, question, targets) in enumerate(cases):
            row = {"name":topic,"question":question}
            modes = list(variants)[n%4:] + list(variants)[:n%4]
            for mode in modes:
                if baseline and mode in ("local","old_visual"):
                    assert baseline[topic]["question"] == question
                    row[mode] = baseline[topic][mode]
                    continue
                kb, share = variants[mode]
                result, elapsed = run(kb,"multimodal-search","--query",question,"--top-k",8,
                                      "--graph","all","--model-dir",args.fixed,"--llm",share,
                                      "--key-file",args.key_file,"--llm-model","deepseek-flash","--protocol","responses")
                stats, evidence = result["stats"], result["evidence"]
                assert stats.get("llm_calls",0) <= 2 and len(evidence) <= 8
                for hit in evidence:
                    ref = (hit["object_id"],hit["source"]["version"])
                    if ref not in verified:
                        reference, _ = run(args.new,"evidence","--object-id",ref[0],"--file-version",ref[1])
                        assert reference["status"] == "current" and reference["source"] == hit["source"], ref
                        verified[ref] = reference["text"].encode("utf-8")
                    excerpt = verified[ref][hit["excerpt_start_byte"]:hit["excerpt_end_byte"]]
                    assert excerpt.decode("utf-8") == hit["excerpt"], (ref, hit["method"])
                    for step in hit.get("path",[]):
                        relation, _ = run(args.new,"evidence","--object-id",step["evidence_id"],
                                          "--file-version",step["evidence_version"])
                        assert relation["status"] == "current"
                ranks = []
                for file, kind, fact in targets:
                    rank = None
                    for index, hit in enumerate(evidence, 1):
                        src = hit["source"]
                        if Path(src["path"]).name != file:
                            continue
                        locator = src.get("visual") or {}
                        if kind == "text" and not locator and fact.casefold() in hit["excerpt"].casefold():
                            rank = index
                        elif kind == "audio" and locator.get("type") == "transcript" and fact.casefold() in hit["excerpt"].casefold():
                            audio, _ = run(args.new,"audio-evidence","--object-id",hit["object_id"],"--file-version",src["version"])
                            assert base64.b64decode(audio["audio_base64"]).startswith(b"RIFF")
                            rank = index
                        elif kind == "frame" and locator.get("type") == "video_frame" and locator["timestamp_ms"] >= 3000:
                            frame, _ = run(args.new,"visual-evidence","--object-id",hit["object_id"],"--file-version",src["version"])
                            with Image.open(io.BytesIO(base64.b64decode(frame["image_base64"]))) as picture:
                                pixel = picture.convert("RGB").getpixel((int(picture.width*.71), picture.height//2))
                            if sum(abs(x-y) for x,y in zip(pixel,fact)) <= 45:
                                rank = index
                        if rank:
                            break
                    ranks.append(rank)
                row[mode] = {"ranks":ranks,"stats":stats,"wall_s":elapsed}
            records.append(row)
            print(json.dumps(row,ensure_ascii=False),flush=True)
        metrics = {}
        for mode in variants:
            timing = sorted(row[mode]["wall_s"] for row in records)
            metrics[mode] = {
                "recall":{k:sum(rank is not None and rank<=k for row in records for rank in row[mode]["ranks"]) for k in (3,5,8)},
                "complete8":sum(all(row[mode]["ranks"]) for row in records),
                "wall_median_s":round(statistics.median(timing),3),"wall_max_s":timing[-1],
                "status":dict(Counter(row[mode]["stats"]["rerank_status"] for row in records)),
            }
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps({"gold":len(cases)*3,"metrics":metrics,"cases":records,
                                           "verified_originals":len(verified)},ensure_ascii=False,indent=2),encoding="utf-8")


if __name__ == "__main__":
    main()
