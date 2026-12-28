"""Verify a CAC package in an isolated home. Optionally launch an interactive test host."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import platform
import re
import shlex
import subprocess
import sys
import tempfile
import time
import uuid
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ROOT = "${CODEAGENT3_PLUGIN_ROOT}"


def unpack(package, dest):
    with ZipFile(package) as archive:
        names = archive.namelist()
        assert len(names) == len(set(names))
        assert all(re.fullmatch(r"[a-zA-Z0-9_./+-]+", n) and not n.startswith("/")
                   and ".." not in n.split("/") and not n.endswith(".tgz") for n in names)
        assert sum(entry.file_size for entry in archive.infolist()) <= 250_000_000
        archive.extractall(dest)

    def read(name):
        return json.loads((dest / name).read_text(encoding="utf8"))

    manifest = read("codeagent-extension.json")
    assert manifest == read(".cac-plugin/plugin.json")
    version = tuple(map(int, manifest["version"].split(".")))
    # A marketplace may rename the ZIP. Only the embedded ID determines commands.
    if version >= (1,3,2):
        assert manifest["name"] == "heterokb"
    else:
        assert manifest["name"] in ("heterokb", "codeagent-heterokb")
    if "agcpm.json" in names or version >= (1,3,1):
        metadata = read("agcpm.json")
        assert metadata["type"] == "extension" and not metadata.get("dependencies")
        assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", metadata["version"])
        assert all(metadata[key] == manifest[key] for key in ("name", "version", "description"))
        expected = {p.split("/", 1)[0] + "/" if "/" in p else p for p in names}
        assert sorted(metadata["files"]) == sorted(expected)
        assert {"windows/kb-link.exe", "windows/kb-transport.exe", "linux/kb-link", "server.cjs",
                ".mcp.json", ".cac-plugin/plugin.json", "hooks/hooks.json", "commands/hkb.md",
                "commands/hkb-settings.md", "skills/heterokb-query/SKILL.md"} <= set(names)
        for prefix in ("windows/_internal/", "windows/notices/"):
            assert any(name.startswith(prefix) for name in names)
        print("PASS AgentCenter extension descriptor and complete ZIP file list", flush=True)
    for path in [*dest.glob("commands/*.md"), *dest.glob("skills/*/SKILL.md")]:
        start, header, body = path.read_text(encoding="utf8").split("---", 2)
        assert not start and body.strip() and re.search(r"(?m)^description: \S", header)
        if path.name == "SKILL.md":
            assert f"name: {path.parent.name}" in header.splitlines()
    servers = read(".mcp.json")["mcpServers"]
    assert list(servers) == ["heterokb"]
    spec = servers["heterokb"]
    # CLI 1.2616.02 leaves unknown placeholders literal, relative to the project.
    assert spec["args"] == [PLUGIN_ROOT + "/server.cjs"], spec["args"]
    cmd = [spec["command"], *(a.replace(PLUGIN_ROOT, str(dest)) for a in spec["args"])]
    assert Path(cmd[1]).is_absolute() and Path(cmd[1]) == dest / "server.cjs"
    hooks = read("hooks/hooks.json")["hooks"]
    assert set(hooks) == {"UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure", "Stop"}
    for groups in hooks.values():
        assert len(groups) == len(groups[0]["hooks"]) == 1
        for group in groups:
            for handler in group["hooks"]:
                assert handler["type"] == "command" and PLUGIN_ROOT in handler["command"]
                assert "CAC_PLUGIN_ROOT" not in handler["command"]
    for platform, arch in [("win32","x64"), ("linux","x64"), ("linux","arm64")]:
        result = subprocess.check_output([cmd[0], "-e",
            "console.log(JSON.stringify(require(process.argv[1]).launcher(...process.argv.slice(2))))",
            cmd[1], platform, arch],env=dict(os.environ,HETEROKB_PYTHON=sys.executable))
        launch = json.loads(result)
        assert launch[-3:] == ["mcp","--agent","codeagent"]
        helper = dest / ("windows/kb-link.exe" if platform=="win32" else "linux/kb-link")
        assert Path(launch[-4]) == helper and helper.is_file()
    print("PASS CAC metadata and Windows x64 / Linux x64 / Linux arm64 command selection", flush=True)
    return cmd


def verify(package, kb, tmp, host=None):
    dest = tmp / "CAC plugin 知识库"
    cmd = unpack(package, dest)
    profile_dir = tmp / "user"
    env = dict(os.environ, HOME=str(profile_dir), USERPROFILE=str(profile_dir),
               APPDATA=str(profile_dir / "roaming"), XDG_CONFIG_HOME=str(profile_dir / ".config"),
               XDG_DATA_HOME=str(profile_dir / ".local/share"), XDG_CACHE_HOME=str(profile_dir / ".cache"))
    env.pop("CODEAGENT3_PLUGIN_ROOT", None)
    env.pop("LOCALAPPDATA", None)
    if os.name == "nt":
        env["LOCALAPPDATA"] = str(profile_dir / "local")
    home = Path(env.get("LOCALAPPDATA", env["XDG_DATA_HOME"])) / "com.heterokb.desktop"
    home.mkdir(parents=True)

    def request(command, method, **params):
        messages = [dict(jsonrpc="2.0",id=1,method="initialize",params=dict(protocolVersion="2025-03-26")),
                    dict(jsonrpc="2.0",method="notifications/initialized"),
                    dict(jsonrpc="2.0",id=2,method=method,params=params)]
        data = b"".join(json.dumps(msg).encode()+b"\n" for msg in messages)
        raw = subprocess.check_output(command, input=data, cwd=tmp, env=env, timeout=60)
        init, reply = map(json.loads,raw.splitlines())
        assert init["result"]["capabilities"] == {"tools":{}} and reply["id"]==2, reply
        assert "result" in reply, reply
        return reply["result"]

    def call(name, **arguments):
        return request(cmd,"tools/call",name=name,arguments=arguments)["structuredContent"]

    required = {"search_knowledge","get_evidence","list_libraries","open_settings",
                "read_settings","configure_retrieval"}
    version = json.loads((dest/"codeagent-extension.json").read_text(encoding="utf8"))["version"]
    if tuple(map(int, version.split("."))) >= (1,2,0):
        check = subprocess.check_output([*cmd,"--check"],cwd=tmp,env=env,timeout=45)
        assert b"MCP OK: open_settings, list_libraries" in check
        # Exercise Linux command selection and the shipped zipapp even on Windows.
        for arch in ("x64", "arm64"):
            raw = subprocess.check_output([cmd[0],"-e",
                "console.log(JSON.stringify(require(process.argv[1]).launcher('linux',process.argv[2])))",
                cmd[1],arch],cwd=tmp,env=dict(env,HETEROKB_PYTHON=sys.executable))
            linux = json.loads(raw)
            assert linux[:2] == [sys.executable,"-I"]
            assert required <= {t["name"] for t in request(linux,"tools/list")["tools"]}
        print("PASS launcher --check and Linux interpreter override",flush=True)
    for command in [cmd, [sys.executable,"-I",dest/"linux/kb-link","mcp","--agent","codeagent"]]:
        assert required <= {t["name"] for t in request(command,"tools/list")["tools"]}
    assert call("list_libraries")["libraries"] == []
    call("configure_retrieval",set={"mode":"lexical"})
    assert call("read_settings")["values"]["mode"] == "lexical"
    print("PASS native launcher", platform.system(), platform.machine(),
          "Python zipapp, empty home and persisted settings", flush=True)
    if not kb:
        return
    inputs = tmp / "inputs"
    inputs.mkdir()
    interval = str(uuid.uuid4().int % 900000 + 100000)
    (inputs / "timing.md").write_text(f"CACPROBE834 retry interval {interval} seconds", encoding="utf8")
    db = tmp / "db"
    subprocess.run([kb,"ingest","--root",inputs,"--data-dir",db,"--embedding","test"],
                   check=True,stdout=subprocess.DEVNULL,env=env,timeout=90)
    profile = dict(version=1,workspace_id="probe",scope_id="me",principal_id="me",
                   kb_path=str(kb.resolve()),data_dir=str(db),whole_workspace=True,
                   allow_excerpts=True,allow_write=True,allow_memory=True)
    (home/"agent-connection.json").write_text(json.dumps(profile),encoding="utf8")
    hit = call("search_knowledge",query="CACPROBE834",scope="documents")["citations"][0]
    ref = {k:hit[k] for k in ("library","object_id","file_version")}
    evidence = call("get_evidence", **ref)
    assert ref["library"]=="local" and f"{interval} seconds" in evidence["excerpt"]
    if tuple(map(int, version.split("."))) >= (1,3,1):
        assert all(evidence[k] == ref[k] for k in ("object_id","file_version"))
        for item in (hit,evidence):
            label = item["source_label"]
            assert "timing.md" in label and "chunk-" not in label and ref["object_id"] not in label
            assert "file_version" not in label and str(inputs) not in label
        print("PASS concise source labels and exact machine evidence", flush=True)
    if host:
        verify_host(host, dest, home, tmp, env, kb, call, interval)
        return
    note = call("save_private_memory",title="Example",text="CACNOTE225",request_id=str(uuid.uuid4()))
    assert note["revision"]==1
    assert call("search_knowledge",query="CACNOTE225",scope="memory")["citations"]
    verify_capture(dest,home,tmp,env,kb,call)
    call("configure_retrieval",set={"notes":False,"recall":False})
    assert "save_private_memory" not in {t["name"] for t in request(cmd,"tools/list")["tools"]}
    assert not call("search_knowledge",query="CACNOTE225")["citations"]
    print("PASS indexed search, versioned evidence, private memory and opt-out")


def project_grant(dest, home, project, kb):
    # Use the settings schema shipped in this exact CAC archive.
    sys.path.insert(0, str(dest / "linux/kb-link"))
    from hub import Hub
    hub = Hub(home, kb.resolve().parent, "codeagent")
    hub.preferences(["local"], True, True, "lexical", capture=dict(root=str(project), target="local"))
    return hub


def verify_host(host, dest, home, tmp, env, kb, call, interval):
    project = tmp / "demo project"
    project.mkdir()
    hub = project_grant(dest, home, project, kb)
    from codeagent_capture import database, digest, status
    marker = "CACSTYLE" + uuid.uuid4().hex[:10]
    prompt = f"我更喜欢 {marker}。"
    # Do not replay any events or supply the answer to the CLI.
    plugin = json.loads((dest / "codeagent-extension.json").read_text(encoding="utf8"))["name"]
    print(f"""Use the test account with {plugin} enabled in this disposable project.
