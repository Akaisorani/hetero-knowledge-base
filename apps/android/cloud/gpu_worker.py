"""Optional Qwen3-ASR GPU on the operator's PC. No inbound port or local recording."""

import argparse
import base64
import json
import os
from pathlib import Path
import re
import subprocess

import numpy as np
from acoustics import dereverb


class Engine:
    def __init__(self, folder):
        os.environ["HF_HUB_OFFLINE"] = "1"
        import torch
        from qwen_asr import Qwen3ASRModel

        if not torch.cuda.is_available():
            raise RuntimeError("CUDA required")
        torch.set_num_threads(2)
        self.model = Qwen3ASRModel.from_pretrained(
            str(folder.resolve()),
            dtype=torch.bfloat16,
            device_map="cuda:0",
            max_inference_batch_size=8,
            max_new_tokens=180,
        )

    def batch(self, audio, english, terms):
        result = self.model.transcribe(
            audio=[(x, 16000) for x in audio],
            language="English" if english else None,
            context=", ".join(terms),
        )
        return [item.text.strip() for item in result]

    def decode(self, data):
        raw = base64.b64decode(data["pcm"], validate=True)
        if not 32000 <= len(raw) <= 736000 or len(raw) % 2:
            raise ValueError()
        x = np.frombuffer(raw, "<i2").astype(np.float32) / 32768
        terms = data["terms"]
        if len(terms) > 20 or any(
            not re.fullmatch(r"[\w .+/#-]{1,36}", w) for w in terms
        ):
            raise ValueError()
        if np.mean(x * x) < 1e-7:
            return ""
        if data["far"]:
            x = dereverb(x)
        return self.batch([x], data["english"], terms)[0]


def serve(engine, host):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", host):
        raise ValueError("Use a configured SSH alias")
    with subprocess.Popen(
        [
            "ssh",
            "-T",
            "-oBatchMode=yes",
            "-oServerAliveInterval=15",
            "-oServerAliveCountMax=2",
            host,
            "runuser -u heterokb -- python3 -IB /opt/hkb-asr08/gpu_bridge.py",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as ssh:
        try:
            if ssh.stdout.readline(128) != b"ready\n":
                raise RuntimeError("SSH bridge unavailable")
            print("GPU ready", flush=True)
            while True:
                line = ssh.stdout.readline(1048576)
                if not line:
                    break
                if not line.endswith(b"\n"):
                    raise ValueError("Oversized request")
                try:
                    reply = {"text": engine.decode(json.loads(line))}
                except Exception:
                    reply = {"error": "unavailable"}
                ssh.stdin.write(json.dumps(reply).encode() + b"\n")
                ssh.stdin.flush()
        finally:
            if ssh.poll() is None:
                ssh.terminate()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("host")
    args = parser.parse_args()
    serve(Engine(args.folder), args.host)
