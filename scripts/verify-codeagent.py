"""Exercise the shipped CAC stdio service in an isolated home, without CodeAgent."""
import argparse
import json
import os
from pathlib import Path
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
    assert manifest["name"] == package.stem == "heterokb"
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
    for groups in read("hooks/hooks.json")["hooks"].values():
        for group in groups:
            for handler in group["hooks"]:
                assert handler["type"] == "command" and PLUGIN_ROOT in handler["command"]
                assert "CAC_PLUGIN_ROOT" not in handler["command"]
    for platform, arch in [("win32","x64"), ("linux","x64"), ("linux","arm64")]:
        result = subprocess.check_output([cmd[0], "-e",
            "console.log(JSON.stringify(require(process.argv[1]).launcher(...process.argv.slice(2))))",
            cmd[1], platform, arch])
        launch = json.loads(result)
        assert launch[-3:] == ["mcp","--agent","codeagent"]
        helper = dest / ("windows/kb-link.exe" if platform=="win32" else "linux/kb-link")
        assert Path(launch[-4]) == helper and helper.is_file()
    print("PASS CAC metadata and Windows x64 / Linux x64 / Linux arm64 command selection", flush=True)
    return cmd


def verify(package, kb, tmp):
    dest = tmp / "CAC plugin 知识库"
    cmd = unpack(package, dest)
    env = dict(os.environ, LOCALAPPDATA=str(tmp), HOME=str(tmp), USERPROFILE=str(tmp))
    home = tmp / "com.heterokb.desktop"
    home.mkdir()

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
    for command in [cmd, [sys.executable,"-I",dest/"linux/kb-link","mcp","--agent","codeagent"]]:
        assert required <= {t["name"] for t in request(command,"tools/list")["tools"]}
    assert call("list_libraries")["libraries"] == []
    call("configure_retrieval",set={"mode":"lexical"})
    assert call("read_settings")["values"]["mode"] == "lexical"
    print("PASS native launcher, Python zipapp, empty home and persisted settings", flush=True)
    if not kb:
        return
    inputs = tmp / "inputs"
    inputs.mkdir()
    (inputs / "timing.md").write_text("CACPROBE834 retry interval 37 seconds", encoding="utf8")
    db = tmp / "db"
    subprocess.run([kb,"ingest","--root",inputs,"--data-dir",db,"--embedding","test"],
                   check=True,stdout=subprocess.DEVNULL,env=env,timeout=90)
    profile = dict(version=1,workspace_id="probe",scope_id="me",principal_id="me",
                   kb_path=str(kb.resolve()),data_dir=str(db),whole_workspace=True,
                   allow_excerpts=True,allow_write=True,allow_memory=True)
    (home/"agent-connection.json").write_text(json.dumps(profile),encoding="utf8")
    hit = call("search_knowledge",query="CACPROBE834",scope="documents")["citations"][0]
    ref = {k:hit[k] for k in ("library","object_id","file_version")}
    assert ref["library"]=="local" and "37 seconds" in call("get_evidence",**ref)["excerpt"]
    note = call("save_private_memory",title="Example",text="CACNOTE225",request_id=str(uuid.uuid4()))
    assert note["revision"]==1
    assert call("search_knowledge",query="CACNOTE225",scope="memory")["citations"]
    verify_capture(dest,home,tmp,env,kb,call)
    call("configure_retrieval",set={"notes":False,"recall":False})
    assert "save_private_memory" not in {t["name"] for t in request(cmd,"tools/list")["tools"]}
    assert not call("search_knowledge",query="CACNOTE225")["citations"]
    print("PASS indexed search, versioned evidence, private memory and opt-out")


def verify_capture(dest,home,tmp,env,kb,call):
    sys.path.insert(0, str(ROOT/"integrations/link"))
    from hub import Hub
    from codeagent_capture import status
    project=tmp/"demo project"
    project.mkdir()
    hooks=json.loads((dest/"hooks/hooks.json").read_text(encoding="utf8"))["hooks"]
    assert set(hooks)=={"UserPromptSubmit","PreToolUse","PostToolUse","PostToolUseFailure","Stop"}

    def send(event, **fields):
        handler=hooks[event][0]["hooks"][0]
        command=[arg.replace(PLUGIN_ROOT,str(dest)) for arg in shlex.split(handler["command"])]
        data=dict(hook_event_name=event,session_id="session-1",cwd=str(project),**fields)
        proc=subprocess.run(command,input=json.dumps(data).encode(),
                            cwd=project,env=env,capture_output=True,check=True,timeout=handler["timeout"])
        assert not proc.stdout and not proc.stderr

    def hub():
        return Hub(home,kb.resolve().parent,"codeagent")

    send("UserPromptSubmit",prompt="我喜欢 DISABLED927。")
    assert not (home/"codeagent-capture").exists()
    hub().preferences(["local"],True,True,"lexical",capture=dict(root=str(project),target="local"))
    send("UserPromptSubmit",prompt="我更喜欢 CACSTYLE827。")
    file=project/"probe.py"
    file.write_text("value = 1",encoding="utf8")
    send("PostToolUse",tool_name="Edit",tool_input={"file_path":str(file)},
         tool_use_id="edit1",tool_response={"filePath":str(file)})
    tool=dict(tool_name="Bash",tool_input={"command":"pytest -q"},tool_use_id="test1")
    send("PreToolUse",**tool)
    send("PostToolUse",**tool,tool_response={"stdout":"7 passed in 0.12s","interrupted":False})
    send("Stop")
    for _ in range(40):
        info=status(hub())
        if "已保存 3 条" in info:
            break
        time.sleep(.25)
    assert "已保存 3 条" in info,info
    for query in ("CACSTYLE827","probe.py"):
        hits=call("search_knowledge",query=query,scope="memory")["citations"]
        assert hits,query
        ref={k:hits[0][k] for k in ("library","object_id","file_version")}
        assert query in call("get_evidence",**ref)["text"]
    assert not call("search_knowledge",query="DISABLED927",scope="memory")["citations"]
    print("PASS packaged CAC hooks, background writes and MCP memory evidence",flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package",type=Path,default=ROOT/"target/codeagent/heterokb.zip")
    parser.add_argument("--kb",type=Path,help="Also test a real index with kb and kb-agent-bridge")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        verify(args.package,args.kb,Path(tmp))
