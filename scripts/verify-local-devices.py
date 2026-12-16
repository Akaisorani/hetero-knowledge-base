"""Offline Windows device check. Uses only synthetic inputs and staged models."""
import argparse
import collections
import json
import os
from pathlib import Path
import statistics
import subprocess
import tempfile
import time

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "target/release/kb.exe"
MODELS = ROOT / ".local/models"
parser = argparse.ArgumentParser()
parser.add_argument("--device", type=int, default=0)
args = parser.parse_args()
work = Path(tempfile.mkdtemp(prefix="device-", dir=ROOT / ".local"))
print(work, flush=True)
src = work / "source"
src.mkdir()
for name, content in [
    ("atlas", "Atlas uses incremental indexing and resumes the interrupted scan."),
    ("coral", "The ocean survey found colorful coral and tropical fish."),
    ("piano", "The concert features a piano and a string quartet."),
]:
    (src / (name + ".md")).write_text(content, encoding="utf8")
for name in ("red", "blue"):
    image = Image.new("RGB", (224, 224), "white")
    ImageDraw.Draw(image).ellipse((18, 18, 206, 206), fill=name)
    image.save(src / (name + ".png"))

def run(device, workspace, *command, profile=False):
    status = work / device
    status.mkdir(exist_ok=True)
    env = dict(os.environ, KB_ONNX_DEVICE=device, KB_ONNX_STATUS_DIR=str(status))
    for tool in ("ffmpeg","ffprobe"):
        binary = next((ROOT / ".tools").glob("ffmpeg*/*/bin/" + tool + ".exe"), None)
        if binary:
            env.setdefault("KB_" + tool.upper() + "_PATH", str(binary))
    env.pop("KB_ORT_PROFILE_DIR", None)
    if profile:
        env["KB_ORT_PROFILE_DIR"] = str(status)
    start = time.monotonic()
    result = subprocess.run([CLI, *command, "--data-dir", workspace], env=env,
                            capture_output=True, timeout=150)
    print(device, command[0], round(time.monotonic()-start, 3), flush=True)
    if result.returncode:
        raise RuntimeError((result.returncode, result.stderr.decode("utf8","replace")[-1000:]))
    return json.loads(result.stdout)

def top(result):
    return Path(result["evidence"][0]["source"]["path"]).name

def suite(device):
    workspace = work / ("ws-" + device)
    run(device, workspace, "ingest", "--root", src, "--extensions", "md,png",
        "--model-dir", MODELS / "multilingual-e5-small")
    text = top(run(device, workspace, "search", "How to resume an interrupted indexing scan?",
                   "--retrieval-mode", "vector", "--hops", "0", profile=True))
    model = MODELS / "siglip2-ba1f3b0"
    run(device, workspace, "vision-index", "--model-dir", model, profile=True)
    photo = top(run(device, workspace, "vision-search", "--query", "a red circle",
                    "--model-dir", model, profile=True))
    print(text, photo)
    traces = list((work / device).glob("*.json"))
    assert len(traces) == 3, traces
    for file in traces:
        providers = collections.Counter(e["args"]["provider"] for e in json.loads(file.read_bytes())
                                        if e.get("args", {}).get("provider"))
        print(file.name, dict(providers))
        if device != "cpu":
            assert providers["DmlExecutionProvider"] > 0, file
    return text, photo

cpu = suite("cpu")
gpu = suite(str(args.device))
assert cpu == gpu == ("atlas.md", "red.png")
for label in ("e5", "siglip-image", "siglip-text"):
    assert (work / str(args.device) / label).read_text() == "dml:" + str(args.device)
fallback = run("65535", work / "ws-cpu", "search", "How to resume an interrupted indexing scan?",
               "--retrieval-mode", "vector", "--hops", "0")
assert top(fallback) == "atlas.md" and (work / "65535/e5").read_text() == "cpu"
print("PASS CPU, DirectML and unavailable device fallback")

# Cold end-to-end indexing and warm interactive queries use separate processes.
bulk = work / "bulk"
bulk.mkdir()
for i in range(96):
    subject = ("a renewable energy storage project", "a searchable document index",
               "a historic music archive")[i % 3]
    (bulk / f"record-{i}.md").write_text(
        f"Review number {i} concerns {subject}. " +
        "".join(f"Phase {j} documents the scope of {subject}, owners and outcomes. "
                for j in range(12)), encoding="utf8")

for device in ["cpu", str(args.device)]:
    directory = work / ("bulk-" + device)
    report = run(device, directory, "ingest", "--root", bulk, "--extensions", "md",
                 "--model-dir", MODELS / "multilingual-e5-small")
    assert report["scan"]["indexed"] == 96
    with subprocess.Popen([CLI, "__desktop-read"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          env=dict(os.environ, KB_ONNX_DEVICE=device)) as worker:
        times = []
        for i in range(22):
            start = time.monotonic()
            request = ["search", f"Who manages music archive project number {i}?",
                       "--data-dir", str(directory), "--retrieval-mode", "vector",
                       "--hops", "0", "--top-k", "3"]
            worker.stdin.write(json.dumps(request).encode() + b"\n")
            worker.stdin.flush()
            body = json.loads(worker.stdout.readline())
            assert body["ok"]["evidence"]
            times.append(round((time.monotonic() - start) * 1000, 2))
        worker.stdin.close()
        print(device, "first ms", times[0], "warm p50 ms", statistics.median(times[2:]),
              "warm p95 ms", sorted(times[2:])[-2])
