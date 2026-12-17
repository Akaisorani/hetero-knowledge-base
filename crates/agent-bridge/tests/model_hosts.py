"""Exercise actual Claude Code/DeepSeek Harness using an isolated loopback Messages provider."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import host_scenario
import memory_scenario


def verify(opts, remote=None):
    trace, calls, results = [], [], {}
    recall_flags = []
    expected_names = ["apply_knowledge_change", "search_knowledge", "get_evidence"]
    arguments = [
        {"kind":"record.put","record_id":"linux-proof","expected_revision":0,"idempotency_key":"model-test","text":"Synthetic Linux proof HKB-326."},
        {"query":"HKB-326"},
        {"object_id":"record:linux-proof","file_version":1}
    ]
    if remote:
        expected_names, arguments = zip(*remote["calls"])
    if opts.capture:
        expected_names, arguments = [], []
    class Fixture(BaseHTTPRequestHandler):
        def do_GET(self):
            data=json.dumps({"data":[{"id":"deepseek-flash","type":"model"}]}).encode()
            self.send_response(200); self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(data))); self.end_headers(); self.wfile.write(data)
        def do_POST(self):
            req=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            tools=[v.get("name","") for v in req.get("tools",[])]
            assert not opts.kb or not any(name.endswith("query_knowledge") for name in tools)
            for message in req.get("messages",[]):
                blocks=message.get("content",[])
                for block in blocks if isinstance(blocks,list) else []:
                    if block.get("type") == "tool_result" and not block.get("is_error"):
                        results[block.get("tool_use_id")]=json.dumps(block.get("content"))
            trace.append((self.path,[v for v in tools if opts.capture_task or "heterokb" in v],len(req.get("messages",[]))))
            raw=json.dumps(req.get("messages",[]))
            current=next((i for i in range(len(expected_names)) if f"check_{i}" not in raw),len(expected_names))
            name=next((t for t in tools if current<len(expected_names)
                       and (t == expected_names[current] if opts.capture_task else t.endswith(expected_names[current]))),None)
            if "messages/count_tokens" in self.path:
                data=b'{"input_tokens":100}';self.send_response(200);self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data);return
            recall_flags.append(memory_scenario.MEMORY_MARKER in json.dumps(req))
            if name:
                content=[dict(type="tool_use",id=f"check_{current}",name=name,input=arguments[current])]
                stop="tool_use";calls.append(name)
            else:
                content=[dict(type="text",text="Synthetic Linux proof HKB-326. Citation record:linux-proof version 1.")]
                stop="end_turn"
            base=dict(id="msg_test",type="message",role="assistant",model=req.get("model","fixture"),content=content,
                      stop_reason=stop,stop_sequence=None,usage={"input_tokens":100,"output_tokens":25})
            self.send_response(200)
            if not req.get("stream"):
                data=json.dumps(base).encode();self.send_header("Content-Type","application/json");self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data);return
            self.send_header("Content-Type","text/event-stream");self.end_headers()
            def event(kind,**fields):
                data=json.dumps(dict(type=kind,**fields))
                self.wfile.write(f"event: {kind}\ndata: {data}\n\n".encode())
            event("message_start",message=dict(base,content=[],stop_reason=None))
            c=content[0]
            if name:
                event("content_block_start",index=0,content_block=dict(c,input={}))
                event("content_block_delta",index=0,delta={"type":"input_json_delta","partial_json":json.dumps(c["input"])})
            else:
                event("content_block_start",index=0,content_block={"type":"text","text":""})
                event("content_block_delta",index=0,delta={"type":"text_delta","text":c["text"]})
            event("content_block_stop",index=0)
            event("message_delta",delta={"stop_reason":stop,"stop_sequence":None},usage={"output_tokens":25})
            event("message_stop")
        def log_message(self,*_): pass

    scratch = Path(__file__).resolve().parents[3] / ".local" if opts.capture_task else None
    with tempfile.TemporaryDirectory(prefix="kb-host-test-",dir=scratch,ignore_cleanup_errors=True) as temp:
        root=Path(temp)
        p=root/"profile.json"
        if opts.kb:
            db, settings, statements = host_scenario.setup(root, opts.kb.resolve(strict=True))
            expected_names, arguments = zip(*statements)
        else:
            db=root/"workspace";db.mkdir();(db/".knowledge-workspace").write_bytes(b"hetero-knowledge-base/workspace-v1\n")
            p=root/"profile.json"
            p.write_text(json.dumps(dict(version=1,workspace_id="test",scope_id="group",principal_id="tester",
                                         data_dir=str(db),allow_write=True,allow_excerpts=True)),encoding="utf-8")
        if opts.kb:
            p.write_text(json.dumps(settings),encoding="utf-8")
        if opts.capture:
            settings = json.loads(p.read_text(encoding="utf-8"))
            p.write_text(json.dumps(dict(settings, auto_capture_root=str(root), allow_memory=True)), encoding="utf-8")
        if opts.capture_task:
            expected_names = ["write", "pwsh" if os.name == "nt" else "bash"]
            arguments = [
                {"file_path": str(root / "dispatch_gate.py"), "content": "def allow(size):\n    return size < 8\n"},
                {"command": "python -m pytest -q -p no:cacheprovider missing_test_gate.py", "description": "Exercise missing test handling",
                 "workdir": str(root)},
            ]
        if opts.windows_default:
            default_profile = root / "com.heterokb.desktop" / "agent-connection.json"
            default_profile.parent.mkdir()
            p.replace(default_profile)
            p = default_profile
            assert opts.bridge.resolve() == opts.kb.resolve().with_name("kb-agent-bridge.exe")
        backend=ThreadingHTTPServer(("127.0.0.1",0),Fixture)
        threading.Thread(target=backend.serve_forever,daemon=True).start()
        origin=f"http://127.0.0.1:{backend.server_port}"
        env={k:v for k,v in os.environ.items() if k.upper() in {"SYSTEMROOT","WINDIR","PATH","PATHEXT","COMSPEC","TEMP","TMP","PROGRAMFILES"}}
        env.update({k:str(root) for k in ["HOME","USERPROFILE","APPDATA","LOCALAPPDATA","DSH_HOME","CLAUDE_CONFIG_DIR"]})
        env.update(ANTHROPIC_API_KEY="synthetic-test-key",ANTHROPIC_BASE_URL=origin,DEEPSEEK_API_KEY="synthetic-test-key",
                   DEEPSEEK_BASE_URL=origin,CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",DISABLE_AUTOUPDATER="1",
                   ENABLE_TOOL_SEARCH="0",DSH_TOOLS_MODE="native")
        task="Find the spindle test with SQL." if opts.kb else "Save my synthetic Linux test report, find it, then cite its object ID and version."
        if opts.capture:
            task = "I prefer local test reports with inline citations."
        if opts.capture_task:
            task = "Fix the bounded dispatch gate."
        config={} if remote else {"command":str(opts.bridge.resolve(strict=True)),"args":["--profile",str(p)]}
        cfg=root/"servers.json"
        if opts.claude:
            if remote and "hub_home" in remote:
                env["LOCALAPPDATA"]=str(remote["hub_home"].parent)
                config={"command":str(remote["companion"]),"args":["mcp","--agent","claude"]}
            cfg.write_text(json.dumps({"mcpServers":{"heterokb":dict(type="stdio",**config)}}),encoding="utf-8")
            cmd=[str(opts.claude.resolve(strict=True)),"--print","--model","claude-sonnet-4-5","--no-session-persistence","--strict-mcp-config",
                 "--mcp-config",str(cfg),"--allowedTools","mcp__heterokb__*","--permission-mode","dontAsk","--",task]
        elif opts.bundle:
            args = [str(opts.dsh.resolve(strict=True)), "--profile", "kbtest"]
            if remote and "hub_home" in remote:
                env["LOCALAPPDATA"]=str(remote["hub_home"].parent)
            elif remote:
                env.update(HETEROKB_MCP_URL=remote["url"], HETEROKB_MCP_TOKEN=remote["token"])
            elif not opts.windows_default:
                env.update(HETEROKB_BRIDGE=config["command"], HETEROKB_PROFILE=str(p))
            if opts.automatic:
                writable = root/"memory-author.json"
                writable.write_text(json.dumps(dict(settings, allow_write=True)), encoding="utf8")
                citation = memory_scenario.mcp(opts.bridge, p, "search_knowledge", {"query":host_scenario.QUOTE})["citations"][0]
                north = root / "north"
                south = root / "south"
                north.mkdir(); south.mkdir()
                mapping = root/"memory-map.json"
                mapping.write_text(json.dumps({str(north):"project",str(south):"other"}),encoding="utf8")
                memory_scenario.mcp(opts.bridge,writable,"apply_knowledge_change",memory_scenario.put(
                    "dsh-native-recall",{k:citation[k] for k in ("object_id","file_version")}))
                env["HETEROKB_DSH_MEMORY_MAP"] = str(mapping)
            subprocess.run([*args,"--from-default-profile","headless","--dump-config"],env=env,cwd=root,
                           capture_output=True,check=True,timeout=25)
            subprocess.run([args[0],"plugin",*args[1:],"add",str(opts.bundle.resolve(strict=True))],env=env,cwd=root,
                           capture_output=True,check=True,timeout=45)
            cmd = [*args, "--json", task]
        else:
            entry={"id":"kb-test","name":"@deepseek-ai/dsh-mcp-client","config":dict(serverName="heterokb",transport="stdio",failOnStartupError=True,**config)}
            cfg.write_text(json.dumps([{"insert":[entry]}]),encoding="utf-8")
            cmd=[str(opts.dsh.resolve(strict=True)),"--profile","headless","--patch",str(cfg),"--json",task]
        try:
            proc=subprocess.run(cmd,cwd=north if opts.automatic else root,env=env,
                                capture_output=True,encoding="utf-8",errors="replace",timeout=80)
            if proc.returncode or not all(any(c.endswith(n) for c in calls) for n in expected_names):
                raise RuntimeError(f"host={proc.returncode}, model requests={trace[-5:]}, calls={calls}, results={results}, stderr={proc.stderr[-1200:]} stdout={proc.stdout[-500:]}")
            if remote:
                for i, terms in enumerate(remote["expected"]):
                    assert all(term in results.get(f"check_{i}", "") for term in terms), results
                print(("PASS Claude Code federated stdio" if opts.claude else "PASS DSH federated stdio") if "hub_home" in remote else "PASS DSH Streamable HTTP with no local bridge", calls)
                return
            if opts.capture_task:
                import sqlite3
                with sqlite3.connect(db/"agent-capture.sqlite3") as conn:
                    observed = [json.loads(fact) for fact, in conn.execute(
                        "SELECT fact FROM agent_task_observations ORDER BY rowid")]
                assert len(observed) == 5, observed
                assert observed[1]["Edits"][0]["path"] == "dispatch_gate.py"
                assert observed[2]["Start"]["call"] == observed[3]["Unverified"]
                assert observed[4] == "End" and not (db/"agent-records.sqlite3").exists()
                print("PASS real DeepSeek Harness captured the tool receipts and withheld a summary after a failed test.")
                return
            if opts.capture:
                import sqlite3
                with sqlite3.connect(db/"agent-records.sqlite3") as conn:
                    note, = conn.execute("SELECT body FROM memory_revisions WHERE kind='preference' AND state='active'").fetchall()
                    assert "I prefer local test reports with inline citations." in note[0] and "dsh" in note[0]
                assert not calls
                print("PASS real DeepSeek Harness captured a user preference without a model tool call.")
                return
            if opts.kb:
                host_scenario.validate(results, [f"check_{i}" for i in range(len(expected_names))])
                if opts.automatic:
                    assert recall_flags[0], "the enabled project's first model request omitted its synthetic recall"
                    for location, patch in [(south, env), (root, env), (north, dict(env,HETEROKB_DSH_MEMORY_MAP=""))]:
                        recall_flags.clear()
                        subprocess.run(cmd,cwd=location,env=patch,capture_output=True,check=True,timeout=80)
                        assert recall_flags and not any(recall_flags), (location, recall_flags)
                    print("PASS DSH automatic recall is project-scoped and opt-in.")
                if opts.bundle:
                    subprocess.run([args[0],"plugin",*args[1:],"remove","dsh-heterokb"],cwd=root,env=env,
                                   capture_output=True,check=True,timeout=35)
                    removed=subprocess.run([*args,"--dump-config"],cwd=root,env=env,capture_output=True,
                                           check=True,timeout=25)
                    assert b"heterokb-mcp" not in removed.stdout
                print("PASS", "Claude Code" if opts.claude else "DeepSeek Harness",
                      "used its sole configured model for retrieval and parameterized SQL.")
                return
            for ident, keys in {"check_0":["job_id","revision"],"check_1":["citations","record:linux-proof"],"check_2":["file_version","Synthetic Linux proof HKB-326."]}.items():
                assert all(key in results.get(ident,"") for key in keys), (ident,results)
            # Check persisted host tool execution independently of the mock's response text.
            import sqlite3
            with sqlite3.connect(db/"agent-records.sqlite3") as conn:
                assert conn.execute("SELECT body,revision FROM records").fetchall()==[("Synthetic Linux proof HKB-326.",1)]
            print("PASS", "Claude Code" if opts.claude else "DeepSeek Harness", "discovered tools and completed record save, search and versioned citation using the loopback model.")
        finally:
            backend.shutdown();backend.server_close()

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--bridge",type=Path,required=True)
    parser.add_argument("--kb",type=Path)
    parser.add_argument("--bundle",type=Path)
    parser.add_argument("--automatic", action="store_true")
    parser.add_argument("--capture", action="store_true")
    parser.add_argument("--capture-task", action="store_true")
    parser.add_argument("--windows-default", action="store_true")
    host=parser.add_mutually_exclusive_group(required=True)
    host.add_argument("--claude",type=Path)
    host.add_argument("--dsh",type=Path)
    options = parser.parse_args()
    if options.capture_task:
        if not options.dsh or not options.bundle or options.kb:
            parser.error("--capture-task requires --dsh and --bundle")
        options.capture = True
    verify(options)
