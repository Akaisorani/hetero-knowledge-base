"""Verify real local vision inference, timed video evidence and cross-batch facts."""
import argparse
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from threading import Thread
from uuid import uuid4

from PIL import Image, ImageDraw


def images(root, run, model):
    workspace = root / "vision"
    public, private = root / "images", root / "restricted"
    public.mkdir()
    private.mkdir()
    target = {"landscape": public / "8002.png", "chart": private / "1173.png", "fruit": public / "0747.png"}
    for kind, path in target.items():
        frame = Image.new("RGB", (320, 240), "#d7f4fa" if kind == "landscape" else "#fcfcfc")
        art = ImageDraw.Draw(frame)
        if kind == "landscape":
            art.ellipse((245, 28, 287, 70), fill="yellow")
            art.polygon([(0, 165), (104, 43), (216, 180), (276, 83), (320, 171), (320, 240), (0, 240)], fill="#2e6e73")
            art.polygon([(71, 78), (104, 43), (145, 89), (109, 71)], fill="white")
            art.rectangle((0, 187, 320, 240), fill="#326fc8")
        elif kind == "chart":
            for index, height in enumerate((26, 83, 64, 114, 145)):
                art.rectangle((45 + 50 * index, 190 - height, 76 + 50 * index, 190), fill="#2b72b0")
            art.line((25, 20, 25, 190, 294, 190), fill="#333333", width=3)
        else:
            art.ellipse((67, 36, 253, 206), fill="#f38020")
            art.ellipse((143, 19, 202, 56), fill="#2a9941")
        frame.save(path)

    def ingest(source):
        return run("ingest", "--data-dir", workspace, "--root", source, "--extensions", "png", "--embedding", "test")["source_id"]

    source_id, private_id = ingest(public), ingest(private)
    options = ("--data-dir", workspace, "--model-dir", model)
    assert run("vision-index", *options)["indexed"] == 3
    assert run("vision-index", *options)["reused"] == 3

    def search(query, *args):
        return run("vision-search", *options, "--query", query, "--top-k", 3, *args)["evidence"]

    queries = [("雪山和湖泊", "landscape"), ("蓝色柱状图", "chart"), ("an orange fruit", "fruit")]
    hits = []
    for query, kind in queries:
        hit = search(query)[0]
        assert hit["source"]["path"].endswith(target[kind].name), (query, hit)
        assert hit["excerpt"].startswith(target[kind].name)
        hit_ref = (hit["object_id"], hit["source"]["version"])
        assert run("visual-evidence", "--data-dir", workspace, "--object-id", hit_ref[0], "--file-version", hit_ref[1])["citation"]["status"] == "current"
        hits.append(hit_ref)
    assert all(item["source"]["source_id"] == source_id for item in search("蓝色柱状图", "--source-id", source_id))
    run("source-set", "--data-dir", workspace, "--source-id", private_id, "--enabled", "no")
    assert len(search("蓝色柱状图")) == 2
    run("source-set", "--data-dir", workspace, "--source-id", private_id, "--enabled", "yes")
    multi_image(workspace, hits, run, private_id)
    target["fruit"].write_bytes(b"stale fixture")
    assert all(item["object_id"] != hits[2][0] for item in search("an orange fruit"))
    print("PASS SigLIP 2 top-1 3/3 without OCR, scoped retrieval, reindex reuse and stale rejection", flush=True)


