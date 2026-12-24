"""Run in a build environment with integrations/link/requirements.txt and PyInstaller."""
from pathlib import Path
from importlib import metadata
import json
import subprocess
import sys
import tarfile

root = Path(__file__).resolve().parents[1]
enhanced = "--engines" in sys.argv[1:]
out = root/("target/link-engines" if enhanced else "target/link-helper")
engine_options=[]
if enhanced:
    for name in ("lance","pyarrow","real_ladybug","onnxruntime","tokenizers","numpy"):
        metadata.version({"lance":"pylance"}.get(name,name))
    for name in ("lance","real_ladybug","onnxruntime"):
        engine_options.extend(["--collect-all",name])
out.mkdir(exist_ok=True,parents=True)
source = root/"integrations/link"
subprocess.run([sys.executable, "-m", "PyInstaller", "--onedir", "--paths", str(root/"integrations/s3"), "--noconfirm", "--noupx", "--clean",
                "--distpath", str(out), "--name", "kb-link", "--specpath", str(out),
                "--workpath", str(out/"temp"), "--log-level", "WARN", *engine_options, str(source/"client.py")], check=True)
bundle=out/"kb-link"
licenses=bundle/"notices"
licenses.mkdir(exist_ok=True)
for dep in metadata.distributions():
    if dep.name.lower() in ("pip","setuptools","pyinstaller","pyinstaller-hooks-contrib"):
        continue
    for item in dep.files or []:
        if "license" in item.name.lower() or "copying" in item.name.lower():
            if item.suffix.lower() in ("",".txt",".md",".rst"):
                (licenses/(dep.name+"-"+item.name)).write_bytes(Path(dep.locate_file(item)).read_bytes())
plugin=root/"integrations/dsh"
manifest=json.loads((plugin/"package.json").read_text(encoding="utf8"))
with tarfile.open(bundle/"dsh-heterokb.tgz","w:gz") as package:
    for name in ("package.json","index.js","client.js","cordis.patch.yml","README.md"):
        package.add(plugin/name,"package/"+name)
manifest["files"].append("link")
(out/"package.json").write_text(json.dumps(manifest),encoding="utf8")
with tarfile.open(out/"dsh-heterokb-link.tgz","w:gz",compresslevel=4) as archive:
    archive.add(out/"package.json","package/package.json")
    for name in ("index.js","client.js","cordis.patch.yml","README.md"):
        archive.add(plugin/name,"package/"+name)
    archive.add(bundle,"package/link")
