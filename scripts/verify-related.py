"""Run related retrieval and cursor checks on a private copy of the work-IM fixture."""
import argparse
import json
from pathlib import Path
from shutil import copytree
import subprocess
import tempfile
from time import perf_counter


def verify(kb, model):
    work_fixture = Path(__file__).resolve().parents[1] / "fixtures/work-im/sources/team"
    with tempfile.TemporaryDirectory(prefix="kb-related-") as temp:
        root = Path(temp)
        source = root / "source"
        data = root / "workspace"
        copytree(work_fixture, source)

        def cli(command, *args):
            result = subprocess.run([str(kb), command, *map(str, args), "--data-dir", str(data)],
                                    capture_output=True, encoding="utf-8", check=True, timeout=45)
            return json.loads(result.stdout)

        model_args = ("--model-dir", model) if model else ("--embedding", "test")
        cli("ingest", "--root", source, *model_args)
        query = "线上回执 最多尝试三次"
        ranking = ["--retrieval-mode", "lexical", "--threshold", "0", "--top-k", "20"]
        start = perf_counter()
        one = cli("related", query, *ranking, "--page-size", "20")
        ranked_ms = (perf_counter() - start) * 1000
        ids = [hit["object_id"] for hit in one["related"]]
        assert len(ids) > 3 and len(ids) == len(set(ids)), one
        assert len(one["matches"]) and not one["next_cursor"], one
        assert set(ids).isdisjoint(row["object_id"] for row in one["matches"])
        assert not any(row["kind"] in {"file", "conversation"} for row in one["related"])
        sample = one["related"][0]
        cursor = None
        paged = []
        lengths = []
        first_cursor = None
        for _ in range(20):
            continuation = ["--cursor", cursor] if cursor else []
            batch = cli("related", query, *ranking, "--page-size", "2", *continuation)
            if cursor:
                assert not batch["matches"], batch
            lengths.append(len(batch["related"]))
            paged.extend(row["object_id"] for row in batch["related"])
            cursor = batch["next_cursor"]
            if first_cursor is None:
                first_cursor = cursor
            if not cursor:
                break
        assert paged == ids and first_cursor
        assert cli("related", query, *ranking, "--page-size", "1", "--cursor", first_cursor)["status"] == "cursor_expired"
        cutoff = cli("related", query, "--retrieval-mode", "lexical", "--threshold", "0.05", "--top-k", "2")
        expected = [hit for hit in one["related"] if hit["score"] >= 0.05][:2]
        assert cutoff["related"] == expected
        top = cli("related", query, "--retrieval-mode", "lexical", "--threshold", "0", "--top-k", "2")
        assert top["related"] == one["related"][:2] and not top["next_cursor"]
        step = sample["path"][-1]
        proof = cli("evidence", "--object-id", step["evidence_id"], "--file-version", step["evidence_version"])
        assert proof["status"] == "current" and step["to_id"] == sample["object_id"]
        start = perf_counter()
        fixed = cli("search", query, "--retrieval-mode", "lexical", "--hops", "2", "--limit", "20")
        fixed_ms = (perf_counter() - start) * 1000
        semantic = cli("related", query, "--retrieval-mode", "vector")
        assert semantic["test_embedding"] == (model is None) and semantic["matches"]
        changed = Path(sample["source"]["path"]).resolve(strict=True)
        assert changed.parent == source
        changed.write_bytes(changed.read_bytes() + b"\n")
        expired = cli("related", query, *ranking, "--page-size", "2", "--cursor", first_cursor)
        assert expired["status"] == "cursor_expired", expired
        return {
            "status": "PASS", "query": query, "synthetic": True, "model": "multilingual-e5-small" if model else "test",
            "ranked": len(ids), "page_lengths": lengths, "threshold_0_05_top2": len(expected), "top_k_2": len(top["related"]),
            "related_kinds": [hit["kind"] for hit in one["related"]],
            "related_files": [Path(hit["source"]["path"]).name for hit in one["related"]],
            "max_proof_steps": max(len(hit["path"]) for hit in one["related"]),
            "fixed_two_hops_rows": len(fixed["evidence"]), "fixed_two_hops_ms": round(fixed_ms, 3),
            "ranked_ms": round(ranked_ms, 3), "verified_proof": True, "source_change_expired_cursor": True,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", required=True, type=Path)
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    result = verify(args.kb.resolve(strict=True), args.model_dir.resolve(strict=True) if args.model_dir else None)
    text = json.dumps(result, indent=2, ensure_ascii=False)
    if args.report:
        args.report.write_text(text + "\n", encoding="utf-8")
    print(text)
