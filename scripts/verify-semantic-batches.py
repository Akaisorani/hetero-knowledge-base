"""Cross-language memory candidates beyond the last 100 records. Local mock by default."""

import argparse
import json
import runpy
import subprocess
import tempfile
import threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

suite = runpy.run_path(str(Path(__file__).with_name("evaluate-memory-curation.py")))
Session = suite["Session"]
ROOT = Path(__file__).resolve().parents[1]
BIN = suite["BIN"]
pairs = [
    (
        "出行约定",
        "海岛机场自助打印登机牌必须隐藏证件号码。",
        "Kiosk",
        "The island airport boarding pass printer must mask passenger ID numbers.",
    ),
    (
        "设计标准",
        "珊瑚品牌的主色是深紫色，背景使用米白色。",
        "Visual check",
        "The Coral brand uses a deep violet primary color on a cream background.",
    ),
    (
        "差旅",
        "本季度国内出差报销只接受电子发票。",
        "Accounting",
        "Only electronic invoices qualify for domestic travel reimbursement this quarter.",
    ),
]


def run(tmp, key):
    rows = [(f"old{i}", t, b, "decision") for i, (t, b, _, _) in enumerate(pairs)]
    rows.extend(
        (
            f"log{i}",
            "Build summary",
            f"Cache eviction iteration {i} completed normally.",
            "summary",
        )
        for i in range(136)
    )
    rows.extend(
        (f"fresh{i}", t, b, "verification") for i, (_, _, t, b) in enumerate(pairs)
    )
    ws = tmp / "workspace"
    docs = tmp / "src"
    docs.mkdir()
    (docs / "base.md").write_text("general records")
    subprocess.run(
        [
            BIN / "kb.exe",
            "ingest",
            "--data-dir",
            ws,
            "--root",
            docs,
            "--model-dir",
            ROOT / ".local/models/multilingual-e5-small",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        timeout=90,
    )
    profile = tmp / "profile.json"
    profile.write_text(
        json.dumps(
            dict(
                version=1,
                workspace_id="lab",
                scope_id="work",
                principal_id="author",
                whole_workspace=True,
                allow_model=True,
                allow_excerpts=True,
                allow_memory=True,
                allow_write=True,
                data_dir=str(ws),
                kb_path=str(BIN / "kb.exe"),
            )
        )
    )
    client = Session(profile)
    try:
        for row in rows:
            client.put(*row)
    finally:
        client.close()

    def score():
        reader = Session(profile)
        try:
            return [
                any(
                    h["object_id"] == f"memory:old{i}"
                    for h in reader.call("recall_memories", query=q, limit=3)[
                        "citations"
                    ]
                )
                for i, (_, _, q, _) in enumerate(pairs)
            ]
        finally:
            reader.close()

    results = dict(
        records=len(rows),
        before=score(),
        provider="DeepSeek" if key else "local fixture",
    )

    class Editor(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            packet = json.loads(
                json.loads(self.rfile.read(int(self.headers["Content-Length"])))[
                    "messages"
                ][1]["content"]
            )
            if "review" in packet:
                reply = dict(keep=[n["n"] for group in packet["review"] for n in group])
            else:
                notes = packet["notes"]
                assert len(notes) <= 20
                lookup = {n["text"]: n["n"] for n in notes}
                reply = dict(
                    picks=[
                        dict(group=i, n=lookup[v], quote=v)
                        for i, (_, a, _, b) in enumerate(pairs)
                        if a in lookup and b in lookup
                        for v in [a, b]
                    ]
                )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    dict(
                        choices=[
                            dict(
                                finish_reason="stop",
                                message=dict(content=json.dumps(reply)),
                            )
                        ]
                    )
                ).encode()
            )

    server = None
    if not key:
        key = tmp / "mock-key"
        key.write_text("local-only-fixture")
        server = ThreadingHTTPServer(("127.0.0.1", 0), Editor)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        endpoint = (
            f"http://127.0.0.1:{server.server_port}/v1"
            if server
            else "https://api.deepseek.com"
        )
        cmd = suite["command"](profile) + [
            "--key-file",
            key,
            "--llm-model",
            "deepseek-flash",
            "--protocol",
            "chat_completions",
            "--api-url",
            endpoint,
        ]
        results["batch"] = json.loads(subprocess.check_output(cmd, timeout=125))
        results["after"] = score()
        print(results, flush=True)
        assert (
            results["batch"]["semantic_promotions"] > 0
            and not results["batch"]["vector_fallback"]
        )
        if server:
            assert all(results["after"])
            again = json.loads(subprocess.check_output(cmd, timeout=125))
            assert again["new_vectors"] <= 76 and not again["vector_fallback"]
        return results
    finally:
        if server:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--key-file",
        type=Path,
        help="Opt in to a live DeepSeek request with the synthetic notes",
    )
    ap.add_argument("--output", type=Path)
    args = ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="kb-memory-e5-") as directory:
        report = run(Path(directory), args.key_file)
    if args.output:
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
