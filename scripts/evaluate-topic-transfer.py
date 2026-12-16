"""Unseen task wording and varied title conventions, no model or user workspace needed."""

import json
import runpy
import subprocess
import tempfile
from pathlib import Path

suite = runpy.run_path(str(Path(__file__).with_name("evaluate-memory-topics.py")))
Session, BIN = suite["Session"], suite["BIN"]
ROWS = [
    ("s1", "Tundra cutover", "Stop shadow reads after two clean runs.", "decision"),
    (
        "s2",
        "Tundra runbook",
        "Compare both checksums before switching traffic.",
        "handoff",
    ),
    ("s3", "Tundra audit", "Both checksums matched on Friday.", "verification"),
    (
        "r1",
        "Map updates",
        "Road closures are signalled with route_gate_v2.",
        "decision",
    ),
    (
        "r2",
        "Navigator checks",
        "Route_gate_v2 was exercised in three tunnels.",
        "verification",
    ),
    ("x1", "灯塔推送", "订阅者只收工作日通知。", "preference"),
    ("x2", "灯塔交接", "告警合并后再次推送。", "handoff"),
    ("z1", "北岸推送", "保留节假日提醒。", "preference"),
    ("p1", "山谷预算", "客户确定总预算为十二万元。", "decision"),
    ("p2", "财务交接", "山谷费用由西区复核。", "handoff"),
    ("a1", "Pebble interface", "Persist the upload cursor.", "decision"),
    (
        "a2",
        "Pebble interface",
        "The upload cursor passed interruption testing.",
        "verification",
    ),
    ("q1", "Copper interface", "The download cursor resets on reconnect.", "decision"),
    ("n1", "Midnight export", "Run only after local midnight.", "summary"),
    ("n2", "Winter inventory", "Only base stock is counted.", "summary"),
]
QUESTIONS = [
    ("Tundra cutover", ["s1", "s2", "s3"]),
    ("who checked Tundra checksums", ["s1", "s2", "s3"]),
    ("route_gate_v2", ["r1", "r2"]),
    ("灯塔推送", ["x1", "x2"]),
    ("灯塔的通知偏好", ["x1", "x2"]),
    ("山谷预算与复核", ["p1", "p2"]),
    ("Pebble upload cursor", ["a1", "a2"]),
    ("Winter export", []),
    ("Northwind routing", []),
]


def run(root):
    docs = root / "docs"
    docs.mkdir()
    (docs / "info.txt").write_text("Local workspace fixture.", encoding="utf8")
    data = root / "data"
    subprocess.run(
        [
            BIN / "kb.exe",
            "ingest",
            "--root",
            docs,
            "--data-dir",
            data,
            "--embedding",
            "test",
        ],
        check=True,
        timeout=30,
        capture_output=True,
    )
    path = root / "profile.json"
    path.write_text(
        json.dumps(
            dict(
                version=1,
                workspace_id="demo",
                scope_id="team",
                principal_id="worker",
                allow_memory=True,
                allow_write=True,
                allow_excerpts=True,
                whole_workspace=True,
                kb_path=str(BIN / "kb.exe"),
                data_dir=str(data),
            )
        )
    )
    session = Session(path)
    for row in ROWS:
        session.put(*row)
    session.close()
    session = Session(path)
    report = {}
    for mode in ["lexical", "organized"]:
        rows = []
        for query, expected in QUESTIONS:
            reply = session.call("recall_memories", query=query, limit=3, mode=mode)
            ids = []
            for hit in reply["citations"]:
                ref = session.call(
                    "get_evidence",
                    object_id=hit["object_id"],
                    file_version=hit["file_version"],
                )
                key = hit["object_id"].split(":", 1)[1]
                assert ref["text"] == next(r[2] for r in ROWS if r[0] == key)
                ids.append(key)
            rows.append(
                dict(
                    question=query,
                    expected=expected,
                    actual=ids,
                    missed=sorted(set(expected) - set(ids)),
                    extra=sorted(set(ids) - set(expected)),
                )
            )
        report[mode] = dict(
            cases=rows,
            matched=sum(len(set(r["actual"]) & set(r["expected"])) for r in rows),
            required=sum(len(r["expected"]) for r in rows),
            wrong=sum(len(r["extra"]) for r in rows),
            complete=sum(not r["missed"] and not r["extra"] for r in rows),
        )
        print(mode, {k: v for k, v in report[mode].items() if k != "cases"})
    session.close()
    return report


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="topic-transfer-") as tmp:
        result = run(Path(tmp))
    target = suite["ROOT"] / "docs/measurements/topic-transfer.json"
    target.write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf8"
    )