Check /hooks for five {plugin} handlers. Send these as two separate prompts:
项目设计文档里 CACPROBE834 的 retry interval 为多少秒？请附原文出处。
{prompt}
Check the MCP call and citation, then exit the CLI.""", flush=True)
    subprocess.run([arg.replace("{plugin}", str(dest)) for arg in host],
                   cwd=project, env=env, check=True)
    if input("Enter only the six digits from the cited MCP result: ").strip() != interval:
        raise RuntimeError("Host lookup did not return the indexed value")
    grant = hub.grants["capture"]
    key = digest(grant["scope"], grant["root"], "preference", prompt)
    with closing(database(hub)) as db:
        for _ in range(40):
            if db.execute("SELECT 1 FROM saved WHERE id=?", (key,)).fetchone():
                break
            time.sleep(.25)
        else:
            raise RuntimeError("Missing automatic write from UserPromptSubmit: " + status(hub))
    verify_memory(call, marker)
    print("PASS operator-reported host lookup and automatic preference readback")


def verify_memory(call, query):
    hits=call("search_knowledge",query=query,scope="memory")["citations"]
    assert hits,query
    ref={k:hits[0][k] for k in ("library","object_id","file_version")}
    assert ref["library"] == "local" and query in call("get_evidence",**ref)["text"]


def verify_capture(dest,home,tmp,env,kb,call):
    project=tmp/"demo project"
    project.mkdir()
    hooks=json.loads((dest/"hooks/hooks.json").read_text(encoding="utf8"))["hooks"]

    def send(event, shell=False, **fields):
        group=hooks[event][0]
        if "tool_name" in fields:
            assert re.fullmatch(group["matcher"], fields["tool_name"])
        handler=group["hooks"][0]
        if shell:
            command=(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"]
                     if os.name=="nt" else ["/bin/sh", "-c"]) + [handler["command"]]
            child_env=dict(env, CODEAGENT3_PLUGIN_ROOT=str(dest))
        else:
            command=[arg.replace(PLUGIN_ROOT,str(dest)) for arg in shlex.split(handler["command"])]
            child_env=env
        data=dict(hook_event_name=event,session_id="session-1",cwd=str(project),**fields)
        proc=subprocess.run(command,input=json.dumps(data).encode(),
                            cwd=project,env=child_env,capture_output=True,check=True,timeout=handler["timeout"])
        assert not proc.stdout and not proc.stderr

    send("UserPromptSubmit",prompt="我喜欢 DISABLED927。")
    assert not (home/"codeagent-capture").exists()
    hub = project_grant(dest, home, project, kb)
    from codeagent_capture import database, status
    from hub import protect
    send("UserPromptSubmit",shell=True,prompt="我更喜欢 CACSTYLE827。")
    file=project/"probe.py"
    file.write_text("value = 1",encoding="utf8")
    send("PostToolUse",tool_name="Edit",tool_input={"file_path":str(file)},
         tool_use_id="edit1",tool_response={"filePath":str(file)})
    tool=dict(tool_name="Bash",tool_input={"command":"pytest -q"},tool_use_id="test1")
    send("PreToolUse",**tool)
    send("PostToolUse",**tool,tool_response={"stdout":"7 passed in 0.12s","interrupted":False})
    send("Stop")
    for _ in range(40):
        info=status(hub)
        if "已保存 3 条" in info:
            break
        time.sleep(.25)
    assert "已保存 3 条" in info,info
    for query in ("CACSTYLE827","probe.py"):
        verify_memory(call, query)
    assert not call("search_knowledge",query="DISABLED927",scope="memory")["citations"]
    send("UserPromptSubmit",prompt="run tests again")
    send("PostToolUseFailure",shell=True,**tool)
    with closing(database(hub)) as db:
        [(state,)] = db.execute("SELECT state FROM turns").fetchall()
        assert json.loads(protect(state,True))["invalid"] is True
        send("Stop")
        assert not db.execute("SELECT 1 FROM turns").fetchone()
    print("PASS five simulated CAC hooks, shell expansion, failure flag and memory evidence",flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package",type=Path,default=ROOT/"target/codeagent/codeagent-heterokb.zip")
    parser.add_argument("--kb",type=Path,help="Also test a real index with kb and kb-agent-bridge")
    parser.add_argument("--host",nargs=argparse.REMAINDER,
                        help="Interactive test CLI and arguments, last option. {plugin} is the unpacked root.")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Verification requires Python assertions")
    if args.host is not None and (not args.host or not args.kb):
        parser.error("--host requires --kb and an interactive CLI command")
    with tempfile.TemporaryDirectory() as tmp:
        verify(args.package,args.kb,Path(tmp).resolve(),args.host)
