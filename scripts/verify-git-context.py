"""Exercise Git boundaries with a synthetic local repository, no network."""
import json
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory

kb = Path(__file__).resolve().parents[1]/"target/release/kb.exe"
def call(*args,reject=False):
    res=run([kb,*args],capture_output=True,timeout=30)
    assert bool(res.returncode)==reject, (res.stdout[:140],res.stderr[:250])
    if not reject:
        return json.loads(res.stdout)

with TemporaryDirectory() as temp:
    base=Path(temp)
    repo=base/"example"
    repo.mkdir()
    data=base/"library"
    def git(*args):
        return run(["git","-C",repo,*args],capture_output=True,check=True,timeout=15).stdout.decode().strip()
    git("init","-b","main")
    (repo/"sample.md").write_text("ANCHOREDTASK placeholder text")
    git("add","sample.md")
    git("-c","user.name=Demo","-c","user.email=synthetic@example.invalid","-c","commit.gpgsign=false","commit","-m","Initialize sample")
    git("remote","add","origin","https://fake:NEVER_COPY_THIS@example.invalid/project.git")
    internal=repo/".git"/"logs"
    (internal/"probe.txt").write_text("GITPRIVATE")
    s=call("ingest","--data-dir",data,"--root",repo,"--embedding","test")["source_id"]
    assert not call("search","GITPRIVATE","--retrieval-mode","lexical","--data-dir",data)["evidence"]
    for root in (repo/".git",internal):
        call("ingest","--root",root,"--data-dir",base/"other","--embedding","test",reject=True)
        call("preview","--root",root,reject=True)
        call("large-source","register",data,root,"txt","test",reject=True)
    def read():
        d=call("dossier","--source",s,"--query","ANCHOREDTASK","--data-dir",data,"--git",repo)
        assert d["checkout"]["head"]==git("rev-parse","HEAD"),d["checkout"]
        assert d["checkout"]["remotes"]==["origin"] and "NEVER_COPY_THIS" not in json.dumps(d)
        return d["checkout"]["branch"]
    assert read()=="main"
    git("switch","-c","topic/index")
    assert read()=="topic/index"
    git("switch","--detach","HEAD")
    assert read() is None
    print("PASS .git exclusion, root and nested rejection, live branch switch, detached HEAD, remote redaction")
