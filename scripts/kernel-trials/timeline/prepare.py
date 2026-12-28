"""Build two read-only evidence packets. Never read the grading file here."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic

ROOT = Path(__file__).resolve().parent


def render(questions, records):
    return "\n".join([*(f"{k}. {v}" for k, v in questions.items()), "",
                      *(f"[{k}] {records[k]}" for k in sorted(records))]) + "\n"


def prepare(kb, model, dest, home):
    questions = json.loads((ROOT / "questions.json").read_bytes())
    records = json.loads((ROOT / "inputs.json").read_bytes())
    model_id = json.loads((model / "manifest.json").read_bytes())["id"]
    inputs = home / "inputs"
    inputs.mkdir()
    for key, text in records.items():
        (inputs / f"{key}.txt").write_bytes(text.encode())

    def run(*args):
        result = subprocess.run([kb, *args, "--data-dir", home / "db"], capture_output=True,
                                timeout=180, env=dict(os.environ, KB_ONNX_DEVICE="cpu"))
        if result.returncode:
            raise RuntimeError(result.stderr.decode(errors="replace")[-500:])
        return json.loads(result.stdout)

    start = monotonic()
    source = run("ingest", "--root", inputs, "--model-dir", model)
    if source["scan"]["failed_paths"] or source["scan"]["indexed"] != len(records):
        raise ValueError("incomplete input")
    indexed = monotonic()
    verified, ranked = {}, {}
    for case, question in questions.items():
        packet = run("search", question, "--retrieval-mode", "hybrid", "--top-k", "5",
                     "--limit", "5", "--hops", "0")
        if packet["test_embedding"] or packet["embedding_model"] != model_id or packet["retrieval_mode"] != "hybrid":
            raise ValueError("wrong retrieval mode")
        ranked[case] = []
        for hit in packet["evidence"][:5]:
            path = Path(hit["source"]["path"])
            key = path.stem
            if path != inputs / f"{key}.txt" or records[key] not in hit["excerpt"]:
                raise ValueError("incomplete excerpt")
            if key not in verified:
                obj_id, version = hit["object_id"], hit["source"]["version"]
                obj = run("evidence", "--object-id", obj_id, "--file-version", str(version))
                if (obj["status"] != "current" or obj["object_id"] != obj_id or obj["file_version"] != version
                        or obj["source"]["source_id"] != source["source_id"]
                        or Path(obj["source"]["path"]) != path or records[key] not in obj["text"]):
                    raise ValueError("wrong original")
                verified[key] = records[key]
            ranked[case].append(key)
    elapsed = monotonic() - indexed
    dest.mkdir(parents=True, exist_ok=False)
    summary = dict(ranked=ranked, model=model_id, index_seconds=round(indexed-start, 3),
                   search_and_read_seconds=round(elapsed, 3), packet_bytes={})
    with kb.open("rb") as f:
        summary["binary_sha256"] = hashlib.file_digest(f, "sha256").hexdigest()
    for arm, rows in [("direct", records), ("kb", verified)]:
        packet = render(questions, rows).encode()
        (dest / f"{arm}.txt").write_bytes(packet)
        summary["packet_bytes"][arm] = len(packet)
    (dest / "retrieval.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf8")
    print(summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("kb", "model", "dest"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        prepare(args.kb.resolve(), args.model.resolve(), args.dest, Path(tmp).resolve())
