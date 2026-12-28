"""Identical metered raw-source reader for both arms. No grading inputs."""
import argparse
import json
from hashlib import sha256
from pathlib import Path
import re
import subprocess
import sys
import time

MAX_BYTES = 65536
MAX_ROUNDS = 8
MAX_SECONDS = 300


def emit(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def fetch(root, term):
    # A raw regex or a numbered line range within the common source set.
    if match := re.fullmatch(r"([\w./-]+\.(?:c|dat|txt)):(\d+)-(\d+)", term):
        name, start, end = match.groups()
        path = (root / name).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            return "missing file"
        lines = path.read_bytes().decode("utf8", errors="replace").splitlines()
        return "\n".join(f"{i}:{lines[i-1]}" for i in range(max(1, int(start)), min(len(lines), int(end))+1))
    result = subprocess.run(["rg", "--no-config", "--no-heading", "--color", "never",
                             "--sort", "path", "-in", "--", term, "src"],
                            cwd=root, capture_output=True, timeout=20)
    return (result.stdout or result.stderr).decode("utf8", errors="replace").replace("\\", "/").strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("terms", nargs="*")
    parser.add_argument("--submit", action="store_true")
    args = parser.parse_args()
    folder = args.folder
    trial = json.loads((folder / "session.json").read_bytes())
    path = folder / "events.jsonl"
    log = [json.loads(s) for s in path.read_bytes().splitlines()] if path.exists() else []
    now = time.time()
    start = log[0]["start"] if log else now
    if (folder / "answer.json").exists():
        raise SystemExit("already submitted")
    if args.submit:
        if not log:
            raise SystemExit("start by reading the questions")
        answer = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
        if set(answer) != set(trial["questions"]) or any(
            set(row) != {"cause", "fix", "probe", "site"}
            or not all(isinstance(s, str) for s in row.values()) for row in answer.values()
        ):
            raise SystemExit("expected cause, fix, probe, site strings for each case")
        raw = (emit(answer) + "\n").encode()
        with (folder / "answer.json").open("xb") as out:
            out.write(raw)
        print(sha256(raw).hexdigest(), "seconds", round(now-start, 3))
        return
    if not log:
        if args.terms:
            raise SystemExit("read questions first")
        output = "\n\n".join(f"{k} {v}\n" + trial["hints"].get(k, "") for k, v in trial["questions"].items())
    else:
        if len(log) > MAX_ROUNDS or not 1 <= len(args.terms) <= 12:
            raise SystemExit("up to 8 rounds, 1-12 expressions each")
        quota = 16000 // len(args.terms)
        results = []
        for term in args.terms:
            text = fetch(Path(trial["root"]), term) or "(no matches)"
            if len(text.encode()) > quota:
                text = text.encode()[:quota].decode("utf8", errors="ignore") + "\n[...]"
            results.append(f"== {term}\n{text}")
        output = "\n".join(results)
    left = MAX_BYTES - sum(e["bytes"] for e in log)
    data = output.encode()[:left].decode("utf8", errors="ignore").encode()
    event = dict(start=now, elapsed=round(time.time()-start, 3), terms=args.terms,
                 bytes=len(data), sha256=sha256(data).hexdigest())
    with path.open("a", encoding="utf8") as out:
        out.write(emit(event) + "\n")
    sys.stdout.buffer.write(data + f"\nRemaining {left-len(data)} bytes, {MAX_ROUNDS-len(log)} rounds, "
                            f"{int(MAX_SECONDS-event['elapsed'])} seconds\n".encode())


if __name__ == "__main__":
    main()
