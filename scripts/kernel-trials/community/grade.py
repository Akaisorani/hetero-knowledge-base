"""Seal first submissions, then combine mechanical checks and explicit reviews."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from prepare import BATCHES, HERE, save
from read import MAX_BYTES, MAX_ROUNDS, MAX_SECONDS
from retrieve import functions, owner

HOLDOUT = {k: v for k, v in BATCHES.items() if k != "dev"}
FOLLOWUP = {"d": "N1 N2 N3 N4", "e": "N5 N6 N7 N8"}


def read(path):
    return json.loads(path.read_bytes())


def check_pins(archive, run):
    for name, expected in read(archive / "frozen.json")["sha256"].items():
        path = run / "hashes.json" if name.endswith("/hashes.json") else Path(name)
        if sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"frozen file changed: {path}")
    for name, expected in read(run / "hashes.json").items():
        if sha256((run / "source" / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"modified source: {name}")


def seal(folder, archive, name):
    batch = folder / name
    questions = read(batch / "questions.json")
    raw = read(batch / "retrieved.json")
    report = dict(search_seconds=raw["seconds"], candidates={}, arms={})
    for key, entries in raw["results"].items():
        report["candidates"][key] = [
            {k: v for k, v in row.items() if k != "excerpt"} for row in entries["rows"]
        ]
    inputs = {k: v for path in HERE.glob("*-input.json") for k, v in read(path).items()}
    if questions != {k: inputs[k] for k in (HOLDOUT | FOLLOWUP)[name].split()}:
        raise ValueError("wrong input")
    for arm in ("direct", "kb"):
        root = batch / arm
        session = read(root / "session.json")
        answers = root / "answer.json"
        events = [json.loads(s) for s in (root / "events.jsonl").read_bytes().splitlines()]
        hints = {k: "\n".join(f"{r['site']} | {r['excerpt']}" for r in v["rows"])
                 for k, v in raw["results"].items()} if arm == "kb" else {}
        initial = "\n\n".join(f"{k} {v}\n" + hints.get(k, "") for k, v in questions.items())
        if (session["questions"] != questions or session["hints"] != hints
                or events[0]["sha256"] != sha256(initial.encode()).hexdigest()
                or Path(session["root"]) != (folder / "source").resolve()
                or read(answers).keys() != questions.keys()):
            raise ValueError("wrong session")
        seconds = round(answers.stat().st_mtime - events[0]["start"], 3)
        used = sum(event["bytes"] for event in events)
        if seconds < 0 or used > MAX_BYTES or len(events)-1 > MAX_ROUNDS:
            raise ValueError("invalid measurement")
        queries = [term for event in events for term in event["terms"]]
        report["arms"][arm] = dict(seconds=seconds, bytes=used, rounds=len(events)-1,
                                  reads=len(queries), repeated=len(queries)-len(set(queries)),
                                  answer_sha256=sha256(answers.read_bytes()).hexdigest(),
                                  answers=read(answers), events=events)
    save(archive / f"{name}.json", report)


def site_check(source, site):
    try:
        name, symbol, number = site.rsplit(":", 2)
        i = int(number)-1
        path = (source / name).resolve()
        if not path.is_relative_to((source / "src/backend").resolve()) or path.suffix != ".c":
            return False
        body = path.read_text("utf8", errors="replace")
        lines = body.split("\n")
        if not 0 <= i < len(lines) or not lines[i].strip():
            return False
        defs = functions(body)
        if owner(defs, i) != symbol:
            return False
        start = max(n for n, s in defs if s == symbol and n <= i)
        return not any(line.startswith("}") for line in lines[start:i+1])
    except (OSError, ValueError):
        return False


def check_meter(data):
    events = data["events"]
    terms = [term for e in events for term in e["terms"]]
    if (not events or events[0]["terms"] or data["seconds"] < 0
            or any(not 1 <= len(e["terms"]) <= 12 for e in events[1:])
            or any(e["bytes"] < 0 for e in events)
            or len(events)-1 != data["rounds"] or data["rounds"] > MAX_ROUNDS
            or sum(e["bytes"] for e in events) != data["bytes"] or data["bytes"] > MAX_BYTES
            or len(terms) != data["reads"] or len(terms)-len(set(terms)) != data["repeated"]):
        raise ValueError("invalid reader accounting")


def score(archive, source, batches):
    keys = {k: v for path in HERE.glob("*-key.json") for k, v in read(path).items()}
    review = read(archive / "review.json")
    for name in batches:
        report = read(archive / f"{name}.json")
        if set(report["arms"]) != {"direct", "kb"} or report["search_seconds"] < 0:
            raise ValueError("invalid paired run")
        for arm, data in report["arms"].items():
            total = data["seconds"] + (report["search_seconds"] if arm == "kb" else 0)
            check_meter(data)
            print(name, arm, "bytes", data["bytes"], "rounds", data["rounds"],
                  "reads", data["reads"], "seconds", round(total, 3))
            raw = json.dumps(data["answers"], ensure_ascii=False, sort_keys=True) + "\n"
            if sha256(raw.encode()).hexdigest() != data["answer_sha256"]:
                raise ValueError("changed answer")
            if set(data["answers"]) != set(batches[name].split()):
                raise ValueError("incomplete answer")
            for key, answer in data["answers"].items():
                marks = review[arm][key]["marks"]
                if len(marks) != 4 or not set(marks) <= {"0", "1"}:
                    raise ValueError("expected four binary marks")
                site = answer["site"]
                known = keys[key]["sites"]
                match = site.rsplit(":", 1)[0] in known
                valid = site_check(source, site)
                if marks[3] == "1" and not valid:
                    raise ValueError(f"unverified site: {site}")
                if (not match or "0" in marks) and not review[arm][key].get("note"):
                    raise ValueError("document exceptions")
                found = any(r["site"].rsplit(":", 1)[0] in known for r in report["candidates"][key])
                yield dict(batch=name, arm=arm, case=key, marks=marks, preferred=match and valid,
                           top5=found, complete=marks == "1111" and data["seconds"] <= MAX_SECONDS)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--seal", choices=list(HOLDOUT | FOLLOWUP))
    parser.add_argument("--followup", action="store_true")
    parser.add_argument("--check-pins", action="store_true", help="Require original files, including the exact HKB build")
    args = parser.parse_args()
    if args.seal or args.check_pins:
        check_pins(args.archive, args.run)
    if args.seal:
        seal(args.run, args.archive, args.seal)
    else:
        batches = FOLLOWUP if args.followup else HOLDOUT
        results = list(score(args.archive, args.run / "source", batches))
        reports = [read(args.archive / f"{name}.json") for name in batches]
        for arm in ("direct", "kb"):
            subset = [x for x in results if x["arm"] == arm]
            totals = {key: sum(r["arms"][arm][key] for r in reports)
                      for key in ("bytes", "rounds", "reads", "repeated", "seconds")}
            totals["search_seconds"] = round(sum(r["search_seconds"] for r in reports), 3) if arm == "kb" else 0
            totals["seconds"] = round(totals["seconds"] + totals["search_seconds"], 3)
            metrics = ["preferred", "complete"] + (["top5"] if arm == "kb" else [])
            print(arm, len(subset), "marks", [sum(int(x["marks"][i]) for x in subset) for i in range(4)],
                  {k: sum(x[k] for x in subset) for k in metrics}, totals)
