"""Exercise the installed Linux x86-64 bundle using only synthetic source files."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import runpy
import subprocess
import tempfile


def verify(bundle):
    tree = Path(__file__).resolve().parents[1]
    cli = str(bundle / "kb")
    subprocess.run(["sha256sum", "--quiet", "-c", "SHA256SUMS"], cwd=bundle, check=True)
    with tempfile.TemporaryDirectory(prefix="kb-linux-") as tmp:
        base = Path(tmp)
        workspace = base / "workspace"

        def call(*args):
            raw = subprocess.check_output([cli, *map(str, args), "--data-dir", str(workspace)],
                                          cwd=base, timeout=180)
            return json.loads(raw)

        version = subprocess.check_output([cli, "--version"], text=True).strip()
        team = tree / "fixtures/work-im/sources/team"
        imported = call("ingest", "--root", team, "--model-dir", bundle / "model")
        result = call("sql", "--timeout-ms", 120000, "--file", tree / "fixtures/work-im/project-trace.sql")
        assert result["rows"] and all(result["multimodal"][op]["native_calls"] > 0
                                      for op in ("vector", "graph", "lookup"))
        pdf_source = base / "pdf"
        pdf_source.mkdir()
        pdf = pdf_source / "optimizer.pdf"
        make_pdf = runpy.run_path(str(tree / "scripts/evaluate-professional.py"))["pdf"]
        make_pdf(pdf, [("Overview", "Storage structures."), ("Join order", "The optimizer compares join plans.")])
        checksum = hashlib.sha256(pdf.read_bytes()).digest()
        call("ingest", "--root", pdf_source)
        model = call("status")
        assert model["dimensions"] == 384
        pages = call("sql", "--query",
                     "SELECT object_id,file_version FROM knowledge.current_objects WHERE kind='chunk' AND page=2")
        row = pages["rows"][0]
        original = call("evidence", "--object-id", row["object_id"], "--file-version", row["file_version"])
        assert original["status"] == "current" and "optimizer" in original["text"]
        hits = call("search", "查询优化器如何选择连接顺序", "--retrieval-mode", "hybrid", "--top-k", 5, "--baseline")
        assert hits["evidence"] and not hits["test_embedding"]
        backup = base / "backup"
        call("backup", "--backup-dir", backup)
        restored = base / "restored"
        subprocess.run([cli, "restore", "--backup-dir", backup, "--data-dir", restored],
                       check=True, stdout=subprocess.DEVNULL, timeout=60)
        after = json.loads(subprocess.check_output([cli, "evidence", "--data-dir", restored,
                           "--object-id", row["object_id"], "--file-version", str(row["file_version"])]))
        assert after["text"] == original["text"] and hashlib.sha256(pdf.read_bytes()).digest() == checksum
        return {"version": version, "os": platform.platform(), "first_generation": imported["generation"],
                "generation": model["active_generation"], "dimensions": model["dimensions"],
                "three_engine_rows": len(result["rows"]),
                "native_calls": {op: result["multimodal"][op]["native_calls"] for op in ("vector", "graph", "lookup")},
                "pdf_page": original["source"]["page"], "search_evidence": len(hits["evidence"]),
                "restored_reference_current": after["status"] == "current"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    options = parser.parse_args()
    print(json.dumps(verify(options.bundle.resolve()), indent=2))
