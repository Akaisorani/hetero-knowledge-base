"""Exercise the CLI model client offline with an isolated profile and mock provider."""

import argparse
import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from integrations.connectors import templates  # noqa: E402


class Model(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.calls.append((self.path, self.headers, json.loads(body)))
        content = json.dumps(self.server.reply)
        if self.path == "/v1/chat/completions":
            response = {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}
        elif self.path == "/v1/responses":
            response = {
                "status": "completed",
                "output": [
                    {"type": "message", "content": [{"type": "output_text", "text": content}]}
                ],
            }
        elif self.path == "/v1/messages":
            response = {"stop_reason": "end_turn", "content": [{"type": "text", "text": content}]}
        else:
            self.send_error(404)
            return
        payload = json.dumps(response).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def verify(kb, directory, server):
    workspace = directory / "workspace"
    workspace.mkdir()
    sentinel = "private-fixture-" + uuid.uuid4().hex
    (workspace / "private.txt").write_text(sentinel, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("KB_", "DEEPSEEK_"))}
    env.update(
        LOCALAPPDATA=str(directory),
        XDG_CONFIG_HOME=str(directory),
        HOME=str(directory),
        KB_LLM_PROFILE="connector-test-" + uuid.uuid4().hex,
        KB_LLM_API_KEY="synthetic-connector-fixture",
        KB_LLM_API_URL=f"http://127.0.0.1:{server.server_port}/v1",
        KB_LLM_MODEL="connector-fixture",
    )
    url = "https://guide.example.org/manual/"
    description = f"每隔 8 分钟同步 {url} 的正文"
    request = templates.plan_request(description)
    server.reply = {"template": "web", "url": url, "selector": "main", "every_minutes": 8}
    server.calls = []

    def invoke(protocol):
        env["KB_LLM_PROTOCOL"] = protocol
        result = subprocess.run(
            [kb, "__connector-plan"],
            cwd=workspace,
            env=env,
            input=json.dumps(request).encode(),
            capture_output=True,
            timeout=40,
        )
        assert env["KB_LLM_API_KEY"].encode() not in result.stdout + result.stderr
        assert result.returncode == 0, result.stderr.decode("utf-8", "replace")[:300]
        assert len(server.calls) == 1
        path, headers, body = server.calls.pop()
        assert body["model"] == env["KB_LLM_MODEL"]
        assert sentinel not in json.dumps(body) and env["KB_LLM_API_KEY"] not in json.dumps(body)
        if protocol == "anthropic_messages":
            assert headers["x-api-key"] == env["KB_LLM_API_KEY"]
        else:
            assert headers["Authorization"] == "Bearer " + env["KB_LLM_API_KEY"]
        if protocol == "responses":
            assert path == "/v1/responses" and body["store"] is False
            system, prompt = body["instructions"], body["input"]
        elif protocol == "anthropic_messages":
            assert path == "/v1/messages" and len(body["messages"]) == 1
            system, prompt = body["system"], body["messages"][0]["content"]
        else:
            assert path == "/v1/chat/completions"
            assert [m["role"] for m in body["messages"]] == ["system", "user"]
            system, prompt = (m["content"] for m in body["messages"])
        assert system == request["system"]
        assert json.loads(prompt) == {"description": description}
        return templates.validate_plan(json.loads(result.stdout), description)

    for protocol in ("chat_completions", "responses", "anthropic_messages"):
        plan = invoke(protocol)
        assert plan["url"] == url and plan["selector"] == "main" and plan["every_minutes"] == 8
        print("PASS connector planning via", protocol)
    server.reply["url"] = "https://other.example.org/"
    try:
        invoke("chat_completions")
    except ValueError as error:
        assert "unrequested URL" in str(error)
    else:
        raise AssertionError("accepted an unrequested model URL")
    print("PASS restricted prompt and model URL validation")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", type=Path, default=ROOT / "target/debug/kb.exe")
    args = parser.parse_args()
    with (
        tempfile.TemporaryDirectory() as tmp,
        http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model) as mock,
    ):
        worker = threading.Thread(target=mock.serve_forever, daemon=True)
        worker.start()
        try:
            verify(args.kb.resolve(strict=True), Path(tmp), mock)
        finally:
            mock.shutdown()
            worker.join()
