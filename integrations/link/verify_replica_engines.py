"""Real offline engines. Generate inputs separately from checks and reports."""

import json
import os
from pathlib import Path
import subprocess
import tempfile

from federated_index import Index, db
from replica_graph import traverse
from test_federated_index import KB, ingest
from hub import Problem


def run(*args):
    return json.loads(subprocess.check_output([KB, *map(str, args)], timeout=120))


def replica(root, tag, workspace):
    source = Index(root / (tag + "-source.sqlite"))
    center = Index(root / (tag + ".sqlite"))
    stamp = source.refresh(workspace)
    center.stage(source.page(""), True)
    for key, offset in center.pending():
        while size := center.accept(key, offset, source.block(key, offset)):
            offset += size
    center.commit(stamp)
    return center


def graph_test(root):
    paths = {}
    for key, body in [
        ("first", "ORCHID902 resolved by OPS-741"),
        ("bridge", "OPS-741 refers to DEV-914"),
        ("last", "DEV-914 answer=42"),
        ("hidden", "OPS-741 excluded"),
    ]:
        folder = root / key
        folder.mkdir()
        (folder / "notes.md").write_text(body)
        dest = root / (key + "-kb")
        ingest(folder, dest)
        idx = replica(root, key, dest)
        if key == "first":
            seed = idx.query(dict(query="ORCHID902"))[0]
        if key != "hidden":
            paths[key] = idx.path
    seeds = [["first", seed["object_id"], seed["file_version"]]]
    rows = traverse(paths, seeds)
    assert {r["library"] for r in rows} == {"bridge", "last"}, rows
    proof = next(r for r in rows if r["library"] == "last")
    assert [step["method"] for step in proof["retrieval"]["path"]] == ["OPS-741", "DEV-914"]
    assert not traverse(dict(first=paths["first"], last=paths["last"]), seeds)
    assert traverse(paths, seeds) == rows
    try:
        traverse(paths, [["first", seed["object_id"], 9]])
    except Problem:
        pass
    else:
        raise AssertionError("stale graph root")
    (root / "bridge/notes.md").write_text("new version")
    ingest(root / "bridge", root / "bridge-kb")
    replica(root, "bridge", root / "bridge-kb")
    assert not traverse(paths, seeds)
    print("PASS LadybugDB two-hop, restart, deselection, stale and replacement", flush=True)


def text_test(root):
    src = root / "text"
    src.mkdir()
    dest = root / "text-kb"
    (src / "project.py").write_text(
        "def check_login():\n    return 'password verification'\n\ndef handle_login():\n    return check_login()\n"
    )
    (src / "notes.md").write_text("Energy is stored in a rechargeable battery.")

    def update():
        run("ingest", "--root", src, "--data-dir", dest, "--model-dir", os.environ["HKB_E5_MODEL"])
        return replica(root, "code", dest)

    idx = update()
    with db(idx.path, True) as c:
        sizes = c.execute(
            "SELECT count(json_extract(value,'$.e5')),count(json_extract(value,'$.links')) FROM refs"
        ).fetchone()
        assert min(sizes) > 0, sizes
    args = dict(query="电池储存电能", retrieval_mode="vector")
    top = idx.query(args)[0]
    assert top["file_name"] == "notes.md" and "e5" not in top
    seed = idx.query(dict(query="handle_login"))[0]
    linked = traverse({"code": idx.path}, [["code", seed["object_id"], seed["file_version"]]])
    assert any(h["retrieval"]["path"][0]["relation"] != "SHARED_IDENTIFIER" for h in linked), linked
    with db(idx.path, True) as c:
        key = c.execute("SELECT key FROM refs WHERE oid=?", (top["object_id"],)).fetchone()[0]
    assert all(r["file_name"] == "notes.md" for r in idx.query(args, delta={key}))
    idx.stage([(fid, k) for fid, k in idx.page("") if k != key], True)
    active = idx.query(args, unchanged=True)
    assert active and all(r["file_name"] == "project.py" for r in active)
    assert idx.query(args)[0]["object_id"] == top["object_id"]
    (src / "notes.md").unlink()
    idx = update()
    assert not idx.query({"object_id": top["object_id"], "file_version": top["file_version"]})
    assert all(r["file_name"] == "project.py" for r in idx.query(args))
    print("PASS native E5 vectors, native edges, cosine retrieval and deletion", sizes, flush=True)


def audio_test(root):
    import shutil

    src = root / "audio"
    src.mkdir()
    dest = root / "audio-kb"
    shutil.copyfile(os.environ["HKB_TEST_WAV"], src / "113.wav")
    run("ingest", "--root", src, "--data-dir", dest, "--extensions", "wav", "--embedding", "test")
    idx = replica(root, "audio-copy", dest)
    rows = idx.query(dict(query="113"))
    timed = [r for r in rows if r.get("visual", {}).get("type") == "transcript"]
    assert timed and timed[0]["visual"]["audio_only"]
    src_info = timed[0]["visual"]
    assert src_info["start_ms"] < src_info["end_ms"]
    assert idx.query(dict(query=timed[0]["excerpt"]))
    print("PASS Whisper audio transcript with time range", flush=True)


