"""Stage pinned Pix2Text-MFR data beside kb.exe. No remote model code."""

import argparse
from pathlib import Path
from tempfile import NamedTemporaryFile
import hashlib
import urllib.request

REV = "bea257edb2653f2ae413b084f2ac0e8299d08df0"
FILES = {
    "decoder_model.onnx": "fd0f92d7a012f3dae41e1ac79421aea0ea888b5a66cb3f9a004e424f82f3daed",
    "encoder_model.onnx": "bd8d5c322792e9ec45793af5569e9748f82a3d728a9e00213dbfc56c1486f37d",
    "tokenizer.json": "3e2ab757277d22639bec28c9d7972e352d3d1dba223051fa674002dc5ab64df3",
}


def stage(target, source):
    target.mkdir(parents=True, exist_ok=True)
    for name, expected in FILES.items():
        dest = target / name
        if dest.exists() and hashlib.sha256(dest.read_bytes()).hexdigest() == expected:
            continue
        url = f"https://huggingface.co/breezedeus/pix2text-mfr/resolve/{REV}/{name}"
        with (
            (source / name).open("rb")
            if source
            else urllib.request.urlopen(url, timeout=90) as stream
        ):
            data = stream.read(90_000_001)
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("Checksum mismatch for " + name)
        with NamedTemporaryFile(dir=target, delete=False) as temp:
            temp.write(data)
        Path(temp.name).replace(dest)
        print("Verified", name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("target", type=Path, help="formula directory beside kb.exe")
    parser.add_argument("--source", type=Path, help="verified local download directory")
    args = parser.parse_args()
    stage(args.target, args.source)
