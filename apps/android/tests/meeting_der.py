"""AMI SDM excerpts, non-overlap hypothesis, all reference speakers scored.
Millisecond intervals with no forgiveness collar. Unassigned speech is one
anonymous hypothesis speaker. Requires scipy for global optimal mapping.
"""

import json
from pathlib import Path
import sys

import numpy as np


def der(reference, rows, duration=180000):
    from scipy.optimize import linear_sum_assignment

    def mask(intervals):
        keys = sorted({key for a, b, key in intervals})
        out = np.zeros((len(keys), duration), np.int16)
        for a, b, key in intervals:
            if a < duration and b > 0:
                out[keys.index(key), max(0, a) : min(duration, b)] = 1
        return out

    ref = mask(reference)
    hyp = mask([(r["start"], r["end"], r["voice"]) for r in rows])
    a, b = ref.sum(axis=0), hyp.sum(axis=0)
    cost = ref.astype("float64") @ hyp.astype("float64").T
    correct = cost[linear_sum_assignment(-cost)].sum()
    speech = a.sum()
    if not speech:
        raise ValueError("No reference speech")
    miss = np.maximum(0, a - b).sum()
    extra = np.maximum(0, b - a).sum()
    confusion = np.minimum(a, b).sum() - correct
    return dict(
        speakers=len(hyp),
        seconds=float(speech / 1000),
        **{
            key: round(float(v / speech), 4)
            for key, v in zip(
                ("miss", "false_alarm", "confusion", "der"),
                (miss, extra, confusion, miss + extra + confusion),
            )
        },
    )


def prepare(src, out):
    import hashlib
    import io
    import pyarrow.parquet as pq
    import soundfile as sf

    with open(src, "rb") as f:
        if (
            hashlib.file_digest(f, "sha256").hexdigest()
            != "36f277c695a47e4f28b8f73060df611d89fa32deb0a095aca79330eb5d58249c"
        ):
            raise ValueError(src)
    for batch in pq.ParquetFile(src).iter_batches(batch_size=1):
        r = batch.to_pylist()[0]
        audio = r["audio"]
        name = Path(audio["path"]).name.split(".")[0]
        if name not in (
            "ES2004b",
            "IS1009a",
            "TS3003a",
            "EN2002b",
            "TS3003b",
            "ES2004c",
        ):
            continue
        d, s = sf.read(io.BytesIO(audio["bytes"]), start=60 * 16000, frames=180 * 16000)
        assert s == 16000
        sf.write(out / (name + ".wav"), d, s)
        turns = [
            [round((a - 60) * 1000), round((b - 60) * 1000), c]
            for a, b, c in zip(
                r["timestamps_start"], r["timestamps_end"], r["speakers"], strict=True
            )
            if b > 60 and a < 240
        ]
        Path(name + ".turns").write_text(json.dumps(turns))


if __name__ == "__main__":
    if sys.argv[1] == "prepare":
        prepare(sys.argv[2], Path(sys.argv[3]))
    else:
        rows = json.loads(Path(sys.argv[2]).read_text())
        print(
            der(
                json.loads(Path(sys.argv[1]).read_text()),
                rows if isinstance(rows, list) else rows["rows"],
            )
        )