def multi_image(workspace, hits, run, private_id):
    requests = []
    responses = [
        {"claims": [{"text": "A blue chart and a mountain landscape.", "sources": ["V2", "V1"]}]},
        {"claims": [{"text": "Fabricated source.", "sources": ["V9"]}]},
        {"claims": [{"text": "No evidence.", "sources": []}]},
    ]

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            envelope = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(responses[len(requests)])}}]}
            requests.append(body)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(envelope).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as endpoint:
        worker = Thread(target=endpoint.serve_forever, daemon=True)
        worker.start()
        config = {"KB_LLM_API_URL": f"http://127.0.0.1:{endpoint.server_port}/v1", "KB_LLM_PROTOCOL": "chat_completions",
                  "KB_LLM_API_KEY": "synthetic", "KB_LLM_MODEL": "fixture"}
        args = ("visual-answer", "--data-dir", workspace, "--question", "Compare the two images.", "--references", json.dumps(hits[:2]))
        try:
            assert "share-visual" in run(*args, env=config, success=False)
            claims = run(*args, "--share-visual", "yes", env=config)["claims"]
            assert {source["object_id"] for source in claims[0]["sources"]} == {hits[0][0], hits[1][0]}
            parts = requests[0]["messages"][1]["content"]
            assert len(parts) == 3 and parts[1]["image_url"]["url"] != parts[2]["image_url"]["url"]
            assert "unknown image" in run(*args, "--share-visual", "yes", env=config, success=False)
            assert "no evidence" in run(*args, "--share-visual", "yes", env=config, success=False)
            run("source-set", "--data-dir", workspace, "--source-id", private_id, "--enabled", "no")
            assert "missing" in run(*args, "--share-visual", "yes", env=config, success=False)
            assert len(requests) == 3
        finally:
            endpoint.shutdown()
            worker.join()
    print("PASS two-image evidence bindings, ungrounded and foreign label rejection, disabled source kept local", flush=True)


def video(root, run, ffmpeg):
    ws, source = root / "video-index", root / "video-source"
    source.mkdir()
    captions = root / "fixture.srt"
    captions.write_text("1\n00:04:24,000 --> 00:04:27,000\nSaffron checksum activated.\n", encoding="utf-8")
    movie = source / "2351.mp4"
    args = []
    for color in ("black", "white", "blue"):
        args.extend(["-f", "lavfi", "-i", f"color={color}:s=320x160:r=5:d=240"])
    subprocess.run([str(ffmpeg), "-v", "error", *args, "-i", str(captions),
                    "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
                    "-map", "[v]", "-map", "3:s:0", "-c:v", "mpeg4", "-c:s", "mov_text", str(movie)],
                   check=True, timeout=60)
    source_id = run("large-source", "register", ws, source, "mp4", "test", "--files-per-part", 1)["source_id"]
    run("large-source", "scan", ws, source_id)
    plan = ws / "partitioned-sources" / source_id / "inventory.db"
    with closing(sqlite3.connect(plan)) as db, db:
        db.execute("UPDATE inventory SET stamp='previous-video-parser'")
    scan = run("large-source", "scan", ws, source_id, "--refresh")
    assert scan["report"]["read_files"] == 1, scan

    def search(text):
        return run("search", text, "--data-dir", ws, "--retrieval-mode", "lexical", "--top-k", 15, "--hops", 0, "--limit", 15)["evidence"]

    scenes = [row["source"]["visual"]["shot"] for row in search("2351") if row["source"]["visual"].get("shot")]
    assert len(scenes) >= 2 and any(abs(t - 240_000) <= 500 for interval in scenes for t in interval), scenes
    text = search("saffron checksum activated")[0]
    locator = text["source"]["visual"]
    assert locator["type"] == "video_subtitle" and [locator["start_ms"], locator["end_ms"]] == [264000, 267000], locator
    assert "Saffron checksum activated." in text["excerpt"]
    proof = run("visual-evidence", "--data-dir", ws, "--object-id", text["object_id"], "--file-version", text["source"]["version"])
    assert proof["citation"]["source"]["visual"] == locator
    print(f"PASS 12-minute video, {len(scenes)} shot intervals and exact subtitle citation", flush=True)


