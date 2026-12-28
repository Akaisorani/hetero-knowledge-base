"""Synthetic browser enrollment, scope enforcement, stale shares and expiration."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import sqlite3
import subprocess
import sys
import time
from hub import Hub, Problem
from network import service_state, shutdown


def verify(tmp, exe, runtime):
    scripts=Path(__file__).parent
    host=Hub(tmp/"server",runtime)
    client=tmp/"profiles"
    local=Hub(client,runtime)
    source=local.dispatch(dict(action="new",parent=str(tmp/"chosen"),name="Local"),True)
    assert Path(source["path"])==tmp/"chosen"/"Local"
    for name in ("Local","../escape","hidden/dir","CON"):
        try:
            local.dispatch(dict(action="new",parent=str(tmp/"chosen"),name=name),True)
            raise AssertionError(name)
        except Problem:
            pass
    (client/"agent-connection.json").write_bytes(Path(local.local_list()[source["id"]]["profile"]).read_bytes())
    ids=[]
    for i in range(2):
        item=host.dispatch(dict(action="new",name=f"Shared {i}"),True)
        ids.append(item["id"])
        host.admin("share",dict(library=item["id"]))
    host.register(dict(action="register",path=item["path"],name="Renamed"))
    assert any(x["name"]=="Renamed" and x["library"]==ids[-1] for x in host.admin("devices",{})["workspaces"])
    gateway="127.0.0.1:38949"
    with subprocess.Popen([sys.executable,scripts/"gateway.py","--port","38949"],stdout=subprocess.PIPE) as gw:
        try:
            assert b"ready" in gw.stdout.readline()
            command=[exe,"serve","--managed","--runtime",runtime,"--home",host.root,"--gateway",gateway]
            with subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL) as server:
                try:
                    for _ in range(80):
                        if service_state(host.root).get("online"):
                            break
                        time.sleep(.25)
                    invite=host.admin("join-code",{})
                    assert invite["expires"]==-1
                    settings=dict(server_id=invite["alias"],code=invite["join_code"],gateway=gateway)
                    if os.getenv("KB_DSH_TEST_LOG"):
                        subprocess.run(["node",scripts/"verify_dsh.cjs"],input=json.dumps(settings).encode(),check=True,timeout=105)
                    path=Path(item["path"])
                    offline=path.with_name("unavailable")
                    path.rename(offline)
                    try:
                        assert len(local.dispatch(dict(action="discover",**settings),True)["workspaces"])==1
                        assert not all(x["available"] for x in host.admin("devices",{})["workspaces"])
                    finally:
                        offline.rename(path)
                    print("PASS custom path, invalid name, stale label and missing directory")
                    # Same server via two routes: local registration and a real loopback enrollment.
                    cac=Hub(host.root,runtime,"codeagent")
                    cac.dispatch(dict(action="enroll",username="Loopback",ids=[ids[0]],**settings),True)
                    shared=next(k for k,s in cac.sources.items() if not s.get("personal"))
                    cac.preferences([ids[0],shared],True,True,"hybrid")
                    def tool(name,**fields):
                        message=dict(jsonrpc="2.0",id=1,method="tools/call",params=dict(name=name,arguments=fields))
                        response=subprocess.check_output([exe,"mcp","--agent","codeagent","--home",host.root,
                            "--runtime",runtime],input=json.dumps(message).encode()+b"\n",timeout=45)
                        return json.loads(response)["result"]["structuredContent"]
                    result=tool("read_settings")
                    local_entry=next(row for row in result["libraries"] if row["id"]==ids[0])
                    assert local_entry["same_workspace_as"]==shared and "path" not in local_entry
                    tool("configure_retrieval",set={local_entry["setting"]:False})
                    selected=tool("list_libraries")["libraries"]
                    assert len(selected)==1 and selected[0]["id"]==shared and selected[0]["type"]=="shared"
                    print("PASS CAC same-workspace check and in-chat scope change")
                    subprocess.run(["node",scripts/"verify_settings.cjs",exe,client,runtime],
                                   input=json.dumps(settings).encode(),check=True,timeout=110)
                    a=Hub(client,runtime,"codex")
                    assert len(a.enabled())==1 and "local" not in a.enabled()
                    assert not a.allow_notes and not a.recall
                    for agent in ("claude","dsh","codeagent"):
                        assert set(Hub(client,runtime,agent).enabled())=={"local"}
                    assert not Hub(client,runtime,"codeagent").allow_notes
                    assert "capture" not in Hub(client,runtime,"codeagent").grants
                    assert Hub(client,runtime,"dsh").allow_notes
                    try:
                        a.dispatch(dict(action="search",library="local",query="hidden"))
                        raise AssertionError("unselected library exposed")
                    except Problem:
                        pass
                    with sqlite3.connect(host.root/"mcp-server/access/devices.sqlite3") as db:
                        db.execute("UPDATE join_expiry SET expires=0")
                    db.close()
                    try:
                        local.dispatch(dict(action="discover",**settings),True)
                        raise AssertionError("expired invite accepted")
                    except Problem:
                        print("PASS independent host filters, denied unselected library, expired code")
                finally:
                    shutdown()
                    server.stdin.close()
        finally:
            gw.terminate()


if __name__=="__main__":
    with TemporaryDirectory() as d:
        verify(Path(d),Path(sys.argv[1]).resolve(),Path("target/release").resolve())
