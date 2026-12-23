"""Reproducible paired, fixed-size test subsets. Run in a private scratch directory.
prepare writes input WAVs separately from labels. Inference never opens the labels.
"""

import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import time
import unicodedata

import numpy as np
import soundfile as sf
from meeting_score import edit_count

AMI = "edinburghcstr/ami/resolve/46f28f2503e2ec48f8867a84eef356c70476beab/"
ZH = "google/fleurs/resolve/70bb2e84b976b7e960aa89f1c648e09c59f894dd/data/cmn_hans_cn/"
FILES = {
    "sdm.parquet": (
        AMI + "sdm/test-00000-of-00004.parquet",
        "90eaf6b410dff4ab03a90af0ed6377c7e0947df55d08645382d4f5e36fd8a864",
    ),
    "ihm.parquet": (
        AMI + "ihm/test-00000-of-00004.parquet",
        "d95920dccc6924c15215239461bf5d1152fe07c9c61add073bd12da26dd602e0",
    ),
    "0000.parquet": (
        "openslr/librispeech_asr/resolve/71cacbfb7e2354c4226d01e70d77d5fca3d04ba1/other/test/0000.parquet",
        "38e0c86a8104585c577badd707ca4331e20fa2c645f46180af0b7bcdecff9249",
    ),
    "test.tar.gz": (
        ZH + "audio/test.tar.gz",
        "09d19ad18f5d7e91076880807e866cd16abd924c7052b55f71cdae91714fc166",
    ),
    "test.tsv": (
        ZH + "test.tsv",
        "5734461648f816181d7dab5fc79204b18c4b9bc2cd5138225b25c72d18385d21",
    ),
}
SIZE = 128
DATASETS = ("sdm", "ihm", "other", "cmn")


def selected(keys, count=SIZE):
    return sorted(keys, key=lambda k: hashlib.sha256(("hkb06:" + k).encode()).digest())[
        :count
    ]


def mobile(name, rows, keys):
    # Disjoint test IDs. Give only the WAV to Android, never the labels.
    silence = np.zeros(32000, dtype="float32")
    parts = [silence]
    labels = []
    for key in keys:
        b, ref = rows[key]
        x, sr = sf.read(io.BytesIO(b), dtype="float32")
        assert sr == 16000 and x.ndim == 1
        parts.extend([x, silence])
        labels.append([key, ref])
    sf.write(Path("inputs", name + ".wav"), np.concatenate(parts), 16000)
    Path(name + ".labels").write_text(json.dumps(labels))


def mobile_score(name, path):
    labels = json.loads(Path(name + ".labels").read_text())
    ref = units(" ".join(t for _, t in labels), name == "mobile-zh")
    obj = json.loads(Path(path).read_text())
    rows = obj if isinstance(obj, list) else obj["rows"]
    for field in ("initial", "text"):
        pred = units(
            " ".join(r.get(field, r["text"]) for r in rows), name == "mobile-zh"
        )
        errors = edit_count(ref, pred)
        print(name, field, errors, len(ref), f"{errors / len(ref):.2%}")


def save(name, rows, keys):
    if len(keys) != SIZE:
        raise ValueError("Not enough matching utterances")
    dest = Path("inputs", name)
    dest.mkdir(parents=True, exist_ok=True)
    labels = {}
    duration = 0
    for i, key in enumerate(keys):
        b, ref = rows[key]
        x, sr = sf.read(io.BytesIO(b), dtype="float32")
        assert x.ndim == 1 and sr == 16000 and sr <= len(x) <= 23 * sr
        duration += len(x) / sr
        stem = f"{i:04}"
        sf.write(dest / (stem + ".wav"), x, sr, subtype="PCM_16")
        labels[stem] = [key, ref]
    Path(name + ".labels").write_text(json.dumps(labels), encoding="utf8")
    print(name, len(keys), round(duration, 2), flush=True)


