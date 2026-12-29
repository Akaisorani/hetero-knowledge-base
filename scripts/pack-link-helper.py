"""Run in a build environment with integrations/link/requirements.txt and PyInstaller."""
from pathlib import Path
from importlib import metadata
import json
import shutil
import subprocess
import sys
import tarfile

root = Path(__file__).resolve().parents[1]
# The desktop ships the same connector as the Agent. kb provides all compute.
out = root / "target/link-helper"
transport = root / "target/release/kb-transport.exe"
if not transport.is_file():
    raise SystemExit("Build kb-transport first with cargo build --release --locked -p kb-transport")
out.mkdir(exist_ok=True,parents=True)
source = root/"integrations/link"
# Do not let optional packages in the builder pull a second execution engine in.
excluded = ("aiortc", "aiohttp", "av", "aioice", "pylibsrtp", "botocore", "pydantic", "pydantic_core", "numpy", "pyarrow", "lance", "real_ladybug", "onnxruntime", "tokenizers")
exclude = [arg for name in excluded
           for arg in ("--exclude-module", name)]
subprocess.run([sys.executable, "-m", "PyInstaller", "--onedir", "--paths", str(root),
                "--paths", str(root/"integrations/s3"),
                "--noconfirm", "--noupx", "--clean",
                "--distpath", str(out), "--name", "kb-link", "--specpath", str(out),
                "--workpath", str(out/"temp"), "--log-level", "WARN", *exclude, str(source/"client.py")], check=True)
bundle=out/"kb-link"
shutil.copyfile(transport, bundle/transport.name)
licenses=bundle/"notices"
licenses.mkdir(exist_ok=True)
for dep in metadata.distributions():
    if dep.name.lower().replace("-", "_") in (*excluded,"pylance","pip","setuptools","pyinstaller","pyinstaller_hooks_contrib"):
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
# Create the Windows Agent directly from the same clean connection directory.
# Preserve the established kb-link/ archive root for existing installers.
shutil.make_archive(str(out/"heterokb-agent-windows-x64"), "zip", out, "kb-link")
manifest["files"].append("link")
(out/"package.json").write_text(json.dumps(manifest),encoding="utf8")
with tarfile.open(out/"dsh-heterokb-link.tgz","w:gz",compresslevel=4) as archive:
    archive.add(out/"package.json","package/package.json")
    for name in ("index.js","client.js","cordis.patch.yml","README.md"):
        archive.add(plugin/name,"package/"+name)
    archive.add(bundle,"package/link")
