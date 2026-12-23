"""Pinned offline recognizer dependencies. Default APK downloads ASR weights on demand."""

import hashlib
from pathlib import Path
import shutil
import tarfile
import urllib.request
import zipfile

CACHE = Path(__file__).resolve().parents[2] / ".local/asr08"
BASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
MODEL = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
FILES = {
    "ort.aar": (
        "https://repo.maven.apache.org/maven2/com/microsoft/onnxruntime/"
        "onnxruntime-android/1.22.0/onnxruntime-android-1.22.0.aar",
        "04a4617a9c797cf49225595e45b5546081cb34c86ac817581141577d3b7dbfe2",
    ),
    "silero.onnx": (
        BASE + "asr-models/silero_vad.onnx",
        "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6",
    ),
    "speaker.onnx": (
        BASE
        + "speaker-recongition-models/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx",
        "53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b",
    ),
    "silero-license.txt": (
        "https://raw.githubusercontent.com/snakers4/silero-vad/master/LICENSE",
        "2e63e9a38b6e8fc0c7bc37ce174caca1862870856c6daf5697cfb785e925520b",
    ),
    "speaker-license.txt": (
        "https://raw.githubusercontent.com/modelscope/3D-Speaker/main/LICENSE",
        "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4",
    ),
    "sense-ok.tar.bz2": (
        BASE + "asr-models/" + MODEL + ".tar.bz2",
        "7d1efa2138a65b0b488df37f8b89e3d91a60676e416f515b952358d83dfd347e",
    ),
    "sherpa.aar": (
        BASE + "v2.0.4/sherpa-onnx-static-link-onnxruntime-2.0.4.aar",
        "0a8a733aeec4da28f0a22375606ee1c7d8b9c7125babd707a9a0d4e3a3975087",
    ),
    "stdlib.jar": (
        "https://repo.maven.apache.org/maven2/org/jetbrains/kotlin/kotlin-stdlib/1.9.24/kotlin-stdlib-1.9.24.jar",
        "858b902696da9cf585ab9d98ffc1c2712269828354dfe9107e3711b084a36468",
    ),
    "sherpa-license.txt": (
        "https://raw.githubusercontent.com/k2-fsa/sherpa-onnx/v2.0.4/LICENSE",
        "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30",
    ),
    "ort-license.txt": (
        "https://raw.githubusercontent.com/microsoft/onnxruntime/v1.22.0/LICENSE",
        "2f07c72751aed99790b8a4869cf2311df85a860b22ded05fa22803587a48922c",
    ),
    "sense-license.txt": (
        "https://raw.githubusercontent.com/modelscope/FunASR/58830eca4012644aac0c3218c3ccc7d98f003fda/MODEL_LICENSE",
        "7dba975a2069691db4992b0592d70828b330d2f8a30a71450f4e152a554e84f8",
    ),
}


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def prepare():
    CACHE.mkdir(exist_ok=True, parents=True)
    for name, (url, sha) in FILES.items():
        path = CACHE / name
        if path.exists() and digest(path) == sha:
            continue
        tmp = path.with_suffix(".partial")
        with (
            urllib.request.urlopen(url, timeout=180) as response,
            tmp.open("wb") as out,
        ):
            shutil.copyfileobj(response, out)
        if digest(tmp) != sha:
            raise ValueError("Invalid SHA-256 for " + name)
        tmp.replace(path)
    with zipfile.ZipFile(CACHE / "sherpa.aar") as aar:
        aar.extract("classes.jar", CACHE)
    assets = {
        "model.int8.onnx": "c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51",
        "tokens.txt": "f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc",
        "LICENSE": "221c6df10b0931a5629adad671ea48fb7747e034c414b6d2bfa275bc3dd4ea17",
    }
    missing = {
        n
        for n, h in assets.items()
        if not (CACHE / n).exists() or digest(CACHE / n) != h
    }
    if missing:
        with tarfile.open(CACHE / "sense-ok.tar.bz2", "r:bz2") as tar:
            for item in tar:
                name = item.name.split("/")[-1]
                if item.name != MODEL + "/" + name or name not in missing:
                    continue
                with tar.extractfile(item) as src, (CACHE / name).open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                if digest(CACHE / name) != assets[name]:
                    raise ValueError("Invalid model asset " + name)
                missing.remove(name)
        if missing:
            raise ValueError("Missing model asset")
    with zipfile.ZipFile(CACHE / "ort.aar") as aar:
        (CACHE / "ort.jar").write_bytes(aar.read("classes.jar"))
    return [CACHE / "classes.jar", CACHE / "stdlib.jar", CACHE / "ort.jar"]