def conflicts(root, run):
    work, docs, chats = root / "facts", root / "document", root / "chat"
    docs.mkdir()
    chats.mkdir()
    (docs / "old.md").write_text("从 2026-01-01 起，Atlas 项目负责人为周宁。\n"
                                 "Effective 2026-01-01, Orion project's retry limit is 3 attempts.\n", encoding="utf-8")
    (docs / "retry.md").write_text("Effective 2026-04-01, Orion project's retry limit changes to 5 attempts.", encoding="utf-8")

    def chat(text, message):
        (chats / "room.json").write_text(json.dumps({"conversations": [{"conv_id": "fixture", "title": "Synthetic decisions",
            "messages": [{"message_id": message, "role": "user", "content": text}]}]}, ensure_ascii=False), encoding="utf-8")

    chat("从2026-04-01起，Atlas项目负责人改为林雨。", "m1")
    source_ids = []
    for directory, ext in ((docs, "md"), (chats, "json")):
        source_id = run("large-source", "register", work, directory, ext, "test", "--files-per-part", 1)["source_id"]
        source_ids.append(source_id)
        run("large-source", "scan", work, source_id)

    def decision(question, *options):
        result = run("search", question, "--data-dir", work, "--retrieval-mode", "prepared", "--top-k", 4, "--hops", 1, *options)
        return [row for row in result["context"]["citations"] if row.get("decision")]

    def values(rows):
        return {value for row in rows for value in row["decision"]["values"]}

    current = decision("Atlas项目负责人是谁")
    assert values(current) == {"林雨"}, current
    assert current[0]["message"]["message_id"] == "m1"
    historical = decision("Atlas项目负责人 2026-03-01")
    assert values(historical) == {"周宁"}, historical
    assert values(decision("Orion project retry limit")) == {"5"}
    conflict = docs / "conflict.md"
    conflict.write_text("从2026-04-01起，Atlas项目负责人为马青。", encoding="utf-8")
    run("large-source", "scan", work, source_ids[0], "--refresh")
    mixed = decision("Atlas项目负责人是谁")
    assert values(mixed) == {"林雨", "马青"} and {row["decision"]["state"] for row in mixed} == {"conflict"}, mixed
    for row in mixed:
        proof = run("evidence", "--data-dir", work, "--object-id", row["object_id"], "--file-version", row["file_version"])
        assert row["excerpt"] in proof["text"] and proof["status"] == "current"
    assert "林雨" not in values(decision("Atlas项目负责人是谁", "--source-id", source_ids[0]))
    conflict.unlink()
    chat("Atlas项目负责人可能是杨程。", "m2")
    for source in source_ids:
        run("large-source", "scan", work, source, "--refresh")
    pending = decision("Atlas项目负责人是谁")
    assert values(pending) == {"周宁", "杨程"} and {row["decision"]["state"] for row in pending} == {"pending"}, pending
    assert next(row for row in pending if row["decision"]["values"] == ["杨程"])["decision"]["effective"] is None
    run("source-set", "--data-dir", work, "--source-id", source_ids[1], "--enabled", "no")
    assert values(decision("Atlas项目负责人是谁")) == {"周宁"}
    print("PASS bilingual cross-shard natural facts, current and historical claims, conflict, pending, citation and permissions", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", required=True, type=Path)
    parser.add_argument("--ffmpeg", required=True, type=Path)
    parser.add_argument("--model-dir", required=True, type=Path)
    parser.add_argument("--only", choices=["images", "video", "facts"])
    args = parser.parse_args()
    environment = os.environ.copy()
    for key in ("KB_OCR_TESSERACT", "KB_ENTERPRISE_MODEL_CONFIG", "KB_LLM_API_KEY", "DEEPSEEK_API_KEY"):
        environment.pop(key, None)
    ffmpeg = args.ffmpeg.resolve()
    environment.update(KB_FFMPEG_PATH=str(ffmpeg), KB_FFPROBE_PATH=str(ffmpeg.with_name("ffprobe" + ffmpeg.suffix)),
                       KB_LLM_PROFILE="multimodal-" + uuid4().hex, HTTP_PROXY="http://127.0.0.1:9",
                       HTTPS_PROXY="http://127.0.0.1:9", NO_PROXY="localhost,127.0.0.1")

    def run(*argv, env=None, success=True):
        result = subprocess.run([str(args.kb.resolve()), *map(str, argv)], env={**environment, **(env or {})},
                                capture_output=True, encoding="utf-8", errors="replace", timeout=160)
        if not success:
            assert result.returncode, result.stdout
            return result.stderr
        assert result.returncode == 0, (argv, result.stderr)
        return json.loads(result.stdout)

    with tempfile.TemporaryDirectory(prefix="kb-vision-test-") as tmp:
        root = Path(tmp)
        environment["LOCALAPPDATA"] = str(root / "isolated")
        if args.only in (None, "images"):
            images(root, run, args.model_dir.resolve())
        if args.only in (None, "video"):
            video(root, run, ffmpeg)
        if args.only in (None, "facts"):
            conflicts(root, run)


if __name__ == "__main__":
    main()
