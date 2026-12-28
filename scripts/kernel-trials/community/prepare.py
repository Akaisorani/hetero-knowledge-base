"""Build an isolated PG 17.2 source snapshot and question-only batches."""
from hashlib import sha256
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ARCHIVE = "82ef27c0af3751695d7f64e2d963583005fbb6a0c3df63d0e4b42211d7021164"
BATCHES = {"dev": "S1 O1 D1 S2 O2 D2", "a": "S3 O3 D3 S4",
           "b": "D4 S5 O4 D5", "c": "O5 D6 S6 O6"}


def save(path, data):
    with path.open("x", encoding="utf8", newline="\n") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")


def prepare(base, output):
    index = base / "pg"
    manifest = json.loads((index / "manifest.json").read_bytes())
    if manifest["archive"] != ARCHIVE:
        raise ValueError("wrong PG archive")
    files = {k: v for k, v in manifest["files"].items() if k.startswith("src/backend/") and k.endswith(".c")}
    if len(files) != 852:
        raise ValueError("incomplete backend")
    output.mkdir(parents=True)
    root = output / "source"
    hashes = {}
    for name in [*files, "src/include/catalog/pg_proc.dat", "src/backend/utils/errcodes.txt"]:
        if ".." in Path(name).parts:
            raise ValueError(name)
        data = (base / "postgresql-17.2" / name).read_bytes()
        hashes[name] = sha256(data).hexdigest()
        if name in files:
            part, expected = files[name]
            if hashes[name] != expected or (index / str(part) / "src" / name).read_bytes() != data:
                raise ValueError("source mismatch " + name)
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    save(output / "hashes.json", hashes)
    questions = {}
    for subject in ("ddl", "ops", "sql"):
        questions.update(json.loads((HERE / f"{subject}-input.json").read_bytes()))
    for name, ids in BATCHES.items():
        folder = output / name
        folder.mkdir()
        save(folder / "questions.json", {i: questions[i] for i in ids.split()})
    print("source files", len(hashes), "batches", BATCHES)


if __name__ == "__main__":
    prepare(*map(Path, sys.argv[1:]))
