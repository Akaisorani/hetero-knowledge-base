"""Cross-modal linkage, time/region locators and stale evidence control."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

kb, ffmpeg = map(lambda p: Path(p).resolve(), sys.argv[1:3])
env = dict(
    os.environ,
    KB_ENGINE_MANIFESTS="[]",
    KB_FFMPEG_PATH=str(ffmpeg),
    KB_FFPROBE_PATH=str(ffmpeg.with_name("ffprobe" + ffmpeg.suffix)),
)
env.pop("KB_OCR_TESSERACT", None)
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    src = root / "files"
    src.mkdir()
    data = root / "workspace"

    def cli(*args):
        return json.loads(
            subprocess.check_output(
                [kb, *args, "--data-dir", data], env=env, timeout=60
            )
        )

    (src / "ledger.csv").write_text(
        "id,note\nALPHA-43,other\nALPHA-42,critical calibration status\n"
    )
    (src / "note.md").write_text(
        "ALPHA-42 changed. Critical calibration threshold confirmed."
    )
    image = src / "ALPHA-42.png"
    for fn, flags in [
        (image, ["-frames:v", "1"]),
        (src / "ALPHA-42.mp4", ["-t", "3", "-c:v", "mpeg4", "-pix_fmt", "yuv420p"]),
    ]:
        subprocess.run(
            [
                ffmpeg,
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc=s=320x160:r=8",
                *flags,
                fn,
            ],
            check=True,
            timeout=40,
        )
    (src / "ALPHA-42.srt").write_text(
        "1\n00:00:00,000 --> 00:00:02,000\nALPHA-42 calibration approved.\n"
    )
    cli(
        "ingest", "--root", src, "--extensions", "png,mp4,csv,md", "--embedding", "test"
    )

    def rows():
        return cli(
            "sql",
            "--query",
            "SELECT object_id, file_version, modality, location_json, start_offset, end_offset FROM knowledge.current_objects WHERE evidence_key='alpha-42'",
        )["rows"]

    items = rows()
    types = {r["modality"] for r in items}
    print(types)
    assert {"image", "table", "frame", "text", "subtitle"} <= types, items
    for row in items:
        if row["modality"] in ("image", "frame", "subtitle"):
            assert json.loads(row["location_json"])["type"]

    def links():
        result = cli(
            "search",
            "ALPHA-42 critical calibration",
            "--retrieval-mode",
            "prepared",
            "--top-k",
            "8",
            "--hops",
            "1",
            "--limit",
            "8",
        )
        return [
            q
            for r in result["evidence"]
            if (r.get("preparation") or {}).get("kind") == "shared_key"
            for q in r["preparation"]["summary_quotes"][1:]
        ]

    linked = links()
    valid = {r["object_id"] for r in items}
    assert linked and all(q["object_id"] in valid for q in linked), linked
    assert any(q.get("visual") for q in linked)
    image.write_bytes(b"stale")
    stale = {r["object_id"] for r in items if r["modality"] == "image"}
    assert not stale.intersection(r["object_id"] for r in rows())
    assert not stale.intersection(r["object_id"] for r in links())
    print(
        "PASS locations, shared business key, unrelated key excluded, stale image refused"
    )
