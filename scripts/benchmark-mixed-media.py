"""Evaluate evidence retrieval locally on MOSAIC and software-work fixtures."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
from shutil import copyfile
import statistics
import subprocess
import time
from urllib.parse import quote

from PIL import Image, ImageDraw


MOSAIC_REV = "c4567178d7430d87484db1ab207f5c8aaa26199a"
MOSAIC_URL = f"https://huggingface.co/datasets/gzone0111/MOSAIC/resolve/{MOSAIC_REV}/"
MOSAIC_ITEMS = (0, 1, 6, 8, 11, 12)
WINDOW = 24
MEDIA_TYPES = {
    "audio": "transcript",
    "image": "image",
    "video": "video_frame",
}
IMAGE_SUFFIX = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}


@dataclass(frozen=True)
class Target:
    file: str
    kind: str
    phrase: str = ""
    time_ms: int | None = None

    def matches(self, hit):
        source = hit["source"]
        visual = source.get("visual") or {}
        if self.kind == "chat":
            kind = "chat" if source.get("message") or hit.get("message") else "text"
        else:
            kind = visual.get("type", "text")
        if Path(source["path"]).name != self.file or kind != self.kind:
            return False
        if self.time_ms is not None:
            if not visual.get("start_ms", -1) <= self.time_ms <= visual.get("end_ms", -1):
                return False
        return self.phrase.casefold() in hit["excerpt"].casefold()


@dataclass(frozen=True)
class Case:
    label: str
    question: str
    targets: tuple[Target, ...]


def download(folder, relative):
    # Keep the source copy out of the indexed corpus, with neutral filenames in the corpus.
    cached = folder / (hashlib.sha256(relative.encode()).hexdigest()[:20] + PurePosixPath(relative).suffix)
    if cached.is_file():
        return cached
    partial = cached.with_suffix(cached.suffix + ".part")
    subprocess.run(
        ["curl.exe", "--fail", "--silent", "--show-error", "--location",
         "--retry", "2", "--retry-delay", "2", "--connect-timeout", "20", "--max-time", "150",
         "--output", str(partial), MOSAIC_URL + quote(relative, safe="/")],
        check=True, timeout=490,
    )
    partial.replace(cached)
    return cached


def media_path(attachment):
    suffix = (attachment.get("media_path") or "").partition("/clean_output/media/")[2]
    if not suffix:
        return None
    path = PurePosixPath(suffix)
    if path.is_absolute() or ".." in path.parts or path.suffix.lower() not in {
        ".png", ".jpg", ".jpeg", ".webp", ".mp3", ".wav", ".m4a", ".mp4", ".webm",
    }:
        raise ValueError(f"invalid MOSAIC attachment path {suffix}")
    return "dataset/media/" + suffix


def mosaic_corpora(root, cache, linked=False):
    cache.mkdir(parents=True, exist_ok=True)
    manifest = download(cache, "dataset/stage2_human_filtered/stage2_with_media_0083bb89.json")
    items = json.loads(manifest.read_text(encoding="utf-8"))["items"]
    selected = [items[index] for index in MOSAIC_ITEMS]
    paths = {
        path
        for item in selected for session in item["haystack_sessions"] for message in session["messages"]
        if (path := media_path(message.get("multimodal_content") or {}))
    }
    with ThreadPoolExecutor(max_workers=8) as pool:
        assets = dict(zip(sorted(paths), pool.map(lambda path: download(cache, path), sorted(paths))))
    print(f"MOSAIC: {len(selected)} full histories, {len(assets)} distinct native media files", flush=True)
    for index, item in zip(MOSAIC_ITEMS, selected):
        base = root / f"mosaic-{index:02d}"
        source = base / "source"
        source.mkdir(parents=True)
        needed = {plan["fact_key"]: plan["modality"] for plan in item["evidence_plan"]
                  if plan["required_for_answer"]}
        targets = {}
        number = 8000
        for session in item["haystack_sessions"]:
            for message in session["messages"]:
                number += 1
                fact = message.get("fact_key")
                attachment = message.get("multimodal_content") or {}
                path = media_path(attachment)
                if path:
                    asset = assets[path]
                    suffix = asset.suffix
                    # Some released PNG paths contain JPEG bytes. Use the original encoding.
                    if attachment["modality"] == "image":
                        with Image.open(asset) as picture:
                            suffix = IMAGE_SUFFIX[picture.format]
                    name = f"{number:06d}-a{suffix}"
                    copyfile(asset, source / name)
                    if needed.get(fact) == attachment["modality"]:
                        assert fact not in targets, (item["question_id"], fact)
                        targets[fact] = Target(name, MEDIA_TYPES[attachment["modality"]])
                content = message.get("content")
                if isinstance(content, str) and content.strip() and message.get("role") in ("user", "assistant"):
                    if linked and path:
                        content += f"\n\n[Conversation attachment]({name})"
                    name = f"{number:06d}-t.md"
                    (source / name).write_text(content, encoding="utf-8")
                    if needed.get(fact) == "text":
                        assert fact not in targets, (item["question_id"], fact)
                        targets[fact] = Target(name, "text")
        assert targets.keys() == needed.keys(), (item["question_id"], needed, targets)
        yield base, (source,), [Case(item["question_id"], item["question"], tuple(targets.values()))]


def make_voices(records, speech):
    shell = """
