"""Exercise both SSH tunnel directions, optionally invoking the Windows WebView GUI."""
import argparse
import contextlib
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import platform
import runpy
import shlex
import socket
import subprocess
import tempfile
import threading
import time
import memory_scenario


def run(argv, data=None, check=True, timeout=50, env=None):
    raw = subprocess.run([str(a) for a in argv], input=data.encode("utf-8") if isinstance(data,str) else data, capture_output=True,
                         timeout=timeout, env=env)
    if check:
        if raw.returncode:
            raise RuntimeError(f"Test operation failed ({raw.returncode}): {raw.stderr[-350:]}")
        return json.loads(raw.stdout) if raw.stdout.strip() else None
    assert raw.returncode, "expected denial"


PAGE_QUOTE = "The cobalt kiln cooled for seventeen minutes before weighing."
CHAT_QUOTE = "这次合成演练使用的检查代号是青桐。"
MESSAGE_ID = "synthetic-msg-208"


def citation_files(source):
    source.mkdir()
    pdf = source / "窑炉试验.pdf"
    make_pdf = runpy.run_path(str(Path(__file__).resolve().parents[3]/"scripts/evaluate-professional.py"))["pdf"]
    make_pdf(pdf,[("Equipment list", "The inventory includes a scale and an empty tray."),
                  ("Cooling interval", PAGE_QUOTE)])
    chat = {"provider":"fixture-im","tenant_id":"synth-team","account_id":"synth-reader",
            "conversations":[{"conv_id":"synth-group","title":"值班群","kind":"group",
                              "messages":[{"message_id":MESSAGE_ID,"author_id":"synth-engineer","display_name":"验证员","role":"member",
                                           "created_at":"2026-12-01T00:00:00Z","content":CHAT_QUOTE}]}]}
    (source/"值班群.json").write_text(json.dumps(chat,ensure_ascii=False),encoding="utf-8")


def check_citations(call, status):
    assert status["dimensions"]==384 and status["model"].startswith("multilingual-e5-small@"),status
    proof = {"embedding":status["model"],"dimensions":status["dimensions"],"generation":status["active_generation"]}
    pages=call("query_sql",{"sql":"SELECT DISTINCT page FROM knowledge.current_objects WHERE kind='chunk' AND page IS NOT NULL ORDER BY page LIMIT 3"})["rows"]
    assert pages==[{"page":1},{"page":2}],pages
    proof["physical_pages"]=[p["page"] for p in pages]
    for name, field, locator, quote, filename in [
        ("pdf","page",2,PAGE_QUOTE,"窑炉试验.pdf"),
        ("group_message","message_id",MESSAGE_ID,CHAT_QUOTE,"值班群.json"),
    ]:
        hits = call("search_knowledge",{"query":quote,"limit":5})["citations"]
        matched=[(i,h) for i,h in enumerate(hits,1) if h.get(field)==locator and quote in h.get("excerpt","")]
        assert matched, (name, hits)
        index, hit = matched[0]
        cited = call("get_evidence",{"object_id":hit["object_id"],"file_version":hit["file_version"]})
        assert cited[field]==locator and cited["file_name"]==filename and quote in cited["excerpt"],cited
        assert cited["object_id"]==hit["object_id"] and cited["file_version"]==hit["file_version"]
        proof[name]={field:locator,"quote":quote,"file_name":filename,"rank":index,
                     "object_id":cited["object_id"],"file_version":cited["file_version"]}
    return proof


