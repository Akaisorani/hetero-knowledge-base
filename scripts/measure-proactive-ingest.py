"""Paired scan timing with and without an in-flight proactive model request."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
import json
from math import ceil
from pathlib import Path
import random
from statistics import median
import subprocess
from threading import Event, Thread
import time

bench = import_module("evaluate-proactive")
pilot = bench.pilot


def pair(kb, root, active):
    root.mkdir(parents=True)
    first, second, data = (root / name for name in ("indexed", "incoming", "workspace"))
    first.mkdir()
    second.mkdir()
    (first / "old.txt").write_text("A verified source already published in the workspace.", encoding="utf-8")
    for idx in range(12):
        (second / f"record{idx}.txt").write_text((f"Synthetic publication canary {idx}. " * 44), encoding="utf-8")
    bench.command(kb, "ingest", "--root", first, "--embedding", "test", "--data-dir", data)
    pending, release = Event(), Event()

    class Mock(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            excerpt = json.loads(body["messages"][-1]["content"])
            pending.set()
            if not release.wait(20):
                self.send_error(503)
                return
            objects = [{"object_id": item["object_id"], "entities": [], "relations": [], "claims": []}
                       for item in excerpt["objects"]]
            payload = json.dumps({"choices": [{"finish_reason": "stop", "message": {
                "content": json.dumps({"objects": objects})}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with ThreadingHTTPServer(("127.0.0.1", 0), Mock) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        worker = None
        try:
            if active:
                env = {**pilot.kb_env(), "KB_LLM_API_URL": f"http://127.0.0.1:{server.server_port}/v1",
                       "KB_LLM_API_KEY": "fixture-key", "KB_LLM_MODEL": "fixture",
                       "KB_LLM_PROTOCOL": "chat_completions", "KB_LLM_PROFILE": "proactive-latency"}
                worker = subprocess.Popen([kb, "__maintain-facts", data, first], env=env,
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                assert pending.wait(10), "background model request did not start"
            start = time.perf_counter()
            result = bench.command(kb, "ingest", "--root", second, "--embedding", "test", "--data-dir", data)
            elapsed = (time.perf_counter() - start) * 1000
            assert result["generation"] == 2 and result["scan"]["added"] == 12
            search = bench.command(kb, "search", "publication canary", "--data-dir", data,
                                   "--retrieval-mode", "lexical", "--hops", "0")
            assert search["generation"] == 2 and search["evidence"]
        finally:
            release.set()
            if worker:
                _, stderr = worker.communicate(timeout=20)
                assert worker.returncode != 0 and b"generation changed" in stderr, "stale maintenance must be requeued"
            server.shutdown()
            thread.join(timeout=2)
    return round(elapsed, 2)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--pairs", type=int, default=8)
    args = parser.parse_args()
    root = args.run.resolve()
    root.mkdir(parents=True, exist_ok=False)
    kb = args.kb.resolve()
    rng = random.Random(2391)
    results = []
    for index in range(args.pairs):
        order = [False, True]
        rng.shuffle(order)
        results.append({("in_flight" if active else "off"): pair(kb, root / f"{index}-{active}", active)
                        for active in order})

    def stats(key):
        values = sorted(row[key] for row in results)
        return {"p50_ms": round(median(values), 2), "p95_ms": values[ceil(0.95 * len(values)) - 1]}

    report = {"pairs": results, "off": stats("off"), "in_flight": stats("in_flight"),
              "files_per_scan": 12, "embedding": "test", "verified_generation_and_search_before_model_reply": True}
    pilot.dump(root / "latency.json", report)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