def prepare():
    import pyarrow.parquet as pq

    for f, (url, sha) in FILES.items():
        if not Path(f).exists():
            subprocess.run(
                [
                    "curl",
                    "-fLsS",
                    "--retry",
                    "3",
                    "-o",
                    f,
                    "https://huggingface.co/datasets/" + url,
                ],
                check=True,
            )
        with open(f, "rb") as src:
            if hashlib.file_digest(src, "sha256").hexdigest() != sha:
                raise ValueError(f)

    def read(name):
        rows = {}
        for batch in pq.ParquetFile(name + ".parquet").iter_batches(batch_size=128):
            for item in batch.to_pylist():
                b = item["audio"]["bytes"]
                info = sf.info(io.BytesIO(b))
                if not 1 <= info.duration <= 23:
                    continue
                k = (
                    item["id"]
                    if name == "0000"
                    else re.sub(r"^AMI_([^_]+)_([^_]+)_", r"\1_", item["audio_id"])
                )
                if k in rows:
                    raise ValueError(k)
                rows[k] = (b, item["text"])
        return rows

    far, near = read("sdm"), read("ihm")
    paired = selected(far.keys() & near.keys(), SIZE + 24)
    keys = paired[:SIZE]
    assert all(far[k][1] == near[k][1] for k in keys)
    save("sdm", far, keys)
    save("ihm", near, keys)
    mobile("mobile-en", far, paired[SIZE:])
    del far, near
    other = read("0000")
    save("other", other, selected(other))
    del other
    zh = {}
    for line in Path("test.tsv").read_text("utf8").splitlines():
        _, key, _, ref, _, length, _ = line.split("\t")
        if 16000 <= int(length) <= 23 * 16000:
            zh[key] = ref
    keys = selected(zh, SIZE + 24)
    rows = {}
    with tarfile.open("test.tar.gz", "r|gz") as corpus:
        for member in corpus:
            k = Path(member.name).name
            if member.isfile() and k in keys:
                rows[k] = (corpus.extractfile(member).read(), zh[k])
    save("cmn", rows, keys[:SIZE])
    mobile("mobile-zh", rows, keys[SIZE:])


def infer(mode, root, names):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cloud"))
    if mode == "gpu":
        from gpu_worker import Engine

        model = Engine(root)
    elif mode == "cpu":
        from speech_worker import load_model

        model = load_model(next((root / "quality").glob("sherpa-onnx-qwen*int8*25")))
    elif mode == "phone":
        from sherpa_onnx import OfflineRecognizer as ASR

        m = next(root.glob("sherpa-onnx-nemo-parakeet*int8"))
        en = ASR.from_transducer(
            **{
                n: str(m / (n + ".int8.onnx")) for n in ("encoder", "decoder", "joiner")
            },
            tokens=str(m / "tokens.txt"),
            num_threads=2,
            model_type="nemo_transducer",
        )
        zh = ASR.from_sense_voice(
            model=str(root / "model.int8.onnx"),
            tokens=str(root / "tokens.txt"),
            language="auto",
            use_itn=True,
            num_threads=2,
        )
    else:
        raise ValueError(mode)
    for name in names:
        paths = sorted(
            Path("inputs", name).glob("*.wav"), key=lambda p: p.stat().st_size
        )
        assert len(paths) == SIZE
        result = {}
        english = name != "cmn"
        start = time.monotonic()
        batch = 8 if mode == "gpu" else 1
        for i in range(0, SIZE, batch):
            files = paths[i : i + batch]
            audio = [sf.read(p, dtype="float32")[0] for p in files]
            if mode == "gpu":
                texts = model.batch(audio, english, [])
            else:
                x = audio[0]
                if mode == "phone":
                    model = en if english else zh
                    if english:
                        x = x[1:] - 0.93 * x[:-1]
                stream = model.create_stream()
                if english and mode == "cpu":
                    stream.set_option("language", "English")
                stream.accept_waveform(16000, x)
                model.decode_stream(stream)
                texts = [stream.result.text]
            result.update({p.stem: t for p, t in zip(files, texts, strict=True)})
        wall = time.monotonic() - start
        Path(f"{name}.{mode}").write_text(json.dumps(dict(wall=wall, text=result)))
        print(name, mode, round(wall, 2), flush=True)


def units(text, zh):
    text = (
        unicodedata.normalize("NFKC", text)
        .casefold()
        .replace("’", "'")
        .replace("'", "")
    )
    if zh:
        return [c for c in text if c.isalnum()]
    return re.findall(r"[^\W_]+", text)


def report(modes):
    for name in DATASETS:
        ref = json.loads(Path(name + ".labels").read_text())
        gold = {k: units(v[1], name == "cmn") for k, v in ref.items()}
        count = sum(map(len, gold.values()))
        for mode in modes:
            data = json.loads(Path(f"{name}.{mode}").read_text())
            assert data["text"].keys() == ref.keys() and len(ref) == SIZE
            errors = sum(
                edit_count(gold[k], units(t, name == "cmn"))
                for k, t in data["text"].items()
            )
            print(
                name,
                mode,
                errors,
                count,
                f"{errors / count:.2%}",
                round(data["wall"], 2),
            )


if __name__ == "__main__":
    if sys.argv[1] == "prepare":
        prepare()
    elif sys.argv[1] == "mobile":
        mobile_score(sys.argv[2], sys.argv[3])
    elif sys.argv[1] == "score":
        report(sys.argv[2:])
    else:
        infer(sys.argv[1], Path(sys.argv[2]), sys.argv[3:] or DATASETS)
