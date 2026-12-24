"""Compare a committed 06B replica to the same input's native search-suite results."""

import argparse
from collections import defaultdict
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "integrations/link"))
from federated_index import Index, db  # noqa: E402

professional = runpy.run_path(str(ROOT / "scripts/evaluate-professional.py"))


def replicate(workspace, tmp):
    source = Index(tmp / "export.sqlite")
    center = Index(tmp / "center.sqlite")
    stamp = source.refresh(workspace)
    page = source.page("")
    assert len(page) == 24
    center.stage(page, True)
    for key, offset in center.pending():
        while size := center.accept(key, offset, source.block(key, offset)):
            offset += size
    center.commit(stamp)
    return center


def run(args, tmp):
    os.environ["HKB_E5_MODEL"] = str(args.model.resolve())
    inputs = tmp / "inputs"
    questions, _ = professional["corpus"](inputs)
    cases = [q for q in questions if q["sufficient"]]
    workspace = tmp / "workspace"
    execute = professional["run"]
    result, _ = execute(
        args.exe, "ingest", "--root", inputs, "--data-dir", workspace, "--model-dir", args.model.resolve()
    )
    assert result["scan"]["pdf_pages"] == 24
    center = replicate(workspace, tmp)
    with db(center.path, True) as c:
        assert c.execute("SELECT count(json_extract(value,'$.e5')) FROM refs").fetchone()[0] > 0
    # The evaluator alone resolves IDs to labels. No questions or judgments are indexed.
    labels = {}
    with db(workspace / "catalog.db", True) as c:
        for oid, raw in c.execute(
            "SELECT object_id,object_json FROM knowledge_objects WHERE generation=?",
            (result["generation"],),
        ):
            src = json.loads(raw)["source"]
            name = Path(src["path"]).resolve().relative_to(inputs).as_posix()
            labels[oid] = name + ("#p" + str(src["page"]) if src.get("page") else "")
    requests = [
        dict(id=q["id"], query=q["query"], mode=m, limit=20, top_k=20, hops=0)
        for q in cases
        for m in ("lexical", "vector", "hybrid")
    ]
    suite = tmp / "queries.json"
    suite.write_text(json.dumps(requests), encoding="utf-8")
    lines, _ = execute(args.exe, "search-suite", suite, "--data-dir", workspace, lines=True)
    native = defaultdict(dict)
    for req, row in zip(requests, lines, strict=True):
        b = row["bundle"]
        assert row["id"] == req["id"] and req["mode"] == b["retrieval_mode"]
        assert not b["test_embedding"] and b["embedding_dimensions"] == 384 and not b["graph_batches"]
        native[req["id"]][req["mode"]] = [hit["object_id"] for hit in b["evidence"]]
    metrics = defaultdict(dict)
    rows = []
    for q in cases:
        channels = native[q["id"]]
        channels["replica"] = [h["object_id"] for h in center.query(dict(query=q["query"], limit=20))]
        for mode in ("vector", "hybrid"):
            channels["replica_" + mode] = [
                h["object_id"]
                for h in center.query(dict(query=q["query"], limit=20, retrieval_mode=mode))
            ]
        for mode, ids in channels.items():
            top = list(dict.fromkeys(labels[oid] for oid in ids))[:5]
            ok = any(set(group).issubset(top) for group in q["sufficient"])
            rows.append(dict(id=q["id"], mode=mode, top=top, complete=ok))
            for group in ("all", q["task"], q["split"]):
                count = metrics[group].setdefault(mode, [0, 0])
                count[0] += int(ok)
                count[1] += 1
    return dict(
        metric="complete@5 by distinct PDF page or code file",
        model=professional["sha"](args.model / "model.onnx"),
        metrics=metrics,
        rows=rows,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--model", type=Path, default=ROOT / ".local/models/multilingual-e5-small")
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as scratch:
        report = run(args, Path(scratch).resolve())
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["metrics"]))
