"""Grade evidence coverage separately from the agent's decision and citations."""
import argparse
import json
from pathlib import Path

from prepare import ROOT, render


def coverage(report):
    expected = json.loads((ROOT / "expected.json").read_bytes())
    ranked = report["ranked"]
    if ranked.keys() != expected.keys() or any(len(ids) > 5 or len(set(ids)) != len(ids)
                                               for ids in ranked.values()):
        raise ValueError("invalid top five")
    return [key for key, (_, needed) in expected.items() if not set(needed) <= set(ranked[key])]


def grade(report, answers, direct=False):
    expected = json.loads((ROOT / "expected.json").read_bytes())
    records = json.loads((ROOT / "inputs.json").read_bytes())
    questions = json.loads((ROOT / "questions.json").read_bytes())
    ranked = report["ranked"]
    if not expected.keys() == questions.keys() == ranked.keys() == answers.keys():
        raise ValueError("incomplete or unexpected cases")
    supplied = set(records) if direct else set().union(*ranked.values())
    packet = render(questions, {k: records[k] for k in supplied}).encode()
    if len(packet) != report["packet_bytes"]["direct" if direct else "kb"]:
        raise ValueError("packet size mismatch")
    failures = {"retrieval": [] if direct else coverage(report), "decision": [], "citations": []}
    for key, (decision, needed) in expected.items():
        answer = answers[key]
        if answer["decision"] != decision:
            failures["decision"].append(key)
        if not set(needed) <= set(answer["refs"]) <= supplied:
            failures["citations"].append(key)
    return failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--retrieval-only", action="store_true", help="Check a new prepare.py run without agent answers.")
    args = parser.parse_args()
    if args.retrieval_only:
        missing = coverage(json.loads((args.folder / "retrieval.json").read_bytes()))
        print("cases missing evidence", missing)
        raise SystemExit(int(bool(missing)))
    submissions = json.loads((args.folder / "answers.json").read_bytes())
    for arm in ("direct", "release", "candidate"):
        report = "release" if arm == "direct" else arm
        failures = grade(json.loads((args.folder / f"{report}.json").read_bytes()),
                         submissions[arm], arm == "direct")
        print(arm, "failed cases", failures)
        if arm != "release" and any(failures.values()):
            raise SystemExit(1)
