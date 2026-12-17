"""Exercise an isolated copy of the Linux plugin over the deployed relay."""
import base64
import json
from pathlib import Path
import subprocess


def check(alias, params, spaces):
    archive=Path("target/link-linux/heterokb-agent-linux.tar.gz").read_bytes()
    payload=json.dumps(dict(package=base64.b64encode(archive).decode(),join=params,spaces=spaces))
    probe=r'''
import base64, io, json, os, subprocess, tempfile, tarfile
with tempfile.TemporaryDirectory(prefix="kb-agent-test-") as home:
    tarfile.open(fileobj=io.BytesIO(base64.b64decode(data["package"])),mode="r:gz").extract("kb-link",home)
    cmd=[home+"/kb-link"]
    import pty
    master,slave=pty.openpty()
    with subprocess.Popen(cmd+["configure","--agent","claude","--terminal","--home",home],stdin=slave,stdout=subprocess.PIPE) as interaction:
        os.write(master,b"n\n0\nn\nn\ny\n8\n")
        interaction.communicate(timeout=10)
        assert interaction.returncode==0
    os.close(master)
    os.close(slave)
    print("PASS Linux conversational setup",flush=True)
    def query(action, item):
        r=subprocess.run(cmd+[action,"--home",home],input=json.dumps(item).encode()+b"\n",stdout=subprocess.PIPE,timeout=60,check=True)
        return json.loads(r.stdout)
    def tool(name, **args):
        return query("mcp",dict(jsonrpc="2.0",id=1,method="tools/call",params=dict(name=name,arguments=args)))["result"]["structuredContent"]
    assert len(query("desktop",dict(data["join"],action="discover"))["workspaces"])==2
    receipt=query("desktop",dict(data["join"],action="enroll",ids=data["spaces"],username="LinuxTest"))
    assert receipt["count"]==3
    assert os.stat(home+"/knowledge-links.bin").st_mode & 0o077==0
    assert tool("read_settings")["values"]["notes"]
    assert tool("configure_retrieval",set={"mode":"lexical","limit":8})["values"]["limit"]==8
    assert tool("read_settings")["values"]["mode"]=="lexical"
    print("PASS Linux agent settings through MCP",flush=True)
    answer=tool("search_knowledge",query="NEBULA762",scope="documents")
    print("Linux result sizes",len(answer["searched"]),len(answer["unavailable"]),flush=True)
    for _ in range(9):
        result=tool("search_knowledge",query="NEBULA762",mode="lexical",scope="documents")
        assert not result["unavailable"] and len(set(h["library"] for h in result["citations"]))==2
    print("PASS 10 Linux cold starts",flush=True)
    hits=answer["citations"]
    assert len({h["library"] for h in hits})==2
    assert "NEBULA762" in tool("get_evidence",**{k:hits[0][k] for k in ("library","object_id","file_version")})["excerpt"]
    print("PASS Linux standalone agent, no desktop, relay enrollment, file mode, stdio search + evidence")
'''
    subprocess.run(["ssh","-o","BatchMode=yes",alias,"/usr/bin/python3","-I","-B","-"],
            input=("data="+repr(json.loads(payload))+"\n"+probe).encode(),timeout=160,check=True)
