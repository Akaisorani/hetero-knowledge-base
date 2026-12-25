"""Build a locally signed APK with JDK 17 and Android SDK 35."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile

import speech_deps

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SDK = Path(os.environ["ANDROID_HOME"])
JDK = Path(os.environ["JAVA_HOME"])
TOOLS = Path(os.environ.get("ANDROID_BUILD_TOOLS", SDK / "build-tools/35.0.0"))
JAR = Path(os.environ.get("ANDROID_JAR", SDK / "platforms/android-35/android.jar"))
OUT = ROOT / "target/android"
KEY = ROOT / ".local/android-debug.jks"


def run(*args):
    subprocess.run(args, check=True, cwd=HERE)


def build(test=False, conference=False, abi=None):
    abi = abi or ("x86_64" if test else "arm64-v8a")
    abis = ("arm64-v8a", "x86_64") if abi == "universal" else (abi,)
    jars = speech_deps.prepare()
    OUT.mkdir(exist_ok=True, parents=True)
    KEY.parent.mkdir(exist_ok=True, parents=True)
    if not KEY.exists():
        run(
            JDK / "bin/keytool",
            "-genkeypair",
            "-keystore",
            KEY,
            "-storepass",
            "android",
            "-keypass",
            "android",
            "-alias",
            "debug",
            "-keyalg",
            "RSA",
            "-validity",
            "3650",
            "-dname",
            "CN=Android Debug",
        )
    run(TOOLS / "aapt2", "compile", "--dir", "res", "-o", OUT / "res.zip")
    flags = (
        ["--debug-mode", "--rename-manifest-package", "com.heterokb.mobile.test"]
        if test
        else []
    )
    manifest = HERE / "AndroidManifest.xml"
    if test:
        isolated = OUT / "AndroidManifest.xml"
        isolated.write_text(manifest.read_text("utf-8").replace(
            "com.heterokb.mobile.update", "com.heterokb.mobile.test.update"
        ).replace("com.heterokb.mobile.camera", "com.heterokb.mobile.test.camera"), "utf-8")
        manifest = isolated
    run(
        TOOLS / "aapt2",
        "link",
        *flags,
        "-I",
        JAR,
        "--manifest",
        manifest,
        "-A",
        "assets",
        "-o",
        OUT / "raw.apk",
        OUT / "res.zip",
    )
    with tempfile.TemporaryDirectory(dir=OUT) as classes:
        run(
            JDK / "bin/javac",
            "-encoding",
            "UTF-8",
            "-source",
            "8",
            "-target",
            "8",
            "-classpath",
            os.pathsep.join(map(str, jars)),
            "-bootclasspath",
            str(JAR) + os.pathsep + str(TOOLS / "core-lambda-stubs.jar"),
            "-d",
            classes,
            *sorted(HERE.glob("src/*.java")),
        )
        run(
            JDK / "bin/java",
            "-cp",
            TOOLS / "lib/d8.jar",
            "com.android.tools.r8.D8",
            "--min-api",
            "29",
            "--lib",
            JAR,
            "--output",
            OUT,
            *jars,
            *sorted(Path(classes).rglob("*.class")),
        )
    with zipfile.ZipFile(OUT / "raw.apk", "a") as apk:
        apk.write(OUT / "classes.dex", "classes.dex")
        speech_deps.package(apk, abis, bundled=conference)
        if conference:
            speech_deps.package_conference(apk)
    run(TOOLS / "zipalign", "-f", "4", OUT / "raw.apk", OUT / "aligned.apk")
    signer = [JDK / "bin/java", "-jar", TOOLS / "lib/apksigner.jar"]
    if test:
        target = OUT / ("HeteroKB-test.apk" if abi == "x86_64" else f"HeteroKB-test-{abi}.apk")
    else:
        target = OUT / f"HeteroKB-{abi}.apk"
    run(
        *signer,
        "sign",
        "--ks",
        KEY,
        "--ks-pass",
        "pass:android",
        "--out",
        target,
        OUT / "aligned.apk",
    )
    run(*signer, "verify", target)
    print(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--abi",
        choices=("arm64-v8a", "x86_64", "universal"),
        help="default arm64-v8a for phones, x86_64 for --test, universal for shared updates",
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="isolated debuggable package for emulator QA",
    )
    parser.add_argument(
        "--conference",
        action="store_true",
        help="bundle offline English conference recognition",
    )
    args = parser.parse_args()
    build(args.test, args.conference, args.abi)
