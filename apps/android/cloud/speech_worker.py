"""Isolated Linux speech worker, no network listeners or audio files."""

import base64
import json
import os
from pathlib import Path
import socketserver
import sys
import time

import numpy as np
import sherpa_onnx
from acoustics import dereverb


def load_model(folder):
    return sherpa_onnx.OfflineRecognizer.from_qwen3_asr(
        str(folder / "conv_frontend.onnx"),
        str(folder / "encoder.int8.onnx"),
        str(folder / "decoder.int8.onnx"),
        str(folder / "tokenizer"),
        num_threads=2,
        max_total_len=640,
        max_new_tokens=180,
    )


def decode(model, data):
    raw = base64.b64decode(data["pcm"], validate=True)
    if not 32000 <= len(raw) <= 736000 or len(raw) % 2:
        raise ValueError()
    x = np.frombuffer(raw, "<i2").astype(np.float32) / 32768
    if np.mean(x * x) < 1e-7:
        return ""
    if data["far"]:
        x = dereverb(x)
    s = model.create_stream()
    if data.get("english"):
        s.set_option("language", "English")
    if data["terms"]:
        s.set_option("hotwords", ",".join(data["terms"]))
    s.accept_waveform(16000, x)
    model.decode_stream(s)
    return s.result.text.strip()


class Worker(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(5)
        try:
            data = json.loads(self.rfile.readline(1048576))
            if self.server.model is None:
                self.server.model = load_model(self.server.folder)
            text = decode(self.server.model, data)
            self.wfile.write(json.dumps(dict(text=text)).encode() + b"\n")
        except Exception:
            return
        finally:
            self.server.used = time.monotonic()


class Server(getattr(socketserver, "UnixStreamServer", object)):
    model = None
    request_queue_size = 1

    def service_actions(self):
        if self.model and time.monotonic() - self.used > 120:
            # Exit to release native ORT arenas. systemd restarts a lightweight listener.
            raise SystemExit(0)


if __name__ == "__main__":
    os.umask(0o077)
    path = Path(sys.argv[1])
    path.unlink(missing_ok=True)
    with Server(str(path), Worker) as server:
        server.folder = Path(sys.argv[2])
        server.serve_forever()
