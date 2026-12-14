"""Exercise cross-partition links and visual evidence with synthetic files."""
import argparse
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Thread
from uuid import uuid4


def cross_partition(root, run):
    work, base, source = (root / name for name in ("workspace", "ordinary", "partitioned"))
    base.mkdir()
    source.mkdir()
    (base / "base.txt").write_text("falconvector bridgecontext executor compaction ordinary source")
    (source / "a-seed.txt").write_text("soleanchor falconvector bridgecontext executor compaction")
    (source / "b-old.txt").write_text("Decision atlas.owner | 2026-01-01 | confirmed | Nora")
    run("ingest", "--data-dir", work, "--root", base, "--embedding", "test")
    source_id = run("large-source", "register", work, source, "txt", "test", "--files-per-part", 1)["source_id"]
    pending = run("large-source", "scan", work, source_id, "--steps", 1)
    assert pending["published"] == 1 and pending["remaining"] == 1, pending
    run("large-source", "scan", work, source_id)

    def scan():
        return run("large-source", "scan", work, source_id, "--refresh")

    def search(query, *extra):
        return run("search", query, "--data-dir", work, "--retrieval-mode", "lexical",
                   "--top-k", 1, "--hops", 1, "--limit", 10, *extra)

    first = search("soleanchor")["evidence"]
    assert first[0]["source"]["path"].endswith("a-seed.txt"), first
    assert any(item["method"] == "cross-partition-v1" and item["source"]["path"].endswith("base.txt")
               for item in first), first
    focus = run("search", "soleanchor", "--data-dir", work, "--retrieval-mode", "guided",
                "--hops", 1, "--focus-object", first[0]["object_id"])
    assert any(item["source"]["path"].endswith("base.txt") for item in focus["evidence"]), focus["evidence"]
    scoped = search("soleanchor", "--source-id", source_id)
    assert all(not item["source"]["path"].endswith("base.txt") for item in scoped["evidence"])
    fresh = source / "c-new.txt"
    fresh.write_text("Decision atlas.owner | 2026-02-01 | confirmed | Suki")
    related = source / "d-related.txt"
    related.write_text("falconvector bridgecontext executor compaction diagnostics instrumentation")
    scan()
    linked = search("soleanchor")["evidence"]
    proof = next(item for item in linked if item["method"] == "cross-partition-v1" and item["source"]["path"].endswith("d-related.txt"))
    checked = run("evidence", "--data-dir", work, "--object-id", proof["object_id"],
                  "--file-version", proof["source"]["version"])
    assert checked["status"] == "current"

    def decisions(query):
        return [row["decision"] for row in search(query)["context"]["citations"] if "decision" in row]

    assert decisions("atlas.owner")[0]["values"] == ["Suki"]
    assert decisions("atlas.owner 2026-01-15")[0]["values"] == ["Nora"]
    peer = source / "e-peer.txt"
    peer.write_text("Decision atlas.owner | 2026-02-01 | confirmed | Tariq")
    scan()
    conflict = decisions("atlas.owner")
    assert {entry["state"] for entry in conflict} == {"conflict"}, conflict
    assert {value for item in conflict for value in item["values"]} == {"Suki", "Tariq"}
    peer.unlink()
    fresh.write_text("Decision atlas.owner | 2026-02-01 | withdrawn | -")
    related.write_text("unrelated irrigation water supply report")
    assert not decisions("atlas.owner"), "stale decisions should not fall back to old records"
    scan()
    assert decisions("atlas.owner")[0]["state"] == "withdrawn"
    assert not any(item["source"]["path"].endswith("d-related.txt") for item in search("soleanchor")["evidence"])
    assert run("cross-links", work)["changed_objects"] == 0
    run("source-remove", "--data-dir", work, "--source-id", source_id)
    source_id = run("large-source", "register", work, source, "txt", "test", "--files-per-part", 1)["source_id"]
    run("large-source", "scan", work, source_id)
    assert decisions("atlas.owner")[0]["state"] == "withdrawn"
    print("PASS cross-partition links, scoped and focused search, effective dates, conflict, withdrawal, stale proof")


