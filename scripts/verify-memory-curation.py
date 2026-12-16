"""Exercise local curation with an untrusted model, a revoked profile and current feedback."""

import json
import runpy
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

suite = runpy.run_path(str(Path(__file__).with_name("evaluate-memory-curation.py")))
Session = suite["Session"]


def verify(base):
    rows = [
        (
            "a",
            "Cold cutover",
            "Require both zones before enabling payments.",
            "decision",
        ),
        ("b", "故障验证", "支付启用前已核对两个可用区。", "verification"),
    ]
    profile = suite["fixture"](base, rows)
    initial = json.loads(profile.read_text())
    restricted = dict(initial, allow_write=False)
    flag = "bad"
    calls = []

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            packet = json.loads(
                json.loads(self.rfile.read(int(self.headers["Content-Length"])))[
                    "messages"
                ][1]["content"]
            )
            calls.append(packet)
            if "review" in packet:
                answer = {"keep": [0, 99] if flag == "add" else [0, 1]}
            else:
                notes = packet["notes"]
                assert {n["text"] for n in notes} == {r[2] for r in rows}
                group = [dict(n=n["n"], group=1, quote=n["text"]) for n in notes]
                if flag == "bad":
                    group[0]["quote"] = "not a real quote"
                if flag == "revoke":
                    profile.write_text(json.dumps(restricted))
                answer = {"picks": group}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "choices": [
                            dict(
                                finish_reason="stop",
                                message={"content": json.dumps(answer)},
                            )
                        ]
                    }
                ).encode()
            )

    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    key = base / "fixture-key"
    key.write_text("fake-for-loopback-only")

    def attempt(success):
        proc = subprocess.run(
            suite["command"](profile)
            + [
                "--key-file",
                key,
                "--api-url",
                f"http://127.0.0.1:{server.server_port}/v1",
                "--protocol",
                "chat_completions",
                "--llm-model",
                "fixture",
            ],
            capture_output=True,
            timeout=30,
        )
        assert (proc.returncode == 0) == success, proc.stderr
        return json.loads(proc.stdout) if success else None

    try:
        for deny in [
            restricted,
            dict(initial, allow_model=False),
            dict(initial, allow_memory=False),
        ]:
            profile.write_text(json.dumps(deny))
            attempt(False)
        assert not calls
        profile.write_text(json.dumps(initial))
        for flag in ["bad", "add", "revoke"]:
            before = len(calls)
            attempt(False)
            assert len(calls) - before == (2 if flag == "add" else 1)
            profile.write_text(json.dumps(initial))
            client = Session(profile)
            assert not client.call("recall_memories", mode="handbook")["citations"]
            client.close()
        flag = "ok"
        assert attempt(True)["groups"] == 1
        before = len(calls)
        assert not attempt(True)["model_calls"] and len(calls) == before
        other = base / "peer.json"
        other.write_text(json.dumps(dict(initial, principal_id="peer")))
        peer = Session(other)
        assert not peer.call("recall_memories", mode="handbook")["citations"]
        peer.close()
        client = Session(profile)

        def recall():
            return [
                h["object_id"]
                for h in client.call("recall_memories", query="Cold cutover")[
                    "citations"
                ]
            ]

        assert recall() == ["memory:a", "memory:b"]
        for i in range(2):
            client.call(
                "report_retrieval_feedback",
                query="Cold cutover",
                task_id=f"trial{i}",
                object_id="memory:b",
                file_version=1,
                outcome="irrelevant",
                reason="wrong_topic",
            )
            assert len(recall()) == 2 - i
        assert len(client.call("recall_memories", query="cutover")["citations"]) == 2
        client.put("b", "New note", "An unrelated revision.", "verification", rev=1)
        assert not client.call("recall_memories", mode="handbook")["citations"]
        assert len(client.call("recall_memories", query="cutover")["citations"]) == 1
        client.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    print(
        "PASS grant, bad quote, review injection, mid-call revocation, reuse, isolation, scoped votes and invalidation"
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="hkb-curation-guard-") as directory:
        verify(Path(directory))
