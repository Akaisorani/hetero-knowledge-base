"""Stage pinned CPU inference and PDF libraries for the x86-64 Linux bundle."""
import argparse
import hashlib
from pathlib import Path
import shutil
import tarfile
from urllib.request import urlopen
import zipfile


ARCHIVES = {
    "pdfium-linux-x64.tgz": (
        "https://github.com/bblanchon/pdfium-binaries/releases/download/chromium/7881/pdfium-linux-x64.tgz",
        "1470e21b8b4a3b4ad7f85684e2da11d94f3b69a86d81dee11b9b6709d927ac1d",
    ),
    "onnxruntime-cpu-1.22.0.whl": (
        "https://files.pythonhosted.org/packages/7a/d5/aa83d084d05bc8f6cf8b74b499c77431ffd6b7075c761ec48ec0c161a47f/onnxruntime-1.22.0-cp311-cp311-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl",
        "b978aa63a9a22095479c38371a9b359d4c15173cbb164eaad5f2cd27d666aa65",
    ),
}


def checked_download(cache, name, offline):
    url, expected = ARCHIVES[name]
    path = cache / name
    if not path.exists() and not offline:
        with urlopen(url, timeout=120) as response, path.with_suffix(".part").open("wb") as out:
            shutil.copyfileobj(response, out)
        path.with_suffix(".part").replace(path)
    with path.open("rb") as archive:
        if hashlib.file_digest(archive, "sha256").hexdigest() != expected:
            raise ValueError(f"SHA-256 mismatch for {path}")
    return path


def stage(cache, out, offline):
    cache.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    notices = out.parent / "notices"
    with tarfile.open(checked_download(cache, "pdfium-linux-x64.tgz", offline)) as archive:
        for member in archive:
            name = member.name.removeprefix("./")
            if not member.isfile():
                continue
            if name == "lib/libpdfium.so":
                destination = out / "libpdfium.so"
            elif name.startswith("licenses/") or name == "LICENSE":
                destination = notices / "pdfium" / Path(name).name
            else:
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as src, destination.open("wb") as target:
                shutil.copyfileobj(src, target)
    with zipfile.ZipFile(checked_download(cache, "onnxruntime-cpu-1.22.0.whl", offline)) as archive:
        for item in archive.namelist():
            name = Path(item).name
            if name == "libonnxruntime.so.1.22.0":
                destination = out / "libonnxruntime.so"
            elif name == "libonnxruntime_providers_shared.so":
                destination = out / name
            elif name in {"LICENSE", "ThirdPartyNotices.txt"}:
                destination = notices / "onnxruntime" / name
            else:
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(item) as src, destination.open("wb") as target:
                shutil.copyfileobj(src, target)
    for lib in ("libpdfium.so", "libonnxruntime.so", "libonnxruntime_providers_shared.so"):
        if not (out / lib).is_file():
            raise FileNotFoundError(lib)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    stage(args.cache, args.out, args.offline)