def visual(root, run, ffmpeg):
    work, source = root / "visual-workspace", root / "images"
    source.mkdir()
    image, video = source / "cobalt-panel.png", source / "amber-motion.mp4"
    for size, options, output in [
        ("3000x2300", ["-frames:v", "1"], image),
        ("320x160", ["-t", "10", "-c:v", "mpeg4", "-pix_fmt", "yuv420p"], video),
    ]:
        subprocess.run([str(ffmpeg), "-v", "error", "-f", "lavfi", "-i", f"testsrc=s={size}:r=8",
                        *options, str(output)], check=True, timeout=45)
    (source / "broken.png").write_bytes(b"not a png")
    assert run("preview", "--root", source)["selected_files"] == 0
    report = run("ingest", "--data-dir", work, "--root", source, "--extensions", "png,mp4", "--embedding", "test")
    assert report["scan"]["failed_paths"] == 1, report

    def samples(query):
        result = run("search", query, "--data-dir", work, "--retrieval-mode", "lexical",
                     "--top-k", 10, "--hops", 0, "--limit", 10)
        return [item for item in result["evidence"] if item["source"].get("visual")]

    images, frames = samples("cobalt panel"), samples("amber motion")
    assert len(images) == 5 and len({tuple(i["source"]["visual"]["tile"] or []) for i in images}) == 5, images
    assert len(frames) == 5 and len({i["source"]["visual"]["timestamp_ms"] for i in frames}) == 5, frames

    def args(item):
        return ("--data-dir", work, "--object-id", item["object_id"], "--file-version", item["source"]["version"])

    shown = run("visual-evidence", *args(images[0]))
    jpeg = base64.b64decode(shown["image_base64"], validate=True)
    assert jpeg.startswith(b"\xff\xd8") and jpeg.endswith(b"\xff\xd9")
    frame = run("visual-evidence", *args(frames[2]))
    assert frame["citation"]["source"]["visual"] == frames[2]["source"]["visual"]

    received = []

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append(body)
            answer = '{"answer":"A synthetic color panel."}'
            envelope = {
                "/v1/chat/completions": {"choices": [{"finish_reason": "stop", "message": {"content": answer}}]},
                "/v1/responses": {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": answer}]}]},
                "/v1/messages": {"stop_reason": "end_turn", "content": [{"type": "text", "text": answer}]},
            }[self.path]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(envelope).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as model:
        worker = Thread(target=model.serve_forever, daemon=True)
        worker.start()
        config = {"KB_LLM_API_URL": f"http://127.0.0.1:{model.server_port}/v1", "KB_LLM_MODEL": "fixture-vision",
                  "KB_LLM_API_KEY": "test-local"}
        question = (*args(images[0]), "--question", "What appears in this image?")
        try:
            assert "share-visual" in run("visual-answer", *question, env=config, success=False)
            assert not received
            for protocol in ("chat_completions", "responses", "anthropic_messages"):
                result = run("visual-answer", *question, "--share-visual", "yes", env={**config, "KB_LLM_PROTOCOL": protocol})
                assert result["citation"]["object_id"] == images[0]["object_id"] and "synthetic" in result["answer"]
            chat, responses, anthropic = received
            uri = "data:image/jpeg;base64," + shown["image_base64"]
            assert chat["messages"][1]["content"][1]["image_url"]["url"] == uri
            assert responses["input"][0]["content"][1]["image_url"] == uri
            assert anthropic["messages"][0]["content"][1]["source"]["data"] == shown["image_base64"]
            image.write_bytes(b"changed")
            assert "stale" in run("visual-evidence", *args(images[0]), success=False)
            assert "stale" in run("visual-answer", *question, "--share-visual", "yes", env=config, success=False)
            assert len(received) == 3
        finally:
            model.shutdown()
            worker.join()
    video.rename(source / "saffron-clip.mp4")
    run("ingest", "--data-dir", work, "--root", source, "--extensions", "png,mp4", "--embedding", "test")
    renamed = samples("saffron clip")
    assert len(renamed) == 5 and all(item["source"]["version"] == 2 for item in renamed), renamed
    assert "version_mismatch" in run("visual-evidence", *args(frames[2]), success=False)
    print("PASS real PNG/video decoding, tile/frame readback, visual model payloads, opt-in upload and stale rejection")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", required=True, type=Path)
    parser.add_argument("--ffmpeg", type=Path)
    options = parser.parse_args()
    kb = options.kb.resolve()
    ffmpeg = options.ffmpeg.resolve() if options.ffmpeg else None
    environment = os.environ.copy()
    environment.pop("KB_OCR_TESSERACT", None)
    environment.pop("KB_ENTERPRISE_MODEL_CONFIG", None)
    environment.update(KB_LLM_PROFILE="visual-test-" + uuid4().hex, HTTPS_PROXY="http://127.0.0.1:9",
                       HTTP_PROXY="http://127.0.0.1:9", NO_PROXY="localhost,127.0.0.1")
    if ffmpeg:
        environment["KB_FFMPEG_PATH"] = str(ffmpeg)
        environment["KB_FFPROBE_PATH"] = str(ffmpeg.with_name("ffprobe" + ffmpeg.suffix))

    def run(*args, env=None, success=True):
        result = subprocess.run([str(kb), *map(str, args)], env={**environment, **(env or {})},
                                capture_output=True, encoding="utf-8", errors="replace", timeout=90)
        if not success:
            assert result.returncode != 0, args
            return result.stderr
        assert result.returncode == 0, (args, result.stderr)
        return json.loads(result.stdout)

    with tempfile.TemporaryDirectory(prefix="kb-cross-visual-") as directory:
        root = Path(directory)
        environment["LOCALAPPDATA"] = str(root / "appdata")
        cross_partition(root, run)
        if ffmpeg:
            visual(root, run, ffmpeg)


if __name__ == "__main__":
    main()
