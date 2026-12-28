"""Freeze the separate N-series before either agent receives any questions."""
import argparse
from datetime import datetime, timezone
from hashlib import file_digest
from pathlib import Path
import subprocess
import sys

from grade import FOLLOWUP, HERE, check_pins, read, save


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("run", "archive", "kb", "index"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    papers = read(HERE / "next-input.json")
    if set(papers) != set(" ".join(FOLLOWUP.values()).split()):
        raise ValueError("wrong batch")
    files = [HERE / f for f in ("next-input.json", "next-key.json", "read.py", "retrieve.py",
                                 "focus.py", "protocol.md", "prepare.py", "followup.py")]
    files += [HERE.parent / "evidence.py", args.kb, args.run / "hashes.json"]
    digests = {}
    for path in files:
        with path.open("rb") as f:
            key = ".local/community17/hashes.json" if path.name == "hashes.json" else path.resolve().relative_to(HERE.parents[2]).as_posix()
            digests[key] = file_digest(f, "sha256").hexdigest()
    args.archive.mkdir(parents=True)
    save(args.archive / "frozen.json", dict(frozen_utc=datetime.now(timezone.utc).isoformat(), sha256=digests))
    check_pins(args.archive, args.run)
    for name, ids in FOLLOWUP.items():
        folder = args.run / name
        folder.mkdir()
        save(folder / "questions.json", {i: papers[i] for i in ids.split()})
        subprocess.run([sys.executable, "-B", HERE / "focus.py", args.kb, args.index, folder], check=True)


if __name__ == "__main__":
    main()
