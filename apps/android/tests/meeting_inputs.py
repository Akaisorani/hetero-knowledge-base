"""Generate offline fixtures from the pinned model's own samples after build.py."""

import io
from pathlib import Path
import random
import struct
import sys
import tarfile
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import speech_deps as deps  # noqa: E402


def write(path, blocks):
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        for block in blocks:
            out.writeframesraw(block)


def inputs():
    archive = deps.CACHE / "sense-ok.tar.bz2"
    assert deps.digest(archive) == deps.FILES[archive.name][1]
    folder = deps.CACHE / "fixtures"
    folder.mkdir(exist_ok=True)
    samples = {}
    with tarfile.open(archive, "r|bz2") as tar:
        for member in tar:
            if member.name.endswith(".wav") and "/test_wavs/" in member.name:
                with wave.open(io.BytesIO(tar.extractfile(member).read())) as f:
                    assert f.getparams()[:3] == (1, 2, 16000)
                    samples[Path(member.name).stem] = f.readframes(f.getnframes())
    silence = bytes(32000)
    turns = [samples[name] for name in ("zh", "en", "ko", "ja", "yue", "zh", "en")]
    phrase = silence + silence.join(turns) + silence
    write(folder / "five.wav", [phrase])
    write(folder / "repeat.wav", [phrase] * 25)
    write(folder / "sparse.wav", [phrase] + [silence] * 3600 + [phrase])
    rng = random.Random(445)
    noise = b"".join(struct.pack("<h", round(rng.gauss(0, 480))) for _ in range(480000))
    write(folder / "quiet.wav", [silence] * 30 + [noise])


if __name__ == "__main__":
    inputs()
