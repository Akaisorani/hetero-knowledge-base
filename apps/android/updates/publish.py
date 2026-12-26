"""Publish the signed Android client, switching the manifest only after verification."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

ROOT = "/opt/heterokb-updates/releases"
SIGNER = "a9a29cd43662695eec3806886850cf7dad4204fbeac08d184aaeffd77f202c2e"


def output(*cmd):
    return subprocess.check_output(cmd).decode("utf-8", errors="replace")


def inspect(apk, notes):
    tools = Path(os.environ["ANDROID_BUILD_TOOLS"])
    java = Path(os.environ["JAVA_HOME"]) / "bin/java"
    certs = output(java, "-jar", tools / "lib/apksigner.jar", "verify", "--print-certs", apk)
    if re.findall(r"Signer #\d+ certificate SHA-256 digest: (\w+)", certs) != [SIGNER]:
        raise ValueError("Unexpected signer")
    badging = output(tools / "aapt2", "dump", "badging", apk)
    match = re.search(r"package: name='com\.heterokb\.mobile' versionCode='(\d+)' versionName='([0-9.]+)'", badging)
    if not match or "application-debuggable" in badging or not 0 < len(notes) <= 500:
        raise ValueError("Expected normal HKB package and a short release note")
    # Both architectures consume the same update URL, including older clients.
    with zipfile.ZipFile(apk) as archive:
        for abi in ("arm64-v8a", "x86_64"):
            for lib in ("libonnxruntime.so", "libonnxruntime4j_jni.so", "libsherpa-onnx-jni.so"):
                if f"lib/{abi}/{lib}" not in archive.namelist():
                    raise ValueError("Shared updates require build.py --abi universal")
    with apk.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    return dict(code=int(match[1]), name=match[2], bytes=apk.stat().st_size,
                sha256=digest, notes=notes)


def publish(apk, meta):
    current = subprocess.check_output(["ssh", "sas207",
                                       f"cd {ROOT} && if test -e current.json; then cat current.json; fi"])
    if current and json.loads(current).get("code", 0) >= meta["code"]:
        raise ValueError("Increase versionCode before publishing")
    sha = meta["sha256"]
    with tempfile.TemporaryDirectory() as temp:
        manifest = Path(temp) / "current.json"
        manifest.write_text(json.dumps(meta, ensure_ascii=False), "utf8")
        output("scp", apk, f"sas207:{ROOT}/{sha}.part")
        digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
        output("scp", manifest, f"sas207:{ROOT}/{digest}.json")
    previous = hashlib.sha256(current).hexdigest() if current else "-"
    helper = Path(__file__).resolve().parents[3] / "scripts/switch_update.py"
    subprocess.run(["ssh", "sas207", f"cd {ROOT} && flock -x .publish.lock "
                    f"python3 - current.json {previous} {digest}"], input=helper.read_bytes(), check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("apk", type=Path)
    parser.add_argument("--notes", required=True)
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    metadata = inspect(args.apk, args.notes)
    print(metadata)
    if args.publish:
        publish(args.apk, metadata)