def verify(opts):
    if bool(opts.windows_model)!=bool(opts.linux_model) or (opts.windows_model and not (opts.kb and opts.linux_kb)):
        raise ValueError("Cross-system citation verification requires both models and both native engines")
    ssh = ["ssh", "-p", str(opts.port), "-i", str(opts.identity.resolve()), "-o", "BatchMode=yes",
           "-o", "StrictHostKeyChecking=yes", "-o", "UserKnownHostsFile=" + str(opts.known_hosts.resolve())]
    target = opts.ssh
    bridge = str(opts.bridge.resolve(strict=True))
    remote = lambda argv: [*ssh, target, shlex.join([str(a) for a in argv])]
    linux = lambda *args: remote([opts.linux_bridge, *args])
    with tempfile.TemporaryDirectory(prefix="kb-cross-") as temp, contextlib.ExitStack() as cleanup:
        root = Path(temp)
        count_sql = "SELECT COUNT(*) AS total FROM knowledge.current_objects LIMIT 1"
        model_calls = []
        class Model(BaseHTTPRequestHandler):
            def do_POST(self):
                model_calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                answer = json.dumps({"sql":count_sql,"params":[],"reason":None})
                data = json.dumps({"choices":[{"finish_reason":"stop","message":{"content":answer}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            def log_message(self, *_): pass
        model = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        threading.Thread(target=model.serve_forever,daemon=True).start()
        cleanup.callback(model.server_close)
        cleanup.callback(model.shutdown)
        model_env = dict(KB_LLM_MODEL="fixture",KB_LLM_API_KEY="synthetic-test-key",
                         KB_LLM_PROTOCOL="chat_completions",KB_LLM_PROFILE=root.name)
        env = {k:v for k,v in os.environ.items() if not k.startswith(("KB_LLM_", "DEEPSEEK_"))}
        env.update(model_env,KB_LLM_API_URL=f"http://127.0.0.1:{model.server_port}/v1")
        guest = run(remote(["python3", "-c", "import json,tempfile;print(json.dumps(tempfile.mkdtemp(prefix='kb-cross-')))"]))
        def remove_guest_fixture():
            cleanup_code=("import pathlib,tempfile,sys,shutil;"
                          "p=pathlib.Path(sys.argv[1]).resolve();"
                          "assert p.parent==pathlib.Path(tempfile.gettempdir()).resolve() and p.name.startswith('kb-cross-');"
                          "shutil.rmtree(p)")
            run(remote(["python3","-c",cleanup_code,guest]))
        cleanup.callback(remove_guest_fixture)
        def guest_data(rel, data):
            run(remote(["python3", "-c", "import sys,pathlib;p=pathlib.Path(sys.argv[1]);p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(sys.stdin.buffer.read())",
                        guest + "/" + rel]), data=data)
        def child(argv, banner=False, environment=None):
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE if banner else subprocess.DEVNULL,
                                    stderr=subprocess.PIPE, encoding="utf-8", env=environment)
            def stop():
                if proc.stdin and not proc.stdin.closed:
                    proc.stdin.close()
                try:
                    proc.wait(2)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    proc.wait(5)
            cleanup.callback(stop)
            return proc

        config = dict(version=1, workspace_id="interop", scope_id="team", principal_id="reviewer",
                      allow_write=True, allow_excerpts=True, allow_memory=opts.memory, snapshot_sources=["logs","gui-proof"])
        sources=root/"联合核验资料"
        if opts.windows_model:
            citation_files(sources)
        citation_report={}
        memory_report={}
        linux_profile=dict(config,data_dir=guest+"/db")
        if opts.linux_kb:
            if opts.linux_model:
                linux_sources=guest+"/联合核验资料"
                for item in sources.iterdir():
                    guest_data("联合核验资料/"+item.name,item.read_bytes())
                model_args=["--model-dir",opts.linux_model]
            else:
                linux_sources=guest+"/initial"
                guest_data("initial/seed.md","Test Ubuntu native workspace.")
                model_args=["--embedding","test"]
            run(remote([opts.linux_kb,"ingest",*model_args,"--root",linux_sources,"--data-dir",guest+"/db"]),timeout=180)
            linux_profile.update(kb_path=opts.linux_kb,snapshot_index_root=guest+"/managed",whole_workspace=True,allow_sql=True,allow_model=True)
        else:
            guest_data("db/.knowledge-workspace", "hetero-knowledge-base/workspace-v1\n")
        guest_data("profile.json",json.dumps(linux_profile))
        if opts.memory:
            guest_data("other-profile.json",json.dumps(dict(linux_profile, scope_id="other-team")))
            guest_data("reader-profile.json",json.dumps(dict(linux_profile, principal_id="independent-reader", allow_write=False)))
            guest_data("no-source-profile.json",json.dumps(dict(linux_profile, principal_id="restricted-reader",
                       allow_write=False, whole_workspace=False, allow_sql=False, allow_model=False)))
        guest_data("source/result.log", "Linux fixture: commit abc passed.\n")
        guest_data("manifest.json",'[{"op":"put","path":"result.log"}]')
        win_dir = root / "db"
        win_dir.mkdir()
        win_values=dict(config,data_dir=str(win_dir))
        if opts.kb:
            if opts.windows_model:
                src=sources
                model_args=["--model-dir",opts.windows_model.resolve(strict=True)]
            else:
                src=root/"seed";src.mkdir();(src/"seed.md").write_text("Windows native workspace seed.",encoding="utf-8")
                model_args=["--embedding","test"]
            run([opts.kb.resolve(),"ingest","--data-dir",win_dir,"--root",src,*model_args],timeout=180)
            win_values.update(kb_path=str(opts.kb.resolve()),snapshot_index_root=str(root/"managed"),whole_workspace=True,allow_sql=True,allow_model=True)
        else:
            (win_dir/".knowledge-workspace").write_bytes(b"hetero-knowledge-base/workspace-v1\n")
        win_profile = root / "local.json"
        win_profile.write_text(json.dumps(win_values),encoding="utf-8")
        if opts.memory:
            win_other = root / "other.json"
            win_other.write_text(json.dumps(dict(win_values, scope_id="other-team")),encoding="utf-8")
            win_reader = root / "reader.json"
            win_reader.write_text(json.dumps(dict(win_values, principal_id="independent-reader", allow_write=False)),encoding="utf-8")
            win_no_source=root/"no-source.json"
            win_no_source.write_text(json.dumps(dict(win_values, principal_id="restricted-reader",
                      allow_write=False, whole_workspace=False, allow_sql=False, allow_model=False)),encoding="utf-8")
        # Reserve free ports on each host after connecting with a pinned host key.
        gport = run(remote(["python3","-c","import socket,json;s=socket.socket();s.bind(('127.0.0.1',0));print(json.dumps(s.getsockname()[1]))"]))
        win_state = root/"registry"
        win_invite = run([bridge,"invite","--state",win_state,"--profile",win_profile])
        def start_windows(port):
            return child([bridge,"serve","--state",str(win_state),"--listen",f"127.0.0.1:{port}"],environment=env)
        win_service = start_windows(0)
        port = int(win_service.stderr.readline().rsplit(":",1)[1])
        tunnel = child([*ssh,"-o","ExitOnForwardFailure=yes","-N","-R",f"127.0.0.1:{gport}:127.0.0.1:{port}",target])
        def wait_ready(argv):
            for _ in range(30):
                try:
                    if run(argv,timeout=4).get("api_version")==1: return
                except (RuntimeError,ValueError): pass
                time.sleep(0.15)
            raise RuntimeError("SSH forwarded listener unavailable")
        wait_ready(remote(["python3","-c",f"import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:{gport}/v1/info',timeout=2).read().decode())"]))
        cred = guest + "/client.credential"
        d = run(linux("pair","--url",f"http://127.0.0.1:{gport}","--host-id",win_invite["host_id"],"--credential",cred),win_invite["code"]+"\n")
        args = dict(kind="record.put",record_id="linux-report",expected_revision=0,idempotency_key="test-linux",text="Synthetic Linux test from the Ubuntu device.")
        request = lambda name,args,check=True:run(linux("call","--credential",cred,"--tool",name),json.dumps(args),check)
        if opts.windows_model:
            citation_report["ubuntu_client_windows_host"]=check_citations(request,run([opts.kb,"status","--data-dir",win_dir]))
        request("apply_knowledge_change",args,False)
        run([bridge,"grant-write","--state",win_state,"--device",d["device_id"]])
        if opts.memory:
            def guest_connect(file, name):
                invitation=run([bridge,"invite","--state",win_state,"--profile",file])
                path=guest+"/"+name
                run(linux("pair","--url",f"http://127.0.0.1:{gport}","--host-id",invitation["host_id"],
                          "--credential",path),invitation["code"]+"\n")
                return lambda tool,args,check=True:run(linux("call","--credential",path,"--tool",tool),json.dumps(args),check)
            refer=citation_report["ubuntu_client_windows_host"]["pdf"]
            ref={k:refer[k] for k in ("object_id","file_version")}
            memory_report["ubuntu_client_windows_host"]=memory_scenario.exercise(
                request, guest_connect(win_reader,"memory-reader"), guest_connect(win_other,"memory-other"),
                guest_connect(win_no_source,"memory-no-source"), ref, "windows")
        run([bridge,"grant-source","--state",win_state,"--device",d["device_id"],"--source-id","logs"])
        first = request("apply_knowledge_change",args)
        assert request("apply_knowledge_change",args)["job_id"] == first["job_id"]
        push = linux("push","--credential",cred,"--source-id","logs","--root",guest+"/source","--manifest",guest+"/manifest.json",
                     "--expected-revision","0","--key","log-batch")
        remote_file = run(push)
        assert run(push)["job_id"] == remote_file["job_id"]
        if opts.kb:
            assert remote_file["generation"]>=2 and remote_file["index_status"]=="indexed",remote_file
            rows=request("query_sql",{"sql":"SELECT object_id, path FROM knowledge.current_objects WHERE excerpt LIKE $1 LIMIT 5","params":["%commit abc%"]})["rows"]
            assert rows and str(root) not in str(rows),rows
            assert request("query_knowledge",{"question":"Count the indexed objects."})["rows"] == request("query_sql",{"sql":count_sql})["rows"]
            request("query_sql",{"sql":"SELECT COUNT(*) FROM fraud.user_behavior LIMIT 1"},False)
        evidence=request("get_evidence",{"object_id":remote_file["objects"][0]["object_id"],"file_version":1})
        assert evidence["sha256"] == hashlib.sha256(b"Linux fixture: commit abc passed.\n").hexdigest()
        win_service.terminate()
        win_service.wait(5)
        restarted = start_windows(port)
        assert int(restarted.stderr.readline().rsplit(":",1)[1]) == port
        assert request("get_job",{"job_id":remote_file["job_id"]})["revision"] == 1
        run([bridge,"revoke","--state",win_state,"--device",d["device_id"]])
        request("get_catalog",{},False)
        windows_receipt = {key:remote_file[key] for key in ("job_id","revision","index_status","generation") if key in remote_file}
        windows_receipt.update(source_sha256=evidence["sha256"],host_restarted=True,device_revoked=True)
        print("PASS Ubuntu client -> Windows host: paired read, gated write, retried record and source batch, current snapshot, revoked device.",flush=True)
        # End both the Linux host and forwarder deterministically when this process exits.
        state=guest+"/registry"
        invite=run(linux("invite","--state",state,"--profile",guest+"/profile.json"))
        supervisor = ("import subprocess,sys,select;"
                      "p=subprocess.Popen(sys.argv[1:],stderr=subprocess.PIPE,text=True);"
                      "print(p.stderr.readline().strip(),flush=True);"
                      "select.select([sys.stdin],[],[],240);p.terminate();p.wait()")
        test_port = run(remote(["python3","-c","import socket,json;s=socket.socket();s.bind(('127.0.0.1',0));print(json.dumps(s.getsockname()[1]))"]))
        child([*ssh,"-o","ExitOnForwardFailure=yes","-N","-R",f"127.0.0.1:{test_port}:127.0.0.1:{model.server_port}",target])
        guest_env = dict(model_env,KB_LLM_API_URL=f"http://127.0.0.1:{test_port}/v1")
        def start_linux(port):
            return child(remote(["python3","-c",supervisor,"env",*[f"{k}={v}" for k,v in guest_env.items()],
                                 opts.linux_bridge,"serve","--state",state,"--listen",f"127.0.0.1:{port}"]),True)
        host = start_linux(0)
        linux_port=int(host.stdout.readline().rsplit(":",1)[1])
        with socket.socket() as test:
            test.bind(("127.0.0.1",0))
            win_port=test.getsockname()[1]
        child([*ssh,"-o","ExitOnForwardFailure=yes","-N","-L",f"127.0.0.1:{win_port}:127.0.0.1:{linux_port}",target])
        import sys
        wait_ready([sys.executable,"-c",f"import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:{win_port}/v1/info',timeout=2).read().decode())"])
        win_credential=root/"device.credential"
        device=run([bridge,"pair","--url",f"http://127.0.0.1:{win_port}","--host-id",invite["host_id"],"--credential",win_credential],invite["code"]+"\n")
        call=lambda name,args:run([bridge,"call","--credential",win_credential,"--tool",name],json.dumps(args))
        if opts.linux_model:
            status=run(remote([opts.linux_kb,"status","--data-dir",guest+"/db"]))
            citation_report["windows_client_ubuntu_host"]=check_citations(call,status)
        run(linux("grant-write","--state",state,"--device",device["device_id"]))
        if opts.memory:
            def win_connect(file, name):
                invitation=run(linux("invite","--state",state,"--profile",guest+"/"+file))
                path=root/name
                run([bridge,"pair","--url",f"http://127.0.0.1:{win_port}","--host-id",invitation["host_id"],
                     "--credential",path],invitation["code"]+"\n")
                return lambda tool,args,check=True:run([bridge,"call","--credential",path,"--tool",tool],json.dumps(args),check)
            refer=citation_report["windows_client_ubuntu_host"]["group_message"]
            ref={k:refer[k] for k in ("object_id","file_version")}
            memory_report["windows_client_ubuntu_host"]=memory_scenario.exercise(
                lambda tool, args, check=True:run([bridge,"call","--credential",win_credential,"--tool",tool],json.dumps(args),check),
                win_connect("reader-profile.json","memory-reader"), win_connect("other-profile.json","memory-other"),
                win_connect("no-source-profile.json","memory-no-source"), ref, "ubuntu")
        run(linux("grant-source","--state",state,"--device",device["device_id"],"--source-id","gui-proof"))
        item=call("apply_knowledge_change",dict(args,record_id="windows-note",text="Windows verified this run.",idempotency_key="test-win"))
        assert call("get_evidence",dict(object_id=item["object_id"],file_version=1))["text"] == "Windows verified this run."
        if opts.gui:
            env=dict(os.environ,KB_GUI_TEST_CREDENTIAL=str(win_credential),KB_GUI_TEST_WORKSPACE="interop",
                     KB_GUI_TEST_SOURCE="gui-proof",KB_GUI_TEST_SOURCE_REVISION="0")
            subprocess.run(["node","apps/desktop/tests/first-library.cjs","--remote-only"],env=env,check=True,timeout=155)
        if opts.linux_kb:
            source = root / "windows-source"
            source.mkdir()
            payload = b"def interop_symbol():\n    return 'Windows to Ubuntu proof'\n"
            (source / "algorithm.py").write_bytes(payload)
            manifest = root / "windows-changes.json"
            manifest.write_text('[{"op":"put","path":"algorithm.py"}]', encoding="utf-8")
            push = [bridge, "push", "--credential", win_credential, "--source-id", "gui-proof",
                    "--root", source, "--manifest", manifest, "--expected-revision", str(int(opts.gui)),
                    "--key", "windows-code"]
            result = run(push)
            assert result["index_status"] == "indexed" and result["generation"] >= 2, result
            assert run(push)["job_id"] == result["job_id"]
            rows = call("query_sql", {"sql":"SELECT object_id, path FROM knowledge.current_objects WHERE excerpt LIKE $1 LIMIT 5",
                                      "params":["%interop_symbol%"]})["rows"]
            assert rows and guest not in str(rows), rows
            assert call("query_knowledge",{"question":"How many published objects are in this workspace?"})["rows"] == call("query_sql",{"sql":count_sql})["rows"]
            run([bridge,"call","--credential",win_credential,"--tool","query_sql"],
                json.dumps({"sql":"SELECT COUNT(*) FROM fraud.user_behavior LIMIT 1"}),check=False)
            citation = result["objects"][0]
            verified = call("get_evidence", {"object_id":citation["object_id"],"file_version":citation["file_version"]})
            assert verified["sha256"] == hashlib.sha256(payload).hexdigest()
            assert (source / "algorithm.py").read_bytes() == payload
        host.stdin.close()
        host.wait(10)
        restarted = start_linux(linux_port)
        assert int(restarted.stdout.readline().rsplit(":",1)[1]) == linux_port
        assert call("get_job",{"job_id":item["job_id"]})["revision"] == 1
        run(linux("revoke","--state",state,"--device",device["device_id"]))
        run([bridge,"info","--credential",win_credential],check=False)
        if opts.kb and opts.linux_kb:
            assert len(model_calls) == 2 and "interop_symbol" not in json.dumps(model_calls)
        if opts.report:
            def artifact(path):
                with open(path,"rb") as stream:
                    return hashlib.file_digest(stream, "sha256").hexdigest()
            fingerprint = "import hashlib,json,sys;print(json.dumps(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest()))"
            linux_receipt = {"host_restarted":True,"device_revoked":True,"record_job_id":item["job_id"]}
            if opts.linux_kb:
                linux_receipt.update({key:result[key] for key in ("job_id","revision","index_status","generation")})
                linux_receipt["source_sha256"] = verified["sha256"]
            summary = {
                "status":"PASS","windows":platform.platform(),
                "linux":run(remote(["python3","-c","import json,platform;print(json.dumps(platform.freedesktop_os_release()['PRETTY_NAME']))"])),
                "windows_bridge_sha256":artifact(bridge),
                "linux_bridge_sha256":run(remote(["python3","-c",fingerprint,opts.linux_bridge])),
                "windows_kb_sha256":artifact(opts.kb) if opts.kb else None,
                "linux_kb_entry_sha256":run(remote(["python3","-c",fingerprint,opts.linux_kb])) if opts.linux_kb else None,
                "transport":"loopback HTTP over SSH, pinned host key",
                "embedding":"multilingual-e5-small" if opts.windows_model else "test",
                "loopback_model_requests":len(model_calls),"windows_gui":opts.gui,
                "ubuntu_to_windows":windows_receipt,"windows_to_ubuntu":linux_receipt,
            }
            if citation_report:
                summary["remote_citations"]=citation_report
            if memory_report:
                summary["memory"]=memory_report
            opts.report.parent.mkdir(parents=True,exist_ok=True)
            opts.report.write_text(json.dumps(summary,indent=2)+"\n",encoding="utf-8")
        print("PASS Windows client -> Ubuntu host: pair, publish, read, restart, revoke." + (" Windows WebView verified." if opts.gui else ""))

if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--bridge",type=Path,required=True)
    parser.add_argument("--ssh",required=True)
    parser.add_argument("--port",type=int,required=True)
    parser.add_argument("--identity",type=Path,required=True)
    parser.add_argument("--known-hosts",type=Path,required=True)
    parser.add_argument("--linux-bridge",required=True)
    parser.add_argument("--kb",type=Path)
    parser.add_argument("--linux-kb")
    parser.add_argument("--windows-model",type=Path)
    parser.add_argument("--linux-model")
    parser.add_argument("--gui",action="store_true")
    parser.add_argument("--memory",action="store_true")
    parser.add_argument("--report",type=Path)
    options=parser.parse_args()
    if options.memory and not (options.windows_model and options.linux_model):
        parser.error("memory smoke requires both real embedding workspaces")
    verify(options)
