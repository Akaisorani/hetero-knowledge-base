"""Replay curated review notes against local code excerpts. No source files sent to the model."""

import argparse
import json
import runpy
import subprocess
import tempfile
from pathlib import Path

suite = runpy.run_path(str(Path(__file__).with_name("evaluate-memory-curation.py")))
BIN, Session = suite["BIN"], suite["Session"]


def run(directory, source, key):
    profile = suite["fixture"](directory, [])
    src = directory / "src"
    ws = directory / "workspace"
    notes = {
        k: (title, body, kind) for k, title, body, kind in suite["ROWS"] if k in "klm"
    }
    evidence = {}
    for k, file, needle in [
        ("k", "vecmergeinto.cpp", "void ExecVecMerge("),
        ("l", "vecmergeinto.cpp", "ExecVecInsert<CStoreInsert>"),
        ("m", "single_node_mergeinto.sql", "when not matched then insert"),
    ]:
        lines = (source / file).read_text(encoding="utf8").splitlines()
        line = next(i for i, s in enumerate(lines) if needle in s)
        start = (
            line
            if k != "l"
            else next(
                i
                for i, s in enumerate(lines)
                if "if (merge_not_matched_action_states !=" in s
            )
        )
        assert start <= line
        text = f"{file} lines {start + 1}-{line + 1}\n" + "\n".join(
            [lines[start], "...", lines[line]] if start < line else [lines[line]]
        )
        (src / f"{k}.md").write_text(text, encoding="utf8")
        evidence[k] = dict(file=file, line=line + 1, needle=needle)

    def kb(*args):
        return json.loads(
            subprocess.check_output(
                [BIN / "kb.exe", *args, "--data-dir", ws], timeout=60
            )
        )

    kb("ingest", "--root", src, "--embedding", "test")
    for k, item in evidence.items():
        hits = kb("search", item["needle"], "--baseline", "--top-k", "4")["evidence"]
        hit = next(h for h in hits if item["needle"] in h["excerpt"])
        ref = dict(object_id=hit["object_id"], file_version=hit["source"]["version"])
        writer = Session(profile)
        title, body, kind = notes[k]
        try:
            writer.call(
                "apply_knowledge_change",
                kind="memory.put",
                record_id=k,
                expected_revision=0,
                idempotency_key="review-" + k,
                title=title,
                text=body,
                memory_kind=kind,
                visibility="private",
                evidence=[ref],
            )
        finally:
            writer.close()

    def retrieve():
        reader = Session(profile)
        try:
            rows = reader.call("recall_memories", query="ExecVecMerge", limit=3)[
                "citations"
            ]
            keys = []
            for row in rows:
                rec = reader.call(
                    "get_evidence",
                    object_id=row["object_id"],
                    file_version=row["file_version"],
                )
                k = row["object_id"][7:]
                proof = reader.call(
                    "get_evidence",
                    object_id=rec["evidence"][0]["object_id"],
                    file_version=rec["evidence"][0]["file_version"],
                )
                assert evidence[k]["needle"] in proof["excerpt"]
                keys.append(k)
            return sorted(keys)
        finally:
            reader.close()

    report = dict(source=evidence, before=retrieve())
    result = subprocess.run(
        suite["command"](profile)
        + [
            "--key-file",
            key,
            "--api-url",
            "https://api.deepseek.com",
            "--llm-model",
            "deepseek-flash",
            "--protocol",
            "chat_completions",
        ],
        capture_output=True,
        timeout=120,
    )
    if result.returncode:
        raise RuntimeError(result.stderr[:240])
    report["batch"] = json.loads(result.stdout)
    report["after"] = retrieve()
    (src / "m.md").write_text("Fixture SQL was changed.", encoding="utf8")
    report["after_sql_edit"] = retrieve()
    assert "m" not in report["after_sql_edit"]
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True, type=Path)
    ap.add_argument("--key-file", required=True, type=Path)
    ap.add_argument("--output", required=True, type=Path)
    args = ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="hkb-review-replay-") as d:
        report = run(Path(d), args.source, args.key_file.resolve())
    print(report)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
