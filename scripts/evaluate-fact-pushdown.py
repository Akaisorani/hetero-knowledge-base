"""Compare scoped fact scans with the real publisher and a loopback synthetic extractor."""
import argparse
import ctypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import statistics
import subprocess
import tempfile
import threading
import time

ROOT=Path(__file__).resolve().parents[1]
SUBJECT="Orchid Unit"
TARGET="Comet Lab"
PREDICATES=["reviews","tests","owns","supports","audits","deploys","documents","monitors"]

class Mock(BaseHTTPRequestHandler):
    def log_message(self,*_): pass
    def do_POST(self):
        payload=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        request=json.loads(payload["messages"][1]["content"])
        if "objects" in request:
            objects=[]
            for obj in request["objects"]:
                quotes=[f"{SUBJECT} {p} {TARGET}." for p in PREDICATES]
                assert all(quote in obj["text"] for quote in quotes)
                entities=[dict(name=name,kind="team",quote=quotes[0],confidence=1.0) for name in [SUBJECT,TARGET]]
                relations=[dict(subject=SUBJECT,object=TARGET,predicate=p,quote=q,confidence=1.0) for p,q in zip(PREDICATES,quotes)]
                objects.append(dict(object_id=obj["object_id"],entities=entities,relations=relations))
            draft={"objects":objects}
        else:
            assert "extract_facts" in request["allowed_actions"]
            draft={"action":"extract_facts","reason":"publish synthetic facts"}
        data=json.dumps({"choices":[{"finish_reason":"stop","message":{"content":json.dumps(draft)}}]}).encode()
        self.send_response(200); self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(data))); self.end_headers(); self.wfile.write(data)


def counters(p):
    if os.name!="nt": return {}
    class Memory(ctypes.Structure):
        _fields_=[("size",ctypes.c_uint32),("faults",ctypes.c_uint32)]+[(f"f{i}",ctypes.c_size_t) for i in range(8)]
    handle=ctypes.c_void_p(int(p._handle))
    m=Memory()
    m.size=ctypes.sizeof(m)
    reads=(ctypes.c_uint64*6)()
    assert ctypes.windll.psapi.GetProcessMemoryInfo(handle,ctypes.byref(m),m.size)
    assert ctypes.windll.kernel32.GetProcessIoCounters(handle,ctypes.byref(reads))
    return dict(peak_working_set_mib=m.f0/2**20,process_read_bytes=reads[3],process_read_ops=reads[0])


def invoke(exe, env, *args):
    t=time.perf_counter()
    with subprocess.Popen([str(exe),*map(str,args)],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as p:
        try:
            stdout,stderr=p.communicate(timeout=90)
        except subprocess.TimeoutExpired:
            p.kill(); p.wait(); raise
        if p.returncode:
            raise RuntimeError(stderr.decode("utf-8","replace"))
        return json.loads(stdout),{"cli_ms":(time.perf_counter()-t)*1000,**counters(p)}


def bench(exe,temp,port):
    ws=temp/"ws"
    key=temp/"synthetic.key"
    key.write_text("only-for-this-loopback-fixture",encoding="ascii")
    env=dict(os.environ,KB_LLM_PROFILE="fact-bank-offline-fixture",APPDATA=str(temp/"config"),LOCALAPPDATA=str(temp/"local"),
             XDG_CONFIG_HOME=str(temp/"xdg"))
    roots={}
    for name,count in [("selected",8),("distractor",80)]:
        folder=temp/name
        folder.mkdir()
        for i in range(count):
            contents="\n".join([f"Record {name} {i}.",*[f"{SUBJECT} {p} {TARGET}." for p in PREDICATES]])
            (folder/f"note-{i}.md").write_text(contents,encoding="utf-8")
        publication,_=invoke(exe,env,"ingest","--root",folder,"--embedding","test","--data-dir",ws)
        roots[name]=(folder,publication["source_id"],count)
    for folder,_,count in roots.values():
        published=0
        while published<count:
            r,_=invoke(exe,env,"index-agent","--role","build","--instruction","extract the synthetic facts",
                         "--root",folder,"--data-dir",ws,"--protocol","chat_completions",
                         "--api-url",f"http://127.0.0.1:{port}/v1","--model","fixture-model","--key-file",key,
                         "--mode","run","--expect-action","extract_facts","--share-excerpts","yes","--timeout-ms","30000")
            n=r["result"]["objects"]
            assert n>0
            assert r["result"]["entities"]==n*2 and r["result"]["relations"]==n*len(PREDICATES)
            published+=n
        assert published==count
    folder,source,_=roots["selected"]
    (folder/"note-0.md").write_text("Original changed after publication",encoding="utf-8")
    queries={"details":"SELECT evidence_id,predicate,quote,path,file_version FROM knowledge.relations WHERE source_id=$1 ORDER BY evidence_id,predicate",
             "count":"SELECT COUNT(*) AS current_quotes FROM knowledge.relations WHERE source_id=$1"}
    report={}
    for name,query in queries.items():
        by_mode={mode:[] for mode in ["off","on"]}
        plans={}
        baseline=None
        args=["sql","--query",query,"--params",json.dumps([source]),"--data-dir",ws]
        for iteration in range(5):
            for mode in (["off","on"] if iteration%2==0 else ["on","off"]):
                profile=dict(env,KB_SQL_PUSHDOWN=mode)
                if iteration==0:
                    plan,_=invoke(exe,profile,*args,"--mode","plan")
                    plans[mode]=plan["physical_text"].replace(source,"<selected-source>")
                r,metrics=invoke(exe,profile,*args)
                metrics["sql_ms"]=r["elapsed_ms"]
                rows=r["rows"]
                if baseline is None:baseline=rows
                assert rows==baseline
                if name=="count":
                    assert rows==[{"current_quotes":56}]
                else:
                    assert len(rows)==56 and len({row["evidence_id"] for row in rows})==7
                    for row in rows:
                        path=Path(row["path"])
                        assert path.parent==folder and row["file_version"]==1 and row["quote"] in path.read_text("utf-8")
                by_mode[mode].append(metrics)
        assert "source=<selected-source>" in plans["on"] and "source=<selected-source>" not in plans["off"]
        if name=="count": assert "per-file row counts" in plans["on"]
        report[name]={"rows":len(baseline),"verified_relation_quotes":56,"plans":plans,
                      "trials":by_mode,"median":{mode:{k:statistics.median(s[k] for s in samples) for k in samples[0]} for mode,samples in by_mode.items()}}
    return {"source_files":{"selected":8,"other":80},"published_entities":176,"published_relations":704,"stale_selected_files":1,
            "model":"synthetic-loopback","repetitions_per_mode":5,"results":report}

if __name__=="__main__":
    ap=argparse.ArgumentParser()
    ap.add_argument("--exe",type=Path,default=ROOT/"target/debug/kb.exe")
    ap.add_argument("--report",type=Path,required=True)
    opts=ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="kb-fact-pushdown-") as tmp, ThreadingHTTPServer(("127.0.0.1",0),Mock) as server:
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            result=bench(opts.exe.resolve(),Path(tmp).resolve(),server.server_port)
        finally:
            server.shutdown();thread.join()
    opts.report.parent.mkdir(parents=True,exist_ok=True)
    opts.report.write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
    print(json.dumps({name:v["median"] for name,v in result["results"].items()},indent=2))
