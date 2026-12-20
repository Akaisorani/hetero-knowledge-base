"""Read a native PowerPoint table, internal image and a rejected external link."""

import argparse
import base64
import json
from pathlib import Path
import subprocess
import tempfile
import zipfile

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("kb", type=Path)
kb = parser.parse_args().kb.resolve()


def run(*args):
    p = subprocess.run([kb, *args], capture_output=True, encoding="utf8", timeout=90)
    if p.returncode:
        raise RuntimeError(p.stderr[-600:])
    return json.loads(p.stdout)


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp) / "input"
    root.mkdir()
    db = Path(tmp) / "db"
    image = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+s0coAAAAASUVORK5CYII="
    with zipfile.ZipFile(root / "table.pptx", "w") as pkg:
        pkg.writestr(
            "ppt/presentation.xml",
            '<presentation xmlns:r="urn:test/relationships"><sldIdLst><sldId r:id="r1"/></sldIdLst></presentation>',
        )
        pkg.writestr(
            "ppt/_rels/presentation.xml.rels",
            '<Relationships><Relationship Id="r1" Target="slides/slide8.xml"/></Relationships>',
        )
        pkg.writestr(
            "ppt/slides/slide8.xml",
            """<sld xmlns:r="urn:test/relationships">
          <p><t>TableMarker</t></p>
          <tbl><tr><tc><p><t>Method</t></p></tc><tc/><tc><p><t>Score</t></p></tc></tr>
          <tr><tc><p><t>Foo|bar</t></p></tc><tc/><tc><p><t>47.06</t></p></tc></tr></tbl>
          <p><oMath><sSup><e><t>e</t></e><sup><t>-x</t></sup></sSup></oMath></p>
          <chart r:id="chart"/><chart r:id="ignore"/>
          <blip r:embed="ext"/><blip r:embed="int"/></sld>""",
        )
        pkg.writestr(
            "ppt/slides/_rels/slide8.xml.rels",
            """<Relationships>
          <Relationship Id="chart" Type="urn:test/chart" Target="../charts/chart1.xml"/>
          <Relationship Id="ignore" Type="urn:test/chart" Target="../charts/chart2.xml" TargetMode="External"/>
          <Relationship Id="int" Type="urn:test/image" Target="../media/image.png"/>
          <Relationship Id="ext" Type="urn:test/image" Target="../media/ignored.png" TargetMode="External"/>
          </Relationships>""",
        )
        chart = """<chart><ser><tx><v>gain</v></tx>
          <cat><pt idx="1"><v>spring</v></pt><pt idx="2"><v>fall</v></pt></cat>
          <val><pt idx="2"><v>27.5</v></pt></val></ser></chart>"""
        pkg.writestr("ppt/charts/chart1.xml", chart)
        pkg.writestr("ppt/charts/chart2.xml", chart.replace("gain", "ExternalSecret"))
        for name in ["ignored", "image"]:
            pkg.writestr(f"ppt/media/{name}.png", base64.b64decode(image))
    sid = run(
        "large-source", "register", db, root, "all", "test", "--files-per-part", "1"
    )["source_id"]
    run("large-source", "scan", db, sid)
    items = run(
        "search",
        "TableMarker",
        "--data-dir",
        db,
        "--retrieval-mode",
        "lexical",
        "--hops",
        "0",
    )["evidence"]
    hit = next(r for r in items if "TableMarker" in r["excerpt"])
    lookup = (
        "evidence",
        "--data-dir",
        db,
        "--object-id",
        hit["object_id"],
        "--file-version",
        str(hit["source"]["version"]),
    )
    proof = run(*lookup, "--slide-images", "yes")
    assert "|Method||Score|" in proof["text"] and r"|Foo\|bar||47.06|" in proof["text"]
    assert "|横轴|gain|\n|spring||\n|fall|27.5|" in proof["text"]
    assert "ExternalSecret" not in proof["text"] and "e^(-x)" in proof["text"]
    assert len(proof["pictures"]) == 1 and proof["pictures"][0]["base64"] == image
    assert not run(*lookup).get("pictures")
    batch = run("__maintain-slides", db, root)
    assert batch["objects"] in (0, 1)
    assert not run("__maintain-slides", db, root)["remaining"]
    assert run(*lookup)["text"] == proof["text"]
    (root / "table.pptx").write_bytes(b"changed")
    assert not run(*lookup, "--slide-images", "yes").get("pictures")
    print(
        "PASS column order, empty cells, escaped delimiters, external links, on-demand and stale image checks"
    )
