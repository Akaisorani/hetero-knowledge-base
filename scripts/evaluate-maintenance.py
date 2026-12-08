"""Measure complete index operations against a new synthetic E5 workspace."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
POLL = .025


def command(exe,*args):
    completed=subprocess.run([str(exe),*map(str,args)],capture_output=True,timeout=180)
    if completed.returncode:
        raise RuntimeError(completed.stderr.decode("utf-8","replace"))
    return json.loads(completed.stdout)


def generation_bytes(workspace):
    total=0
    for base,dirs,files in os.walk(workspace/"generations"):
        for name in files:
            try:
                total+=(Path(base)/name).stat().st_size
            except FileNotFoundError:
                pass
    return total


def states(workspace):
    if not (workspace/"catalog.db").exists():
        return None,[]
    try:
        with closing(sqlite3.connect(f"file:{(workspace/'catalog.db').as_posix()}?mode=ro",uri=True,timeout=.2)) as db:
            entry=db.execute("SELECT value FROM knowledge_state WHERE key='active_generation'").fetchone()
            active=int(entry[0]) if entry else None
            return active,[r[0] for r in db.execute("SELECT generation FROM knowledge_generations WHERE state!='ready' AND generation>? ORDER BY generation", (active or 0,))]
    except sqlite3.OperationalError as e:
        if not any(s in str(e) for s in ["no such table","locked","unable to open"]):
            raise
        return None,[]


def observe(exe,ws,argv,previous,cancel=False,query=False):
    start=time.perf_counter()
    peak=generation_bytes(ws)
    published=None
    reader=None
    read_at=None
    before_cancel=None
    args=[str(exe),*map(str,argv),"--data-dir",str(ws)]
    with subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as proc:
        try:
            while proc.poll() is None:
                active,pending=states(ws)
                peak=max(peak,generation_bytes(ws))
                if query and pending and reader is None:
                    read_at=time.perf_counter()
                    reader=subprocess.Popen([str(exe),"search","sentinel-alpha","--retrieval-mode","lexical","--baseline","--data-dir",str(ws)],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
                if reader is not None and reader.poll() is not None and read_at is not None:
                    read_ms=(time.perf_counter()-read_at)*1000
                    read_at=None
                if cancel and pending:
                    before_cancel=active
                    proc.terminate()
                    break
                if active is not None and active!=previous and published is None:
                    published=(time.perf_counter()-start)*1000
                if time.perf_counter()-start>240:
                    raise TimeoutError("maintenance scenario exceeded 240 seconds")
                time.sleep(POLL)
            out,err=proc.communicate(timeout=10)
            if not cancel and proc.returncode:
                raise RuntimeError(err.decode("utf-8","replace"))
            ms=(time.perf_counter()-start)*1000
            active,pending=states(ws)
            if cancel:
                assert before_cancel==previous==active and pending and proc.returncode
            else:
                response=json.loads(out)
                assert active!=previous and not pending
            result=dict(process_ms=ms,observed_publish_ms=(published or ms) if not cancel else None,
                        sampled_peak_generation_bytes=max(peak,generation_bytes(ws)),end_generation_bytes=generation_bytes(ws),
                        active_generation=active,pending_generations=pending)
            if reader:
                stream,err=reader.communicate(timeout=20)
                assert reader.returncode==0,err
                bundle=json.loads(stream)
                assert bundle["generation"]==previous and any("sentinel-alpha" in x["excerpt"] for x in bundle["evidence"])
                result["concurrent_read"]=dict(generation=bundle["generation"],elapsed_upper_bound_ms=read_ms if read_at is None else (time.perf_counter()-read_at)*1000)
            if not cancel:
                status=command(exe,"status","--data-dir",ws)
                result.update(vector_build=status["vector_build"],source_scan=response.get("scan"))
            return result
        finally:
            if proc.poll() is None:
                proc.kill(); proc.wait()
            if reader and reader.poll() is None:
                reader.kill(); reader.wait()


def benchmark(exe,model,folder):
    ws=folder/"workspace"
    root=folder/"source"
    root.mkdir()
    for i in range(32):
        text=f"Database maintenance note {i}. This independent technical record concerns partition {i}."
        if i==31:
            text+=" The sentinel-alpha witness remains readable across updates."
        (root/f"part-{i}.txt").write_text(text,encoding="utf-8")
    ingest=["ingest","--root",root]
    result={"initial":observe(exe,ws,[*ingest,"--model-dir",model],None)}
    gen=result["initial"]["active_generation"]
    assert result["initial"]["vector_build"]["encoded"]==32
    (root/"part-0.txt").write_text("One changed note now covers hash table spilling.",encoding="utf-8")
    result["single_edit"]=observe(exe,ws,ingest,gen,query=True)
    gen=result["single_edit"]["active_generation"]
    assert [result["single_edit"]["vector_build"][k] for k in ("encoded","reused")]==[1,31]
    (root/"part-1.txt").rename(root/"moved.txt")
    result["move"]=observe(exe,ws,ingest,gen)
    gen=result["move"]["active_generation"]
    assert result["move"]["source_scan"]["moved"]==1 and result["move"]["vector_build"]["encoded"]==0
    (root/"part-2.txt").unlink()
    result["delete"]=observe(exe,ws,ingest,gen)
    gen=result["delete"]["active_generation"]
    assert result["delete"]["source_scan"]["deleted"]==1 and result["delete"]["vector_build"]["encoded"]==0
    (root/"part-3.txt").write_text("New generation sentinel requiring model work.",encoding="utf-8")
    result["cancel_after_stage"]=observe(exe,ws,ingest,gen,cancel=True)
    after_cancel=command(exe,"search","sentinel-alpha","--baseline","--retrieval-mode","lexical","--data-dir",ws)
    assert after_cancel["generation"]==gen and any("sentinel-alpha" in e["excerpt"] for e in after_cancel["evidence"])
    result["cancel_after_stage"]["readable_generation"]=after_cancel["generation"]
    def source():
        row=command(exe,"sources","--data-dir",ws)["sources"][0]
        return {k:row[k] for k in ("scan_state","last_success_generation","last_attempt_utc","last_success_utc","retryable_failures","pending_jobs")}
    result["interrupted_source"]=source()
    assert result["interrupted_source"]["scan_state"]=="interrupted" and result["interrupted_source"]["retryable_failures"]>0
    result["repair"]=observe(exe,ws,["repair"],gen)
    assert result["repair"]["vector_build"]["encoded"]==31
    result["repaired_source"]=source()
    assert result["repaired_source"]["scan_state"]=="succeeded" and result["repaired_source"]["pending_jobs"]==0
    # A parse error happens before staging and has no index_jobs yet.
    bad=root/"bad.json"
    bad.write_text('{"conversations":[{"conv_id":"test","messages":[{}]}]}',encoding="utf-8")
    fail=subprocess.run([str(exe),*map(str,ingest),"--data-dir",str(ws)],capture_output=True,timeout=60)
    assert fail.returncode and source()["scan_state"]=="failed" and source()["retryable_failures"]==1
    result["failed_source"]=source()
    bad.unlink()
    assert command(exe,*ingest,"--data-dir",ws)["reused_generation"] and source()["scan_state"]=="succeeded"
    result["after_retry"]=source()
    return dict(model=command(exe,"status","--data-dir",ws)["model"], samples_per_operation=1,
                generation_disk_sample_interval_ms=POLL*1000, measurements=result)


if __name__=="__main__":
    ap=argparse.ArgumentParser()
    ap.add_argument("--exe",type=Path,default=ROOT/"target/debug/kb.exe")
    ap.add_argument("--model",type=Path,default=ROOT/".local/models/multilingual-e5-small")
    ap.add_argument("--report",type=Path,required=True)
    args=ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="kb-maintenance-bench-") as path:
        out=benchmark(args.exe.resolve(),args.model.resolve(),Path(path).resolve())
    args.report.parent.mkdir(parents=True,exist_ok=True)
    args.report.write_text(json.dumps(out,indent=2)+"\n",encoding="utf-8")
    print("PASS full build / edit / move / delete / interrupted writer / repair / concurrent reader")
