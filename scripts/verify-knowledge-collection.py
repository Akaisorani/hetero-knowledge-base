"""Verify checkpointed shards, Office locations, and federated citation replay."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile


def exercise(kb):
    def run(*args, expect_success=True):
        result=subprocess.run([str(kb), *map(str,args)], capture_output=True, encoding="utf-8", timeout=90)
        if expect_success:
            assert result.returncode == 0, result.stderr
            return json.loads(result.stdout)
        assert result.returncode != 0, result.stdout
        return result.stderr

    with tempfile.TemporaryDirectory(prefix="kb-collections-") as tmp:
        root=Path(tmp)
        source=root/"source"
        source.mkdir()
        for name, text in [
            ("decision.txt","Topaz launch was approved after cross-team review."),
            ("spec.txt","Topaz launch is documented in the release specification."),
            ("ledger.txt","Topaz launch has a verified checklist.")
        ]:
            (source/name).write_text(text,encoding="utf-8")
        with zipfile.ZipFile(source/"proposal.docx","w",zipfile.ZIP_DEFLATED) as package:
            package.writestr("word/document.xml",
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body><w:p><w:r><w:t>Topaz launch Office proposal</w:t></w:r></w:p></w:body></w:document>')
        with zipfile.ZipFile(source/"plan.pptx","w",zipfile.ZIP_DEFLATED) as package:
            package.writestr("ppt/presentation.xml",
                '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<p:sldIdLst><p:sldId id="256" r:id="b"/><p:sldId id="257" r:id="a"/></p:sldIdLst>'
                '<p:extLst><p:ext><p14:sectionLst xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main">'
                '<p14:section><p14:sldIdLst><p14:sldId id="256"/><p14:sldId id="257"/></p14:sldIdLst>'
                '</p14:section></p14:sectionLst></p:ext></p:extLst></p:presentation>')
            package.writestr("ppt/_rels/presentation.xml.rels",
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="a" Target="slides/slide5.xml"/>'
                '<Relationship Id="b" Target="slides/slide7.xml"/></Relationships>')
            for part, text in [(5,"Topaz launch Gamma milestone"), (7,"Topaz launch Omega milestone")]:
                package.writestr(f"ppt/slides/slide{part}.xml",
                    '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                    f'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:sld>')
        before={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in source.iterdir()}
        collection=root/"collection"
        args=("scan-shards",collection,source,4,"test")
        first=run(*args,"--steps",1)
        assert first=={"completed":1,"count":4,"finished":False},first
        assert not (collection/"shard-001").exists()
        assert run(*args)["finished"]
        assert run(*args)["finished"]  # A completed pass is a no-op.
        result=run("federate",collection,"search","Topaz launch")
        assert not result["errors"],result
        found={Path(hit["citation"]["source"]["path"]).name for hit in result["citations"]}
        assert {"proposal.docx","plan.pptx"}<=found,found
        gamma=next(hit for hit in result["citations"] if "Gamma milestone" in hit["citation"]["excerpt"])
        assert gamma["citation"]["source"]["page"]==2,gamma
        docx=next(hit for hit in result["citations"] if "Office proposal" in hit["citation"]["excerpt"])
        for hit,basis in [(gamma,"office-pptx-slide-utf8-v1"),(docx,"office-docx-body-utf8-v1")]:
            proof=run("federate",collection,"evidence",hit["leaf"],hit["object_id"],hit["file_version"])["evidence"]
            assert proof["status"]=="current" and proof["source"]["offset_basis"]==basis and proof["text"],proof
        result=run("federate",collection,"sql","SELECT count(*) AS n FROM knowledge.current_objects")
        assert len(result["leaves"])==4 and sum(leaf["rows"][0]["n"] for leaf in result["leaves"].values())>=5,result
        assert "scan-shards" in run("ingest","--root",source,"--data-dir",collection/"shard-000",
                                     "--embedding","test",expect_success=False)
        mixed=root/"mixed.json"
        mixed.write_text(json.dumps([
            {"id":"available","workspace":str(collection/gamma["leaf"])},
            {"id":"unreachable","credential":"missing.credential"},
        ]),encoding="utf-8")
        result=run("federate",mixed,"search","Gamma milestone")
        assert list(result["errors"])==["unreachable"] and result["citations"],result
        assert before=={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in source.iterdir()}
        (source/"new.txt").write_text("Chromium verification appeared during refresh.",encoding="utf-8")
        assert run(*args,"--refresh","--steps",2)["completed"]==2
        assert run(*args)["finished"]
        assert run("federate",collection,"search","Chromium verification")["citations"]
        print("PASS sharded resume, Office page/slide citations, federated SQL and refresh.")

        # Isolate the mixed-folder inputs from the index, prior fixtures and assertions.
        folder = root / "mixed-input"
        folder.mkdir()
        for name in ("proposal.docx", "plan.pptx", "decision.txt"):
            shutil.copyfile(source / name, folder / name)
        with zipfile.ZipFile(folder / "plan.pptx", "a") as package:
            package.writestr("ppt/media/padding.bin", bytes(45 * 1024**2))
        (folder / "sample.png").write_bytes(base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="))
        preview = run("preview", "--root", folder)
        assert preview["selected_files"] == 4 and not preview["oversized"], preview
        scan = run("ingest", "--root", folder, "--data-dir", root / "ordinary", "--embedding", "test")["scan"]
        assert (scan["indexed"], scan["visual_files"], scan["failed_paths"]) == (4, 1, 0), scan
        (folder / "gram.cpp").write_text("// example\n" * 300000 + "int CEDARTAIL = 1;\n", encoding="utf-8", newline="\n")
        db = root / "batch"
        def register(types):
            return run("large-source", "register", db, folder, types, "test")["source_id"]
        sid = register("txt")
        assert run("large-source", "scan", db, sid)["files"] == 1
        assert register("all") == sid
        report = run("large-source", "scan", db, sid, "--refresh")
        assert report["files"] == 5 and not report["report"]["failed_paths"], report
        for term in ("CEDARTAIL", "Omega milestone", "sample.png"):
            assert run("search", term, "--data-dir", db, "--retrieval-mode", "lexical")["evidence"], term
        print("PASS default PNG, 45 MiB slide deck, 3.1 MiB code tail and batch type expansion.")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--kb",required=True,type=Path)
    exercise(parser.parse_args().kb.resolve(strict=True))
