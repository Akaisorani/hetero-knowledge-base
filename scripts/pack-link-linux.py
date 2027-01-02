"""Build an executable offline client from a checkout. No pip or network during packaging."""
from pathlib import Path
import shutil
import tarfile
import tempfile
import zipapp

root = Path(__file__).resolve().parents[1]
source = root / "integrations"
out = root / "target/link-linux"
out.mkdir(exist_ok=True, parents=True)
with tempfile.TemporaryDirectory() as scratch:
    for mod in ["client","codeagent_capture","native","center_storage","replica_store","sync_status","federation","federated_index","replica_features","replica_engines","replica_graph","replica_locks","replica_warm","updates","notices","peer_updates","session_pool","cloud_admin_client","agent_settings","settings","settings_ui","network","gateway","install","hub","join","portable","setup_link","link"]:
        shutil.copyfile(source/"link"/(mod+".py"),Path(scratch)/(mod+".py"))
    shutil.copyfile(source/"s3/index_cache.py", Path(scratch)/"index_cache.py")
    integrations = Path(scratch) / "integrations"
    for directory in [integrations, integrations/"connectors", integrations/"im"]:
        directory.mkdir()
        (directory/"__init__.py").touch()
    for module in (source/"connectors").glob("*.py"):
        if not module.name.startswith("test_"):
            shutil.copyfile(module, integrations/"connectors"/module.name)
    shutil.copyfile(source/"im/inbox.py", integrations/"im/inbox.py")
    # Force the distro interpreter even on hosts where PATH points to conda.
    (Path(scratch)/"__main__.py").write_text("""import os, sys
from pathlib import Path
here = Path(sys.argv[0]).resolve().parent
if (here/'kb').is_file() and (here/'bin/kb').is_file():
    os.environ['PATH'] = str(here)+os.pathsep+os.environ.get('PATH','')
    if (here/'federation-packages').is_dir():
        sys.path.insert(1,str(here/'federation-packages'))
import client
client.entry()
""",encoding="utf8")
    zipapp.create_archive(scratch, out/"kb-link", interpreter="/usr/bin/python3 -I")
    (out/"kb-link").chmod(0o755)
with tarfile.open(out/"dsh-heterokb.tgz","w:gz") as package:
    for name in ("package.json","index.js","client.js","cordis.patch.yml","README.md"):
        package.add(source/"dsh"/name,"package/"+name)
with tarfile.open(out/"heterokb-agent-linux.tar.gz","w:gz") as archive:
    for item in ("kb-link","dsh-heterokb.tgz"):
        info = archive.gettarinfo(str(out/item),arcname=item)
        info.mode=0o755 if item=="kb-link" else 0o644
        with (out/item).open("rb") as data:
            archive.addfile(info,data)
print(out/"heterokb-agent-linux.tar.gz")
