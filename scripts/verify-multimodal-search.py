"""Check scoped graph expansion, label validation, and a two-hop rerank with a local endpoint."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Thread

from PIL import Image


def main():
    parser = argparse.ArgumentParser()
    for name in ("kb", "ffmpeg"):
        parser.add_argument("--" + name, required=True, type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    requests = []
    mode = "normal"
    pinned = None

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            nonlocal pinned
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            query = json.loads(body["messages"][1]["content"])
            requests.append(query)
            candidates = query.get("candidates", [])
            assert all(candidate["image_position"] is None for candidate in candidates)
            if mode == "question-only":
                assert set(query) == {"question"}
                reply = {"targets": [{"kind": "text", "query": "vindaloo latch permitted rotor"}]}
            elif mode == "targeted":
                if len(requests) == 1:
                    kept = next(value for value in candidates if value["label"] in (1, 2, 3))
                    pinned = kept["excerpt"]
                    reply = {"order": [0, kept["label"]], "keep": [kept["label"]],
                             "targets": [{"kind":"text","query":"vindaloo latch permitted rotor"}]}
                else:
                    target = next(value["label"] for value in candidates if "vindaloo-latch" in value["excerpt"])
                    unwanted = next(value["label"] for value in candidates if value["excerpt"] == pinned)
                    assert not query["can_expand"]
                    reply = {"order": [target], "discard": [unwanted]}
            elif mode == "forged":
                reply = {"order": [999], "discard": [], "focus": [999]}
            elif len(requests) == 1:
                focus = next(row["label"] for row in candidates if row["relation"] == "REFERENCES_MEDIA")
                assert not any("vindaloo-latch" in row["excerpt"] for row in candidates)
                reply = {"order": [focus], "discard": [], "focus": [focus]}
            else:
                target = next(row["label"] for row in candidates if "vindaloo-latch" in row["excerpt"])
                assert not query["can_expand"]
                reply = {"order": [target], "discard": [], "focus": []}
            response = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(reply)}}]}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(response).encode())

        def log_message(self, *_args):
            pass

    env = {**os.environ, "KB_FFMPEG_PATH": str(args.ffmpeg),
           "KB_FFPROBE_PATH": str(args.ffmpeg.with_name("ffprobe.exe"))}
    with tempfile.TemporaryDirectory(prefix="kb-mixed-proof-") as temp, ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        root = Path(temp)
        ws, notes, pictures = (root / name for name in ("workspace", "notes", "pictures"))
        notes.mkdir()
        pictures.mkdir()
        (notes / "root.md").write_text(
            "Zinnia restart marker uses the signed red lantern contract. [Illustration](../pictures/91.png)",
            encoding="utf-8",
        )
        (notes / "late.md").write_text(
            "The only permitted rotor is marked vindaloo-latch. [Illustration](../pictures/91.png)",
            encoding="utf-8",
        )
        for index in range(20):
            (notes / f"d{index}.md").write_text(
                f"Zinnia restart training log {index}. Validate the technician's marker.",
                encoding="utf-8",
            )
        picture = pictures / "91.png"
        Image.new("RGB", (160, 100), "blue").save(picture)
        keyfile = root / "test-key.txt"
        keyfile.write_text("fixture-only", encoding="ascii")

        def run(*argv, workspace_flag=True):
            flags = ("--data-dir", ws) if workspace_flag else ()
            out = subprocess.run([str(args.kb), *map(str, (*argv, *flags))],
                                 capture_output=True, encoding="utf-8", env=env, timeout=60)
            assert out.returncode == 0, out.stderr
            return json.loads(out.stdout)

        def search(*extra):
            return run("multimodal-search", "--query", "Zinnia restart marker signed red lantern contract",
                       "--top-k", 8, "--graph", "media", *extra)

        def names(result):
            return {Path(hit["source"]["path"]).name for hit in result["evidence"]}

        try:
            note_id = run("ingest", "--root", notes, "--extensions", "md", "--embedding", "test")["source_id"]
            pic_id = run("ingest", "--root", pictures, "--extensions", "png", "--embedding", "test")["source_id"]
            baseline = search()
            assert "91.png" in names(baseline) and "late.md" not in names(baseline), baseline
            assert "91.png" not in names(search("--source-id", note_id))
            flags = ("--llm", "text", "--api-url", f"http://127.0.0.1:{server.server_port}/v1",
                     "--llm-model", "fixture", "--protocol", "chat_completions", "--key-file", keyfile)
            enhanced = search(*flags)
            hit = next(row for row in enhanced["evidence"] if "vindaloo-latch" in row["excerpt"])
            assert len(requests) == 2 and enhanced["stats"]["rerank_status"] == "expanded"
            assert [step["relation"] for step in hit["path"]] == ["REFERENCES_MEDIA", "REFERENCED_BY"], hit
            mode = "targeted"
            requests.clear()
            targeted = search(*flags)
            assert targeted["stats"]["llm_calls"] == 2 and targeted["stats"]["target_searches"] == 1, targeted["stats"]
            assert "late.md" in names(targeted) and any(hit["excerpt"] == pinned for hit in targeted["evidence"])
            mode = "question-only"
            planned = search("--llm", "plan", *flags[2:])
            assert planned["stats"]["rerank_status"] == "planned" and "late.md" in names(planned)
            mode = "forged"
            fallback = search(*flags)
            assert fallback["stats"]["rerank_status"] == "fallback" and names(fallback) == names(baseline)
            original = picture.read_bytes()
            Image.new("RGB", (160, 100), "red").save(picture)
            assert "91.png" not in names(search())
            picture.write_bytes(original)
            run("source-set", "--source-id", pic_id, "--enabled", "no")
            assert "91.png" not in names(search())
            recordings = root / "recordings"
            recordings.mkdir()
            video = recordings / "27.mp4"
            subprocess.run([str(args.ffmpeg), "-v", "error", "-f", "lavfi", "-i", "color=navy:s=160x100:r=8",
                            "-t", "10", "-c:v", "mpeg4", str(video)], check=True, timeout=30)
            video.with_suffix(".srt").write_text(
                "1\n00:00:04,000 --> 00:00:06,000\nLapis regulator calibration sealed.\n", encoding="utf-8")
            shard = run("large-source", "register", ws, recordings, "mp4", "test",
                        workspace_flag=False)["source_id"]
            run("large-source", "scan", ws, shard, workspace_flag=False)
            matched = run("multimodal-search", "--query", "Lapis regulator calibration sealed",
                          "--graph", "media", "--source-id", shard, "--top-k", 8)
            frames = [item for item in matched["evidence"] if item["relation"] == "ALIGNED_MEDIA"]
            assert any(item["source"]["visual"]["timestamp_ms"] == 5000 for item in frames), matched
            chat = root / "chat-export"
            chat.mkdir()
            Image.new("RGB", (160, 100), "green").save(chat / "83.png")
            (chat / "chat.json").write_text(json.dumps({"conversations": [{"conv_id": "test",
                "title": "Release log", "messages": [{"message_id": "1", "role": "user",
                "content": "Nautilus manifold inspection approved. The semaphore verdict is final.",
                "attachments": [{"attachment_id": "83", "export_relative_path": "83.png"}]}]}]}),
                encoding="utf-8")
            for index in range(5):
                (chat / f"brief-{index}.md").write_text(
                    f"Nautilus manifold checklist draft number {index}.", encoding="utf-8")
            chat_id = run("ingest", "--root", chat, "--extensions", "json,png,md", "--embedding", "test")["source_id"]
            chat_hits = run("multimodal-search", "--query", "Nautilus manifold inspection approved semaphore verdict",
                            "--graph", "media", "--source-id", chat_id)
            assert any(row["relation"] == "REFERENCES_MEDIA" and Path(row["source"]["path"]).name == "83.png"
                       for row in chat_hits["evidence"]), [(h["relation"], Path(h["source"]["path"]).name) for h in chat_hits["evidence"]]
            print("PASS references, chat attachment, two-hop proof, invalid-label fallback, staleness, scope, revocation and sharded video alignment")
        finally:
            server.shutdown()
            worker.join(timeout=5)


if __name__ == "__main__":
    main()