def vision_test(root):
    from PIL import Image, ImageDraw

    src = root / "pictures"
    src.mkdir()
    dest = root / "vision-kb"
    for i in range(3):
        frame = Image.new("RGB", (320, 240), "#d7f4fa" if i == 0 else "#fcfcfc")
        art = ImageDraw.Draw(frame)
        if i == 0:
            art.ellipse((245, 28, 287, 70), fill="yellow")
            art.polygon(
                [(0, 165), (104, 43), (216, 180), (276, 83), (320, 171), (320, 240), (0, 240)],
                fill="#2e6e73",
            )
            art.polygon([(71, 78), (104, 43), (145, 89), (109, 71)], fill="white")
            art.rectangle((0, 187, 320, 240), fill="#326fc8")
        elif i == 1:
            for index, height in enumerate((26, 83, 64, 114, 145)):
                art.rectangle((45 + 50 * index, 190 - height, 76 + 50 * index, 190), fill="#2b72b0")
            art.line((25, 20, 25, 190, 294, 190), fill="#333333", width=3)
        else:
            art.ellipse((67, 36, 253, 206), fill="#f38020")
            art.ellipse((143, 19, 202, 56), fill="#2a9941")
        frame.save(src / f"{i}.png")
    run("ingest", "--root", src, "--data-dir", dest, "--extensions", "png", "--embedding", "test")
    before = replica(root, "vision", dest).status()[0]
    model = os.environ["HKB_VISION_MODEL"]
    assert run("vision-index", "--data-dir", dest, "--model-dir", model)["indexed"] == 3
    idx = replica(root, "vision", dest)
    assert idx.status()[0] != before
    for i, query in enumerate(("雪山和湖泊", "蓝色柱状图", "an orange fruit")):
        row = idx.query(dict(query=query, retrieval_mode="vision"))[0]
        assert row["file_name"] == f"{i}.png" and row["visual"]["type"] == "image", row
        assert row["retrieval"]["relation"] == "VISUAL_MATCH" and "fixed" not in row
    assert any(
        h["retrieval"].get("profile") == "fixed"
        for h in idx.query(dict(query=query, retrieval_mode="multimodal"))
    )
    print("PASS SigLIP 2 image top-1 3/3, vision-only update and multimodal fusion", flush=True)
    if os.environ.get("HKB_NAFLEX_MODEL"):
        assert (
            run(
                "vision-index",
                "--data-dir",
                dest,
                "--profile",
                "naflex-int8",
                "--model-dir",
                os.environ["HKB_NAFLEX_MODEL"],
            )["indexed"]
            == 3
        )
        idx = replica(root, "vision", dest)
        fixed = os.environ.pop("HKB_VISION_MODEL")
        try:
            row = idx.query(dict(query="蓝色柱状图", retrieval_mode="vision"))[0]
            assert row["retrieval"]["profile"] == "naflex" and row["file_name"] == "1.png", row
            print("PASS NaFlex independent vector space", flush=True)
        finally:
            os.environ["HKB_VISION_MODEL"] = fixed
    video = root / "video"
    video.mkdir()
    subs = root / "sub.srt"
    subs.write_text("1\n00:00:01,000 --> 00:00:03,000\nSaffron activated.\n")
    subprocess.run(
        [
            os.environ["KB_FFMPEG_PATH"],
            "-v",
            "error",
            "-loop",
            "1",
            "-i",
            src / "1.png",
            "-i",
            subs,
            "-t",
            "4",
            "-c:v",
            "mpeg4",
            "-c:s",
            "mov_text",
            video / "431.mp4",
        ],
        check=True,
        timeout=40,
    )
    dest = root / "video-kb"
    run("ingest", "--root", video, "--data-dir", dest, "--extensions", "mp4", "--embedding", "test")
    assert run("vision-index", "--data-dir", dest, "--model-dir", model)["indexed"] > 0
    idx = replica(root, "movie", dest)
    shot = idx.query(dict(query="蓝色柱状图", retrieval_mode="vision"))[0]
    assert shot["visual"]["type"] == "video_frame" and shot["visual"]["timestamp_ms"] < 4000
    speech = idx.query(dict(query="Saffron"))[0]
    where = idx.query(dict(object_id=speech["object_id"], file_version=speech["file_version"]))[0][
        "visual"
    ]
    assert (where["type"], where["start_ms"], where["end_ms"]) == ("video_subtitle", 1000, 3000)
    print("PASS silent video frame retrieval and timed subtitle citation", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        graph_test(root)
        text_test(root)
        vision_test(root)
        if os.environ.get("HKB_TEST_WAV"):
            audio_test(root)
