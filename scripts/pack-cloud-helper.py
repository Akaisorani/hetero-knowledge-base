"""Build the private Windows storage worker from the isolated packaging venv."""

from importlib import metadata
from pathlib import Path
import shutil
import subprocess
import sys

root = Path(__file__).resolve().parents[1]
out = root / "target" / "cloud-helper"
out.mkdir(exist_ok=True, parents=True)
licenses = out / "notices"
licenses.mkdir(exist_ok=True)
for name in [
    "pywin32",
    "h5py",
    "numpy",
    "wasmtime",
    "cryptography",
    "cffi",
]:
    package = metadata.distribution(name)
    for path in package.files:
        if name == "pywin32" and str(path) != "win32/License.txt":
            continue
        if path.name.lower() in ("license.txt", "license", "notice"):
            filename = (
                str(path).replace("/", "-") if name in ("h5py", "numpy") else path.name
            )
            shutil.copyfile(
                package.locate_file(path), licenses / f"{name}-{filename}.txt"
            )
license_path = next(
    p
    for p in Path(sys.base_prefix).glob("LICENSE*.txt")
    if p.name in ("LICENSE_PYTHON.txt", "LICENSE.txt")
)
shutil.copyfile(license_path, licenses / "python-LICENSE.txt")
subprocess.run(
    [
        sys.executable,
        "-m",
        "PyInstaller",
        "--clean",
        "--noconfirm",
        "--log-level",
        "WARN",
        "--onedir",
        "--paths",
        str(root / "integrations" / "link"),
        "--collect-binaries",
        "wasmtime",
        "--exclude-module",
        "botocore",
        "--name",
        "kb-storage",
        "--specpath",
        str(out),
        "--workpath",
        str(out / "work"),
        "--distpath",
        str(out),
        "--hidden-import",
        "win32timezone",
        str(root / "integrations" / "s3" / "desktop_storage.py"),
    ],
    check=True,
)
