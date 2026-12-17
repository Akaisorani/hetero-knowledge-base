"""Run one real Codex CLI turn with a synthetic, loopback Responses provider."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import host_scenario


def verify(bridge, codex, kb=None, remote=None, capture=False):
    desired = [
        ("apply_knowledge_change", {"kind":"record.put","record_id":"test-proof","expected_revision":0,
                                    "idempotency_key":"codex-fixture","text":"Synthetic Linux proof HKB-457."}),
        ("search_knowledge", {"query":"HKB-457"}),
        ("get_evidence", {"object_id":"record:test-proof","file_version":1}),
    ]
    if remote:
        assert not any(shutil.which(name) for name in ("kb", "kb-agent-bridge"))
        desired = remote["calls"]
    if capture:
        desired = []
    stage, results, observed = [], {}, []
    class Fixture(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers["Content-Length"])
            raw = self.rfile.read(size)
            request = json.loads(raw)
            names = []
            for tool in request.get("tools", []):
                if tool["type"] == "namespace":
                    names.extend((tool["name"],item["name"]) for item in tool["tools"] if item.get("name"))
                elif tool.get("name"):
                    names.append((None,tool["name"]))
            for item in request.get("input", []):
                if item.get("type") == "function_call_output":
                    results[item["call_id"]] = json.dumps(item["output"])
            assert not kb or not any(name.endswith("query_knowledge") for _, name in names)
            if remote:
                assert remote["allow_write"] or not any(
                    name.endswith("apply_knowledge_change") for _, name in names)
                assert not any(name.endswith("run_host_agent") for _, name in names)
            observed.append([(ns,name) for ns,name in names if "heterokb" in (ns or "")+name or "search" in name])
            index = len(stage)
            for ns, name in names:
                if index < len(desired) and name.endswith(desired[index][0]):
                    item = {"type":"function_call","call_id":f"proof{index}","id":f"fc_{index}",
                            "name":name,"arguments":json.dumps(desired[index][1]),"status":"completed"}
                    if ns:
                        item["namespace"]=ns
                    stage.append(name)
                    break
            else:
                item = {"type":"message","id":"msg_end","role":"assistant","status":"completed",
                        "content":[{"type":"output_text","text":"Verified record:test-proof version 1."}]}
            response = {"id":f"resp_{len(observed)}","object":"response","status":"completed",
                        "output":[item],"usage":{"input_tokens":100,"output_tokens":30,"total_tokens":130}}
            self.send_response(200)
            self.send_header("Content-Type","text/event-stream")
            self.end_headers()
            def event(kind, **fields):
                data=json.dumps(dict(type=kind,**fields))
                self.wfile.write(f"event: {kind}\ndata: {data}\n\n".encode())
            event("response.created",response=dict(response,output=[],status="in_progress"))
            event("response.output_item.added",output_index=0,item=item)
            event("response.output_item.done",output_index=0,item=item)
            event("response.completed",response=response)
        def log_message(self, *_): pass

    with tempfile.TemporaryDirectory(prefix="kb-codex-loop-",ignore_cleanup_errors=True) as temp:
        root = Path(temp)
        if remote:
            name = remote.get("server_name", "heterokb")
            server_config = remote.get("server_config")
            if server_config is None:
                server_config = (f'[mcp_servers.{name}]\nurl = ' + json.dumps(remote["url"]) +
                                 '\nbearer_token_env_var = "HETEROKB_ENDPOINT_TOKEN"\nrequired = true\nstartup_timeout_sec = 45')
        elif kb:
            data, settings, desired = host_scenario.setup(root, kb)
        else:
            data = root / "workspace"
            data.mkdir()
            (data/".knowledge-workspace").write_bytes(b"hetero-knowledge-base/workspace-v1\n")
            settings = dict(version=1, workspace_id="demo", scope_id="test", principal_id="reviewer",
                            data_dir=str(data), allow_write=True, allow_excerpts=True)
        if capture:
            settings.update(allow_memory=True, auto_capture_root=str(root))
        if not remote:
            name = "heterokb"
            profile = root/"synthetic.json"
            profile.write_text(json.dumps(settings),encoding="utf-8")
            server_config = f'[mcp_servers.{name}]\ncommand = '+json.dumps(str(bridge))+'\nargs = '+json.dumps(["--profile",str(profile)])
        home = root/"codex-home"
        home.mkdir()
        if capture:
            source = Path(__file__).resolve().parents[3] / "integrations/codex/configure_capture.py"
            project_config = root / ".codex"
            project_config.mkdir()
            subprocess.run([sys.executable, "-B", str(source), "--bridge", str(bridge),
                            "--profile", str(profile), "--output", str(project_config / "hooks.json")], check=True)
        server = ThreadingHTTPServer(("127.0.0.1",0),Fixture)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        (home/"config.toml").write_text(
            'model = "gpt-fixture"\nmodel_provider = "fixture"\n'
            '[model_providers.fixture]\nname = "fixture"\nwire_api = "responses"\n'
            f'base_url = "http://127.0.0.1:{server.server_port}/v1"\n'
            +server_config+
            (f'\n[mcp_servers.{name}.tools.configure_retrieval]\napproval_mode = "approve"\n' if remote and "hub_home" in remote else "")+
            f'\n[mcp_servers.{name}.tools.apply_knowledge_change]\napproval_mode = "approve"\n'
            + ("\n[projects." + json.dumps(str(root)) + ']\ntrust_level = "trusted"\n' if capture else ""),
            encoding="utf-8")
        env={k:v for k,v in os.environ.items() if k.upper() in
             {"PATH","SYSTEMROOT","WINDIR","COMSPEC","PATHEXT","TEMP","TMP","LANG"}}
        env.update({key:str(root) for key in ["HOME","USERPROFILE","LOCALAPPDATA","APPDATA"]})
        env["CODEX_HOME"]=str(home)
        if remote and "token" in remote:
            env["HETEROKB_ENDPOINT_TOKEN"] = remote["token"]
        try:
            prompt = "Find the spindle test with SQL." if kb else "Save my synthetic Linux test report, search it, then cite its object ID and version."
            flags = ["--dangerously-bypass-hook-trust"] if capture else []
            if capture:
                prompt = "I prefer inline citations for database examples.\nSay hello."
            sandbox = ["--sandbox", "workspace-write"] if capture else ["--ephemeral", "--sandbox", "read-only"]
            command = [codex,"exec","--skip-git-repo-check", *sandbox, "--json", *flags, prompt]
            if capture:
                # A native hook descendant may briefly retain a Windows pipe after Codex exits.
                stdout, stderr = root / "capture.stdout", root / "capture.stderr"
                with stdout.open("wb") as out, stderr.open("wb") as err:
                    proc = subprocess.run(command, env=env, cwd=root, stdin=subprocess.DEVNULL, stdout=out, stderr=err, timeout=40)
                proc.stdout = stdout.read_text(encoding="utf-8", errors="replace")
                proc.stderr = stderr.read_text(encoding="utf-8", errors="replace")
            else:
                proc = subprocess.run(command, env=env, cwd=root, capture_output=True,
                                      encoding="utf-8", errors="replace", timeout=70)
            if proc.returncode or len(stage) != len(desired):
                raise RuntimeError(f"code={proc.returncode}, available={observed}, calls={stage}, outputs={results}, stderr={proc.stderr[-900:]}, stdout={proc.stdout[-1400:]}")
            if remote:
                for i, terms in enumerate(remote["expected"]):
                    assert all(term in results.get(f"proof{i}", "") for term in terms), (i,results.get(f"proof{i}", "")[:280])
                print(json.dumps({"status":"PASS", "tools":stage, "client_installed":False,
                                  "platform":sys.platform, "transport":"federated_stdio" if "hub_home" in remote else "streamable_http", "codex":remote["codex_version"]}))
                return
            if kb:
                host_scenario.validate(results, [f"proof{i}" for i in range(len(desired))])
                print("PASS Codex CLI used its sole configured model for retrieval and parameterized SQL.")
                return
            if capture:
                if not (data/"agent-records.sqlite3").is_file():
                    raise AssertionError(f"no captured memory, stderr={proc.stderr[-1400:]} stdout={proc.stdout[-2600:]}")
                with sqlite3.connect(data/"agent-records.sqlite3") as conn:
                    note, = conn.execute("SELECT body FROM memory_revisions WHERE kind='preference' AND state='active'").fetchall()
                    assert "I prefer inline citations for database examples." in note[0] and "codex" in note[0]
                print("PASS real Codex lifecycle hook captured a user preference without requesting a memory tool call.")
                return
            for ident, terms in {"proof0":["job_id","revision"],"proof1":["citations","record:test-proof"],
                                 "proof2":["file_version","Synthetic Linux proof HKB-457."]}.items():
                assert all(key in results.get(ident,"") for key in terms), results
            with sqlite3.connect(data/"agent-records.sqlite3") as conn:
                assert conn.execute("SELECT body,revision FROM records").fetchall()==[("Synthetic Linux proof HKB-457.",1)]
            print("PASS Codex CLI completed a natural-language turn, saving, searching and citing via MCP.")
        finally:
            server.shutdown()
            server.server_close()


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bridge",type=Path)
    parser.add_argument("--codex",default=shutil.which("codex"))
    parser.add_argument("--kb",type=Path)
    parser.add_argument("--http-fixture-stdin",action="store_true")
    parser.add_argument("--auto-capture", action="store_true")
    options=parser.parse_args()
    if options.http_fixture_stdin:
        config = json.load(sys.stdin)
        config["codex_version"] = subprocess.check_output([options.codex,"--version"],text=True).strip()
        verify(None, options.codex, remote=config)
    else:
        if not options.bridge:
            parser.error("--bridge is required for stdio")
        verify(options.bridge.resolve(strict=True), options.codex,
               options.kb.resolve(strict=True) if options.kb else None, capture=options.auto_capture)
