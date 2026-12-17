"""Synthetic automatic joining with isolated host and client folders."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
import time
import tempfile
import uuid

from hub import Hub, Problem, invoke
import network


def verify(tmp, runtime, client, gateway, linux=None):
    host=Hub(tmp/"server",runtime)
    spaces=[]
    for i in range(2):
        src=tmp/str(i)
        src.mkdir()
        (src/"example.md").write_text(f"NEBULA762 public library {i}.",encoding="utf8")
        path=tmp/f"db{i}"
        subprocess.run([runtime/("kb.exe" if sys.platform=="win32" else "kb"),"ingest","--root",src,
                        "--data-dir",path,"--embedding","test"],check=True,stdout=subprocess.DEVNULL)
        meta=host.register(dict(action="register",path=str(path),name=f"Demo{i}"))
        spaces.append(host.admin("share",dict(library=meta["id"],write=i==0))["workspace_id"])
    cmd=[client] if client else [sys.executable,"-B",Path(__file__).with_name("client.py")]
    proc=subprocess.Popen([*cmd,"serve","--managed","--runtime",runtime,"--home",host.root,
                           "--gateway",gateway],stdin=subprocess.PIPE,stdout=subprocess.DEVNULL)
    try:
        for _ in range(75):
            status=network.service_state(host.root)
            if status.get("online"):
                break
            assert proc.poll() is None,"service exited"
            time.sleep(.25)
        assert status.get("online"),"gateway offline"
        print("PASS server online",gateway,"LAN",bool(status.get("lan")),flush=True)
        invite=host.admin("join-code",{})
        assert len(invite["alias"])==12 and len(invite["join_code"])==16
        data=dict(server_id=invite["alias"],code=invite["join_code"],gateway=gateway)
        try:
            Hub(tmp/"negative",runtime).dispatch(dict(data,action="discover",code="Z"*16),True)
            raise AssertionError("wrong code was accepted")
        except Problem:
            pass
        users=[Hub(tmp/name,runtime) for name in ("alice","alice2","bob")]
        for index,user in enumerate(users):
            found=user.dispatch(dict(action="discover",**data),True)
            assert len(found["workspaces"])==2
            assert all("path" not in s for s in found["workspaces"])
            r=user.dispatch(dict(action="enroll",username="Alice" if index<2 else "Bob",
                              proof=key if index==1 else None,ids=spaces,**data),True)
            if not index:
                key=r["recovery_key"]
            assert r["count"]==3
            assert sum(s["personal"] for s in user.sources.values())==1
        alice,other,bob=users
        print("PASS 3 clients, two shared plus one personal each, no certificate files exchanged manually",flush=True)
        note=alice.dispatch(dict(action="private",title="Synthetic test",text="FROST455 private",
                                   request_id=str(uuid.uuid4())))
        def personal(hub):
            return next(k for k,v in hub.sources.items() if v["personal"])
        ev=dict(action="evidence",object_id=note["object_id"],file_version=1)
        assert "FROST455" in other.dispatch(dict(ev,library=personal(other)))["text"]
        try:
            bob.dispatch(dict(ev,library=personal(bob)))
            raise AssertionError("cross-user disclosure")
        except Problem:
            pass
        assert not bob.dispatch(dict(action="search",query="FROST455",scope="memory"))["citations"]
        result=other.dispatch(dict(action="search",query="NEBULA762",mode="lexical"))
        assert len({item["library"] for item in result["citations"]})==2, result
        print("PASS owner on second device, other user denied, multi-library read",flush=True)
        # Each process must establish its own session, even after a direct channel is active.
        def independently(user):
            rpc=dict(jsonrpc="2.0",id=1,method="tools/call",params=dict(name="search_knowledge",
                arguments=dict(query="NEBULA762",mode="lexical",scope="documents")))
            msg=subprocess.check_output([*cmd,"mcp","--home",user.root,"--runtime",runtime],
                input=json.dumps(rpc).encode()+b"\n",timeout=65)
            reply=json.loads(msg)["result"]["structuredContent"]
            return len(set(hit["library"] for hit in reply["citations"]))
        with ThreadPoolExecutor(max_workers=3) as pool:
            counts=list(pool.map(independently,users))
            assert counts==[2,2,2],counts
        print("PASS independent concurrent stdio clients",counts,flush=True)
        if linux:
            from verify_linux_client import check
            check(linux,data,spaces)
        if status["lan"]:
            assert len(alice.dispatch(dict(data,action="discover",gateway=status["lan"]),True)["workspaces"])==2
            print("PASS local gateway fallback",flush=True)
    finally:
        network.shutdown()
        proc.stdin.close()
        try:
            proc.wait(9)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--runtime",type=Path,default=Path("target/release"))
    p.add_argument("--linux")
    p.add_argument("--client",type=Path)
    p.add_argument("--gateway",required=True)
    args=p.parse_args()
    with tempfile.TemporaryDirectory() as scratch:
        verify(Path(scratch),args.runtime.resolve(),args.client,args.gateway,args.linux)
