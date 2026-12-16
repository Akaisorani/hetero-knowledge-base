"""Adversarial project boundaries, topic drift, and versioned source validation."""

import json
import runpy
from pathlib import Path
import subprocess
import tempfile
import sys

suite = runpy.run_path(str(Path(__file__).with_name("evaluate-memory-topics.py")))
Session, BIN = suite["Session"], suite["BIN"]
CASES = [
    ("Indigo quorum", ["quorum", "canary"]),
    ("lease_epoch", ["lease-old", "lease-test"]),
    ("青鸟切换的批准人和演练结果", ["signoff", "drill"]),
    ("packet replay", ["packet", "harness"]),
    ("Orchid exporter", ["orchid"]),
    ("Nimbus shipping", []),
]
ROWS = [
    ("quorum", "Indigo gateway", "A quorum is required before activation.", "decision"),
    ("canary", "Indigo rollout", "Run the canary before the full rollout.", "handoff"),
    ("noise1", "Amber gateway", "Run the canary before the full rollout.", "handoff"),
    ("noise2", "Teal gateway", "All traffic moves to Europe.", "decision"),
    ("lease-old", "Database contract", "Increment lease_epoch at handoff.", "decision"),
    (
        "lease-test",
        "Election suite",
        "Reject a stale lease_epoch in the writer.",
        "verification",
    ),
    ("signoff", "青鸟发布", "变更批准人是林舟。", "decision"),
    ("drill", "青鸟演练", "切换耗时三秒。", "verification"),
    ("other", "海燕演练", "切换耗时十秒。", "verification"),
    ("orchid", "Orchid exporter", "All exports must be signed.", "decision"),
    ("wrong", "Garden exporter", "All exports are public.", "summary"),
    ("wrong2", "Nimbus importer", "CSV headers are optional.", "handoff"),
    ("wrong3", "Warehouse shipping", "Send weekly manifests.", "decision"),
]


def evaluate(tmp):
    docs = tmp / "docs"
    docs.mkdir()
    doc = docs / "memo.md"
    doc.write_text(
        "Packet replay invariant: exercise a slow consumer under load.", encoding="utf8"
    )
    ws = tmp / "workspace"

    def kb(*args):
        return json.loads(
            subprocess.check_output(
                [BIN / "kb.exe", *args, "--data-dir", ws], timeout=45
            )
        )

    kb("ingest", "--root", docs, "--embedding", "test")
    hit = kb("search", "packet replay", "--baseline", "--top-k", "1")["evidence"][0]
    ref = dict(object_id=hit["object_id"], file_version=hit["source"]["version"])
    profile = dict(
        version=1,
        workspace_id="desktop",
        scope_id="desktop",
        principal_id="local-user",
        data_dir=str(ws),
        kb_path=str(BIN / "kb.exe"),
        whole_workspace=True,
        allow_memory=True,
        allow_excerpts=True,
        allow_write=True,
    )
    path = tmp / "profile.json"
    path.write_text(json.dumps(profile), encoding="utf8")
    writer = Session(path)
    for row in ROWS:
        writer.put(*row)
    for key, title, body, kind in [
        ("packet", "Packet replay", "Use a bounded replay window.", "decision"),
        (
            "harness",
            "Regression harness",
            "Exercise a slow consumer under load.",
            "verification",
        ),
    ]:
        writer.call(
            "apply_knowledge_change",
            kind="memory.put",
            record_id=key,
            title=title,
            text=body,
            expected_revision=0,
            memory_kind=kind,
            visibility="project",
            evidence=[ref],
            idempotency_key=key,
        )
    writer.close()
    reader = Session(path)
    summary = {}
    for mode in ("lexical", "organized"):
        results = []
        for query, expected in CASES:
            reply = reader.call("recall_memories", query=query, limit=3, mode=mode)
            found = [r["object_id"].split(":", 1)[1] for r in reply["citations"]]
            results.append(
                dict(
                    query=query,
                    expected=expected,
                    found=found,
                    matched=len(set(found) & set(expected)),
                    wrong=sorted(set(found) - set(expected)),
                )
            )
        summary[mode] = results
        print(mode, [(r["matched"], r["wrong"]) for r in results], flush=True)
    restricted = tmp / "no-sources.json"
    restricted.write_text(
        json.dumps(
            dict(profile, principal_id="peer", whole_workspace=False, allow_write=False)
        )
    )
    peer = Session(restricted)
    assert not peer.call("recall_memories", query="packet replay")["citations"]
    peer.close()
    doc.write_text("Withdrawn.", encoding="utf8")
    for query in ["packet replay", "Regression harness"]:
        reply = reader.call("recall_memories", query=query)
        assert not reply["citations"] and not reply["topics"]
    reader.close()
    summary["checks"] = ["source_scope", "stale_source"]
    return summary


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="kb-boundaries-") as root:
        report = evaluate(Path(root))
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
        )

    assert all(
        not r["wrong"] and r["matched"] == len(r["expected"])
        for r in report["organized"]
    )