EN_MODEL = "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"
EN_HASH = "6fc4426b54aa549a0019b8a75b8dea59164e71790a37ac56a045ad57f915f714"
EN_FILES = {
    "encoder.int8.onnx": "92a10bd9c23936ea0566c29f963bc57c2a5df4261b6a8921c39abea66557ca8b",
    "decoder.int8.onnx": "4d097bae3bac5c96018d5293ba39f1b657296102b142affda40378f38b020f41",
    "joiner.int8.onnx": "77a29f3e5ac7d37074e0af465391b80f314015d5b97f0f90c6c7767f1d56f428",
    "tokens.txt": "ec182b70dd42113aff6c5372c75cac58c952443eb22322f57bbd7f53977d497d",
}


def package_conference(apk):
    folder = CACHE / EN_MODEL
    folder.mkdir(exist_ok=True)
    if any(
        not (folder / n).exists() or digest(folder / n) != sha
        for n, sha in EN_FILES.items()
    ):
        archive = CACHE / "en-tdt-v2.tar.bz2"
        if not archive.exists() or digest(archive) != EN_HASH:
            tmp = archive.with_suffix(".partial")
            with (
                urllib.request.urlopen(
                    BASE + "asr-models/" + EN_MODEL + ".tar.bz2", timeout=180
                ) as src,
                tmp.open("wb") as dst,
            ):
                shutil.copyfileobj(src, dst)
            if digest(tmp) != EN_HASH:
                raise ValueError("Invalid conference model archive")
            tmp.replace(archive)
        with tarfile.open(archive, "r|bz2") as tar:
            for item in tar:
                name = item.name.split("/")[-1]
                if (
                    item.name == EN_MODEL + "/" + name
                    and name in EN_FILES
                    and item.isfile()
                ):
                    with (
                        tar.extractfile(item) as src,
                        (folder / name).open("wb") as dst,
                    ):
                        shutil.copyfileobj(src, dst)
        for name, sha in EN_FILES.items():
            if digest(folder / name) != sha:
                raise ValueError("Invalid conference model file " + name)
    for name in EN_FILES:
        apk.write(folder / name, "assets/conference/" + name)
    apk.writestr(
        "assets/conference/NOTICE",
        "NVIDIA Parakeet TDT 0.6B v2, https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2\n"
        "NVIDIA, CC BY 4.0 https://creativecommons.org/licenses/by/4.0/\n"
        "ONNX INT8 conversion by k2-fsa/sherpa-onnx, redistributed unchanged.\n"
        + BASE
        + "asr-models/"
        + EN_MODEL
        + ".tar.bz2\n",
    )


def package(apk, bundled=False):
    with zipfile.ZipFile(CACHE / "ort.aar") as aar:
        for abi in ("arm64-v8a", "x86_64"):
            for lib in ("libonnxruntime.so", "libonnxruntime4j_jni.so"):
                name = abi + "/" + lib
                apk.writestr("lib/" + name, aar.read("jni/" + name), zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(CACHE / "sherpa.aar") as aar:
        for abi in ("arm64-v8a", "x86_64"):
            name = abi + "/libsherpa-onnx-jni.so"
            apk.writestr("lib/" + name, aar.read("jni/" + name), zipfile.ZIP_DEFLATED)
    for name in (
        "model.int8.onnx",
        "tokens.txt",
        "LICENSE",
        "sense-license.txt",
        "sherpa-license.txt",
        "ort-license.txt",
        "silero.onnx",
        "speaker.onnx",
        "silero-license.txt",
        "speaker-license.txt",
    ):
        if bundled or name not in ("model.int8.onnx", "tokens.txt"):
            apk.write(CACHE / name, "assets/speech/" + name)
    apk.writestr(
        "assets/speech/NOTICE",
        "Optional NVIDIA Parakeet TDT 0.6B v2, CC BY 4.0, ONNX INT8 by k2-fsa/sherpa-onnx\n"
        "https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2 https://creativecommons.org/licenses/by/4.0/\n"
        "SenseVoiceSmall (int8 export by k2-fsa), see LICENSE and sense-license.txt\n"
        "sherpa-onnx and Kotlin stdlib, Apache 2.0, see sherpa-license.txt\n"
        "Silero VAD and 3D-Speaker CAM++, see silero-license.txt and speaker-license.txt\n"
        "ONNX Runtime, MIT, see ort-license.txt\n",
    )
