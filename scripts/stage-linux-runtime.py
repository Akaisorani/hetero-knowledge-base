"""Stage pinned CPU inference and PDF libraries for the Linux x86_64 or AArch64 bundle."""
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
    "pdfium-linux-arm64.tgz": (
        "https://github.com/bblanchon/pdfium-binaries/releases/download/chromium/7881/pdfium-linux-arm64.tgz",
        "ee7f7b7d5468958336a818c1cd580bdd20972846b7377b13f9a923d92d1d4674",
    ),
    "onnxruntime-cpu-aarch64-1.32.0.whl": (
        "https://files.pythonhosted.org/packages/4a/8f/1e43fb994513c7c7a9c6965272ef89d963c1bd4080993a6267bf913701d1/onnxruntime-1.32.0-cp312-cp312-manylinux_2_28_aarch64.whl",
        "e36c187006e7a7c8b8d6d57f1a209dd63f52430dca6c282b177718ad6b841054",
    ),
    "onnxruntime-cpu-1.32.0.whl": (
        "https://files.pythonhosted.org/packages/a3/81/55845186c20cba59f614991f4065dea148e48eeb9749893768c85ce64327/onnxruntime-1.32.0-cp312-cp312-manylinux_2_28_x86_64.whl",
        "99e1074c4b2197accd5073052a465361be17b89c093b8ffb6e6bd8f986c52df8",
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


def stage(cache, out, offline, arch):
    pdfium, onnx = {
        "x86_64": ("pdfium-linux-x64.tgz", "onnxruntime-cpu-1.32.0.whl"),
        "aarch64": ("pdfium-linux-arm64.tgz", "onnxruntime-cpu-aarch64-1.32.0.whl"),
    }[arch]
    cache.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    notices = out.parent / "notices"
    with tarfile.open(checked_download(cache, pdfium, offline)) as archive:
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
    with zipfile.ZipFile(checked_download(cache, onnx, offline)) as archive:
        for item in archive.namelist():
            name = Path(item).name
            if name == "libonnxruntime.so.1.32.0":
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
    parser.add_argument("--arch", choices=("x86_64", "aarch64"), default="x86_64")
    args = parser.parse_args()
    stage(args.cache, args.out, args.offline, args.arch)