Add-Type -AssemblyName System.Speech
$voice = [System.Speech.Synthesis.SpeechSynthesizer]::new()
$english = $voice.GetInstalledVoices() | Where-Object {$_.VoiceInfo.Culture.Name -eq 'en-US'} | Select-Object -First 1
$voice.SelectVoice($english.VoiceInfo.Name)
$recordings = Get-Content -LiteralPath $env:KB_MIXED_VOICE_MANIFEST -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($entry in $recordings) {
    $voice.SetOutputToWaveFile($entry.path)
    $voice.Speak($entry.text)
}
$voice.Dispose()
"""
    manifest = records.parent / "recordings.json"
    manifest.write_text(json.dumps([{"path": str(records / name), "text": text}
                                    for name, text in speech.items()]), encoding="utf-8")
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", shell],
                   env={**os.environ, "KB_MIXED_VOICE_MANIFEST": str(manifest)},
                   check=True, timeout=50, capture_output=True)


def draw_picture(path, style, variant):
    import numpy as np
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    random = np.random.default_rng(97 + variant)
    if style == "screen":
        image = Image.new("RGB", (4080, 880), "#1a232e")
        draw = ImageDraw.Draw(image)
        draw.rectangle((30, 34, 4050, 112), fill="#536376")
        for side in range(2):
            x = 100 + 2000 * side
            if side == 1 and variant == 0:
                points = [(x+i*10, 710-int(430*np.exp(-((i-120)/11)**2))) for i in range(180)]
                draw.line(points, fill="#53de80", width=15)
            else:
                for row in range(16):
                    y = 170 + 40 * row
                    width = int(random.integers(250, 1250))
                    draw.rectangle((x, y, x+width, y+12), fill=("#77b3e2", "#e1878d", "#efd275")[row%3])
        image.save(path)
        return
    fig, axis = plt.subplots(figsize=(12, 6))
    if style == "box":
        values = [random.normal(3*i, 1+i/2, 160) for i in range(1, 6)]
        if variant == 0:
            values[-1] = np.r_[values[-1], 32, 36]
        axis.boxplot(values, orientation="horizontal" if variant == 0 else "vertical",
                     patch_artist=True, boxprops={"facecolor": "#367eb1" if variant == 0 else "#e49643"})
    elif style == "waterfall":
        changes = [2, 4, -1, 3, -2, 5, -4] if variant == 0 else [2, 4, 1, 3, 2, 5, 4]
        axis.bar(range(len(changes)), changes, bottom=np.r_[0, np.cumsum(changes[:-1])],
                 color=["#2f9c78" if amount > 0 else "#c75a59" for amount in changes])
    else:
        x = np.linspace(0, 1, 35)
        axis.plot(x, x, "--", color="gray")
        for curve in (0.30, 0.48, 0.7):
            axis.step(x, x**curve if variant == 0 else x**(1+curve))
    axis.set_xticklabels([])
    axis.set_yticklabels([])
    fig.tight_layout()
    fig.savefig(path, dpi=170)
    plt.close(fig)


def synthetic_corpus(root, ffmpeg, linked=False):
    base = root / "work"
    docs, chats, images, audio, video = (base / name for name in ("documents", "chats", "images", "recordings", "videos"))
    for path in (docs, chats, images, audio, video):
        path.mkdir(parents=True)
    documents = {
        "1001.md": "For the Cedar gateway queue incident, the rollback threshold is a queue depth of 4,800 requests sustained for five minutes.",
        "1002.md": "The Cedar bulk-import queue alarms at 3,200 pending records. That alarm leads to worker autoscaling.",
        "1011.md": "For the Indigo database migration, use the horizontal lock-wait box plot to inspect the outlier batches. The sampling window is 45 minutes.",
        "1012.md": "The Indigo schema rehearsal samples row counts every 15 minutes. See the vertical box plots from the rehearsal.",
        "1021.md": "The Ivory inference service allots 12 milliseconds to token serialization in its release latency budget.",
        "1022.md": "In the Ivory mobile proof of concept, disk serialization has an independent timeout of 25 milliseconds.",
        "1031.md": "Kestrel fraud gate requires a true positive rate above 91 percent at the selected ROC operating point.",
        "1032.md": "Kestrel classifier recall target on the April development split is 83 percent. The offline validation split is separate.",
        "1041.md": "The weekday Aster queue triage begins at 09:30 and uses the canary environment.",
        "1042.md": "The Tuesday Quartz build demo starts at 10:30. Stage it in the primary environment.",
    }
    for name, body in documents.items():
        if linked:
            hrefs = {"1001.md": ("images/1201.png", "recordings/1301.wav"),
                     "1011.md": ("images/1211.png", "recordings/1311.wav"),
                     "1021.md": ("images/1221.png", "videos/1401.mp4"),
                     "1031.md": ("images/1231.png", "videos/1402.mp4"),
                     "1041.md": ("images/1202.png",),
                     "1042.md": ("videos/1404.mp4",)}
            body += "".join(f"\n\n[Referenced attachment](../{href})" for href in hrefs.get(name, ()))
        (docs / name).write_text(body, encoding="utf-8")
    conversations = {
        "1101.json": ("test-review", "Cedar incident follow-up. Follow-up owner is Morgan Ortiz, who will recheck the queue after rollback."),
        "1111.json": ("db-release", "Indigo migration review: the temporary operator is Priya Sen. Approve the dry run after seeing the horizontal lock-wait plot."),
        "1121.json": ("latency-ops", "Ivory inference latency review. We moved the release check to Friday evening."),
        "1131.json": ("risk-release", "Kestrel online fraud gate. The approved rollout cohort is five percent of eligible payments."),
        "1141.json": ("simulations", "Kestrel training rerun starts Monday. The simulation cohort is 25 percent."),
        "1142.json": ("sql-debug", "Indigo dashboard review. Hold the production schema deploy until the dashboard is green."),
    }
    for idx, (name, (conv, body)) in enumerate(conversations.items()):
        payload = {"conversations": [{"conv_id": conv, "title": "Project conversation",
                                    "messages": [{"message_id": str(idx), "role": "user", "content": body}]}]}
        (chats / name).write_text(json.dumps(payload), encoding="utf-8")
    for offset, style in enumerate(("screen", "box", "waterfall", "roc")):
        for variant in range(2):
            draw_picture(images / f"{1201+10*offset+variant}.png", style, variant)
    make_voices(audio, {
        "1301.wav": "Cedar gateway queue incident. We saw the spike during connection pool recovery. The operator approved restart at six ten in the evening.",
        "1302.wav": "Cedar import status. The queue grew during historical export. We expect it to recover by noon.",
        "1311.wav": "Indigo database migration review. Scope the lock wait fix to batch seventy five. Please preserve the instrumentation.",
        "1312.wav": "Indigo weekly maintenance. We rotated nightly backup credentials at six. Migration is scheduled for a later date.",
        "1321.wav": "Ivory inference service release review. Token serialization improved after we moved metadata to a single contiguous buffer.",
        "1322.wav": "Ivory mobile proof of concept. Serialization of the disk snapshot needs a separate device timeout.",
        "1331.wav": "Kestrel fraud gate approval. Stop rollout if the false positive rate exceeds the approved budget.",
        "1332.wav": "Kestrel simulator experiment. This decision applies only to the April development split.",
    })
    for name, color, line in (
        ("1401", "navy", "Ivory performance walkthrough: token serialization is measured before the response flush."),
        ("1402", "maroon", "Kestrel fraud gate demo: use the ROC operating point shown in the final validation panel."),
        ("1403", "teal", "Ivory development walkthrough: the draft disk snapshot path is serialized after CPU initialization."),
        ("1404", "olive", "Kestrel research demonstration: report accuracy on the old development split."),
    ):
        subprocess.run([str(ffmpeg), "-v", "error", "-f", "lavfi", "-i",
                        f"color=c={color}:s=640x360:r=8", "-t", "9", "-c:v", "mpeg4",
                        str(video / (name + ".mp4"))], check=True, timeout=30)
        (video / (name + ".srt")).write_text(f"1\n00:00:03,000 --> 00:00:06,000\n{line}\n", encoding="utf-8")
    cases = [
        Case("cedar-incident", "For the Cedar gateway queue spike, find the green spike on the right of the dark log screenshot, the written rollback threshold, the chat owner, and the meeting explanation for the spike.",
             (Target("1201.png", "image"), Target("1001.md", "text", "4,800"),
              Target("1101.json", "chat", "Morgan Ortiz"), Target("1301.wav", "transcript", "connection pool"))),
        Case("indigo-migration", "Find the horizontal blue box plot with right-hand outliers for the Indigo migration, the design sampling window, and the meeting decision on which batch gets the lock-wait fix.",
             (Target("1211.png", "image"), Target("1011.md", "text", "45 minutes"),
              Target("1311.wav", "transcript", "lock wait"))),
        Case("ivory-latency", "Find the red and green floating waterfall bars for Ivory inference, the written serialization budget, and the moment in the demo when measurement relative to response flush is explained.",
             (Target("1221.png", "image"), Target("1021.md", "text", "12 milliseconds"),
              Target("1401.mp4", "external_subtitle", "response flush", 4000))),
        Case("kestrel-gate", "For the Kestrel fraud gate, find the rising ROC curves with a grey diagonal, the required true positive rate, the rollout cohort from chat, and the part of the demo about the final validation panel.",
             (Target("1231.png", "image"), Target("1031.md", "text", "91 percent"),
              Target("1131.json", "chat", "five percent"),
              Target("1402.mp4", "external_subtitle", "final validation panel", 4000))),
    ]
    if linked:
        cases.extend([
            Case("aster-linked-screenshot", "Find the Aster weekday morning triage policy and the exact attached operator screenshot.",
                 (Target("1041.md", "text", "09:30"), Target("1202.png", "image"))),
            Case("quartz-linked-demonstration", "Find the staging instructions for the Tuesday Quartz build demo and a representative frame from its linked recording.",
                 (Target("1042.md", "text", "primary environment"), Target("1404.mp4", "video_frame"))),
        ])
    return base, (docs, chats, images, audio, video), cases


def evidence_key(hit):
    source = hit["source"]
    path = Path(source["path"]).name
    visual = source.get("visual") or {}
    kind = visual.get("type", "chat" if source.get("message") or hit.get("message") else "text")
    if kind == "image":
        return path, kind, 0
    return path, kind, visual.get("start_ms", 0)


def unique(hits):
    distinct = {}
    for hit in hits:
        distinct.setdefault(evidence_key(hit), hit)
    return list(distinct.values())


def fuse(text, vision):
    # Equal weight by rank, independent of the similarity scales in each model.
    scores, refs = {}, {}
    for ranking in (text, vision):
        for rank, hit in enumerate(ranking, 1):
            key = evidence_key(hit)
            refs.setdefault(key, hit)
            scores[key] = scores.get(key, 0) + 1 / (60 + rank)
    return [refs[key] for key in sorted(scores, key=lambda key: -scores[key])]


def summarize(cases, variant):
    return {
        str(k): {
            "hit_queries": sum(row[variant][str(k)]["found"] > 0 for row in cases),
            "complete_queries": sum(row[variant][str(k)]["found"] == len(row["targets"]) for row in cases),
            "found": sum(row[variant][str(k)]["found"] for row in cases),
            "gold": sum(len(row["targets"]) for row in cases),
        }
        for k in (3, 5, 8)
    }


def evaluate(kb, args, environment, corpora, label):
    def run(*flags):
        start = time.perf_counter()
        result = subprocess.run([str(kb), *map(str, flags)], env=environment, capture_output=True,
                                encoding="utf-8", errors="replace", timeout=300)
        if result.returncode:
            raise RuntimeError(f"{flags[0]} returned {result.returncode}: {result.stderr}")
        return json.loads(result.stdout), round(time.perf_counter() - start, 3)

    report = {"set": label, "cases": [], "sizes": [], "citation_replay": {}}
    for base, roots, cases in corpora:
        ws = base / "workspace"
        ingest = []
        for root in roots:
            data, _ = run("ingest", "--root", root, "--data-dir", ws, "--extensions",
                          "md,json,png,jpg,jpeg,webp,mp3,m4a,wav,mp4,webm", "--model-dir", args.e5)
            scan = data["scan"]
            assert not scan["failed_paths"], scan
            ingest.append(scan)
        profiles = {"vision": ("--model-dir", args.fixed, "--profile", "fixed")}
        if args.naflex:
            profiles["naflex"] = ("--model-dir", args.naflex, "--profile", "naflex-int8")
        vector_counts = {}
        for name, options in profiles.items():
            data, _ = run("vision-index", "--data-dir", ws, *options)
            assert not data["failed"], data
            vector_counts[name] = data["indexed"] + data["reused"]
        report["sizes"].append({"history": base.name, "files": sum(len(list(root.iterdir())) for root in roots),
                                "speech_windows": sum(scan["speech_windows_inferred"] for scan in ingest),
                                "visual_vectors": vector_counts})
        for case in cases:
            stages = {}
            if args.pipeline:
                ranks, timing = {}, {}
                configs = [("direct", "off", ()), ("media_graph", "media", ()), ("full_graph", "all", ())]
                if args.llm_key_file and label == "mosaic" and args.public_llm:
                    public_flags = ("--key-file", args.llm_key_file, "--llm-model", args.llm_model)
                    configs.append(("question_plan", "all", ("--llm", "plan", *public_flags)))
                    if args.public_llm == "text":
                        configs.append(("public_text", "all", ("--llm", "text", *public_flags)))
                if args.llm_key_file and label == "work":
                    configs.append(("llm", "all", ("--llm", "text", "--key-file", args.llm_key_file,
                                                   "--llm-model", args.llm_model)))
                    if args.llm_visual:
                        configs.append(("llm_visual", "all", ("--llm", "visual", "--key-file", args.llm_key_file,
                                                              "--llm-model", args.llm_model,
                                                              "--protocol", args.llm_visual)))
                for name, graph, extras in configs:
                    data, elapsed = run("multimodal-search", "--query", case.question, "--data-dir", ws,
                                        "--top-k", 8, "--graph", graph, "--model-dir", args.fixed, *extras)
                    ranks[name], timing[name], stages[name] = data["evidence"], elapsed, data["stats"]
            else:
                text, t = run("search", case.question, "--data-dir", ws, "--retrieval-mode", "hybrid",
                              "--baseline", "--top-k", WINDOW, "--limit", WINDOW)
                ranks = {"text": unique(text["evidence"])}
                timing = {"text": t}
                for name, options in profiles.items():
                    data, elapsed = run("vision-search", "--query", case.question, "--data-dir", ws,
                                        "--top-k", WINDOW, *options)
                    ranks[name] = unique(data["evidence"])
                    timing[name] = elapsed
                ranks["mixed"] = fuse(ranks["text"], ranks["vision"])
                if args.naflex:
                    ranks["mixed-naflex"] = fuse(ranks["text"], ranks["naflex"])
            row = {"id": case.label, "question": case.question, "targets": [asdict(t) for t in case.targets],
                   "wall_s": timing, "stages": stages}
            for name, results in ranks.items():
                positions = []
                for target in case.targets:
                    position = next((i for i, h in enumerate(results, 1) if target.matches(h)), None)
                    positions.append(position)
                    if position and position <= 8:
                        hit = results[position - 1]
                        source = hit["source"]
                        ref = (hit["object_id"], source["version"])
                        replay_key = (case.label, *ref)
                        if str(replay_key) in report["citation_replay"]:
                            continue
                        command = {"image": "visual-evidence", "video_frame": "visual-evidence",
                                   "external_subtitle": "visual-evidence", "transcript": "audio-evidence"}.get(
                                       target.kind, "evidence")
                        replay, _ = run(command, "--data-dir", ws, "--object-id", ref[0], "--file-version", ref[1])
                        citation = replay.get("citation", replay)
                        assert citation["status"] == "current" and citation["source"] == source, citation
                        if command == "visual-evidence":
                            assert base64.b64decode(replay["image_base64"]).startswith(b"\xff\xd8")
                        if command == "audio-evidence":
                            assert base64.b64decode(replay["audio_base64"]).startswith(b"RIFF")
                        report["citation_replay"][str(replay_key)] = target.kind
                row[name] = {str(k): {"found": sum(i is not None and i <= k for i in positions)}
                             for k in (3, 5, 8)}
                row[name]["ranks"] = positions
                row[name]["top_8"] = [evidence_key(h) for h in results[:8]]
                row[name]["link_paths"] = [{"rank": index, "target": evidence_key(hit),
                    "relations": [step["relation"] for step in hit["path"]]}
                    for index, hit in enumerate(results[:8], 1) if hit.get("path")]
            report["cases"].append(row)
            print(f"{label}: {case.label} " + " ".join(
                f"{name}={row[name]['8']['found']}/{len(case.targets)}" for name in ranks), flush=True)
    report["metrics"] = {variant: summarize(report["cases"], variant) for variant in ranks}
    report["branch_median_wall_s"] = {variant: round(statistics.median(
        row["wall_s"][variant] for row in report["cases"]), 3) for variant in timing}
    args.output.mkdir(parents=True, exist_ok=True)
    name = label + ("-pipeline" if args.pipeline else "") + ".json"
    (args.output / name).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    for name in ("kb", "ffmpeg", "whisper-cli", "whisper-model", "e5", "fixed", "output"):
        parser.add_argument("--" + name, type=lambda path: Path(path).resolve(), required=True)
    parser.add_argument("--naflex", type=lambda path: Path(path).resolve())
    parser.add_argument("--pipeline", action="store_true")
    parser.add_argument("--llm-key-file", type=Path)
    parser.add_argument("--llm-model", default="deepseek-flash")
    parser.add_argument("--llm-visual", choices=("chat_completions", "responses", "anthropic_messages"))
    parser.add_argument("--public-llm", choices=("plan", "text"),
                        help="opt in to sending MOSAIC questions, or its public excerpt candidates as well")
    parser.add_argument("--set", choices=("mosaic", "work", "both"), default="both")
    args = parser.parse_args()
    env = {**os.environ, "KB_FFMPEG_PATH": str(args.ffmpeg),
           "KB_FFPROBE_PATH": str(args.ffmpeg.with_name("ffprobe.exe")),
           "KB_WHISPER_CLI": str(args.whisper_cli), "KB_WHISPER_MODEL": str(args.whisper_model),
           "KB_WHISPER_LANGUAGE": "en"}
    env.pop("KB_OCR_TESSERACT", None)
    import tempfile
    with tempfile.TemporaryDirectory(prefix="kb-mixed-media-") as temp:
        root = Path(temp)
        if args.set in ("mosaic", "both"):
            evaluate(args.kb, args, env, mosaic_corpora(root, args.output / "mosaic-cache", args.pipeline), "mosaic")
        if args.set in ("work", "both"):
            evaluate(args.kb, args, env, [synthetic_corpus(root, args.ffmpeg, args.pipeline)], "work")


if __name__ == "__main__":
    main()
