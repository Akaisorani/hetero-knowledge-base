"""Exercise a local Codex app-server's MCP connection without an account or model."""
import argparse
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import tempfile
import threading
import time


def verify(bridge, codex):
    with tempfile.TemporaryDirectory(prefix="kb-host-", ignore_cleanup_errors=True) as root:
        root = Path(root)
        data = root / "中文 workspace"
        data.mkdir()
        (data / ".knowledge-workspace").write_bytes(b"hetero-knowledge-base/workspace-v1\n")
        profile = root / "synthetic.json"
        profile.write_text(json.dumps(dict(version=1, workspace_id="test", scope_id="group",
                                           principal_id="agent", data_dir=str(data),
                                           allow_write=True, allow_excerpts=True)), encoding="utf-8")
        home = root / "codex"
        home.mkdir()
        (home / "config.toml").write_text(
            'model = "test"\nmodel_provider = "test-local"\n'
            '[model_providers.test-local]\nname = "test-local"\nwire_api = "responses"\n'
            'base_url = "http://127.0.0.1:9/v1"\n'
            '[mcp_servers.heterokb]\ncommand = ' + json.dumps(str(bridge)) +
            '\nargs = ' + json.dumps(["--profile", str(profile)]) + '\n', encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k.upper() in
               {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP",
                "LOCALAPPDATA", "APPDATA", "USERPROFILE", "HOME", "LANG"}}
        env["CODEX_HOME"] = str(home)
        pipe = subprocess.Popen([codex, "app-server"], cwd=root, env=env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, encoding="utf-8")
        events = queue.Queue()

        def read():
            for line in pipe.stdout:
                events.put(json.loads(line))
            events.put({"eof": True})

        threading.Thread(target=read, daemon=True).start()
        seq = 0

        def send(method, params=None, notify=False):
            nonlocal seq
            request = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                request["params"] = params
            if not notify:
                seq += 1
                request["id"] = seq
            pipe.stdin.write(json.dumps(request) + "\n")
            pipe.stdin.flush()
            if notify:
                return
            end = time.monotonic() + 45
            while time.monotonic() < end:
                item = events.get(timeout=max(0.1, end - time.monotonic()))
                if item.get("eof"):
                    raise RuntimeError("Codex exited before response to " + method)
                if item.get("id") == seq:
                    if "error" in item:
                        raise RuntimeError(f"{method}: {item['error']}")
                    return item["result"]
            raise RuntimeError("Codex request timed out: " + method)

        try:
            send("initialize", {"clientInfo": {"name": "kb_integration_test", "version": "1"},
                                "capabilities": {"experimentalApi": True}})
            send("initialized", notify=True)
            thread = send("thread/start", {"cwd": str(root), "ephemeral": True, "sandbox": "read-only"})["thread"]["id"]
            result = send("mcpServerStatus/list", {"threadId": thread, "serverName": "heterokb"})
            assert "search_knowledge" in json.dumps(result), result

            def tool(name, args):
                result = send("mcpServer/tool/call", dict(threadId=thread, server="heterokb", tool=name, arguments=args))
                if result.get("isError"):
                    raise RuntimeError(result["content"])
                return result.get("structuredContent") or json.loads(result["content"][0]["text"])

            args = dict(kind="record.put", idempotency_key="codex-run-1", expected_revision=0,
                        record_id="linux-report", text="Synthetic test: Linux passed.")
            published = tool("apply_knowledge_change", args)
            assert tool("apply_knowledge_change", args)["job_id"] == published["job_id"]
            hit = tool("search_knowledge", {"query": "Linux"})["citations"][0]
            cited = tool("get_evidence", {"object_id": hit["object_id"], "file_version": hit["file_version"]})
            assert cited["text"] == args["text"]
            send("thread/unsubscribe", {"threadId": thread})
            print("Codex app-server discovered tools and wrote, replayed, searched and read a versioned citation.")
        finally:
            pipe.stdin.close()
            try:
                pipe.wait(5)
            except subprocess.TimeoutExpired:
                pipe.kill()
                pipe.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bridge", type=Path, required=True)
    parser.add_argument("--codex", default=shutil.which("codex"))
    options = parser.parse_args()
    verify(options.bridge.resolve(strict=True), options.codex)
