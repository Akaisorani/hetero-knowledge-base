"""Disk stress for actual federation packets. No external endpoints or user data.
One physical source file and one compact indexed object per file. The producer's
catalog is seeded directly to isolate transfer, FTS, publication and recovery.
"""

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integrations/link"))
from federated_index import Index, db, digest, BLOCK  # noqa: E402
from hub import encode  # noqa: E402


def seed(source, folder, indices, version):
    with db(source.path) as c:
        c.execute("PRAGMA cache_size=-65536")
        last = None
        for i in indices:
            directory = folder / str(i // 1000)
            if directory != last:
                directory.mkdir(exist_ok=True)
                last = directory
            fid = f"file-{i:09d}"
            path = directory / (fid + ".txt")
            text = f"revision{version}ticket{i:09d}"
            raw = text.encode()
            path.write_bytes(raw)
            item = dict(
                object_id=f"chunk-{i:09d}",
                file_name=path.name,
                kind="chunk",
                file_version=version,
                excerpt=text,
                page=None,
                start_line=1,
                end_line=1,
            )
            payload = encode([item])
            sha = digest(raw)
            key = digest(sha.encode() + payload)
            c.execute(
                "INSERT OR REPLACE INTO files VALUES(?,?,?,?,?)", (fid, key, str(path), sha, len(payload))
            )
            c.execute(
                "INSERT INTO refs(key,oid,value) VALUES(?,?,?)",
                (key, item["object_id"], encode(item).decode()),
            )
            if i % 10000 == 9999:
                c.commit()
            if i % 100000 == 99999:
                print("seed", i + 1, flush=True)


def transfer(source, center, stamp):
    with center.receiving():
        return receive(source, center, stamp)


def receive(source, center, stamp):
    started = time.monotonic()
    after = ""
    while True:
        page = source.page(after)
        center.stage(page, not after)
        if not page:
            break
        after = page[-1][0]
    staged = time.monotonic()
    after = ""
    count = total = 0
    while pending := center.pending(after, 1024):
        after = pending[-1][0]
        i = 0
        while i < len(pending):
            files = pending[i : i + 512]
            packets = source.blocks(files)
            wire = encode(packets)
            done, resume = center.accept_many(files, json.loads(wire))
            total += len(wire)
            i += done
            if resume:
                pending[i] = resume
            count += done
        if count % 102400 == 0:
            print("transferred", count, round(time.monotonic() - staged, 1), flush=True)
    synced = time.monotonic()
    center.commit(stamp)
    return dict(
        files=count,
        packet_bytes=total,
        manifest_s=staged - started,
        transfer_s=synced - staged,
        publish_s=time.monotonic() - synced,
    )


def exercise(p, n, change, mib, seeded=False):
    start = time.monotonic()
    folder = p / "inputs"
    folder.mkdir(exist_ok=seeded)
    s, m = Index(p / "source.sqlite"), Index(p / "center.sqlite")
    if not seeded:
        seed(s, folder, range(n), 1)
    out = dict(seed_s=None if seeded else time.monotonic() - start)
    out["initial"] = transfer(s, m, "1")
    assert out["initial"]["files"] == n
    assert m.query(dict(query=f"revision1ticket{n - 1:09d}"))
    seed(s, folder, range(change), 2)
    seed(s, folder, range(n, n + change), 1)
    with db(s.path) as c:
        c.executemany(
            "DELETE FROM files WHERE fid=?", [(f"file-{i:09d}",) for i in range(change, 2 * change)]
        )
    out["delta"] = transfer(s, m, "2")
    assert out["delta"]["files"] == 2 * change
    with db(m.path, True) as c:
        assert c.execute("SELECT count(*) FROM files").fetchone()[0] == n
        for lo, version in ((0, 2), (n, 1)):
            records = list(
                c.execute(
                    "SELECT fid,value FROM files JOIN refs USING(key) WHERE fid>=? AND fid<?",
                    (f"file-{lo:09d}", f"file-{lo + change:09d}"),
                )
            )
            assert len(records) == change and all(
                json.loads(raw)["excerpt"] == f"revision{version}ticket{fid[5:]}" for fid, raw in records
            )
        assert not c.execute(
            "SELECT 1 FROM files WHERE fid>=? AND fid<?",
            (f"file-{change:09d}", f"file-{2 * change:09d}"),
        ).fetchone()
        assert not c.execute(
            "SELECT 1 FROM refs WHERE oid>=? AND oid<?",
            (f"chunk-{change:09d}", f"chunk-{2 * change:09d}"),
        ).fetchone()
        assert (
            c.execute(
                "SELECT count(*) FROM refs WHERE oid>=? AND oid<?",
                ("chunk-000000000", f"chunk-{change:09d}"),
            ).fetchone()[0]
            == change
        )
    assert m.query(dict(query="revision2ticket000000000"))
    assert not m.query(dict(query=f"revision1ticket000000000 revision1ticket{change:09d}"))
    assert m.query(dict(query=f"revision1ticket{n:09d}"))
    out["no_change"] = transfer(s, m, "3")
    assert not out["no_change"]["packet_bytes"]
    out["disk_bytes"] = sum(f.stat().st_size for f in p.glob("*.sqlite*"))
    # One large binary with a small searchable caption. Restart at a verified boundary.
    path = folder / "recording.bin"
    with path.open("wb") as f:
        for _ in range(mib):
            f.write(os.urandom(1 << 20))
    import hashlib

    with path.open("rb") as f:
        sha = hashlib.file_digest(f, "sha256").hexdigest()
    obj = dict(
        object_id="chunk-movie",
        file_name=path.name,
        kind="chunk",
        file_version=1,
        excerpt="movie",
        page=None,
        start_line=1,
        end_line=1,
    )
    payload = encode([obj])
    key = digest(sha.encode() + payload)
    with db(s.path) as c:
        c.execute("INSERT INTO files VALUES(?,?,?,?,?)", ("movie", key, str(path), sha, len(payload)))
        c.execute(
            "INSERT INTO refs(key,oid,value) VALUES(?,?,?)", (key, obj["object_id"], encode(obj).decode())
        )
    with db(m.path) as c:
        c.execute("INSERT INTO pending SELECT fid,key FROM files")
    m.stage([("movie", key)], False)
    offset = 0
    start = time.monotonic()
    for _ in range(max(1, mib)):
        offset += m.accept(key, offset, s.block(key, offset))
    m = Index(m.path)
    assert m.pending() == [(key, offset)] and offset == mib * BLOCK
    out["resume_offset"] = offset
    while size := m.accept(key, offset, s.block(key, offset)):
        offset += size
    m.commit("4")
    assert m.query(dict(query="movie"))
    out.update(large_mib=mib, large_s=time.monotonic() - start)
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--files", type=int, default=1000000)
    parser.add_argument("--change", type=int, default=1000)
    parser.add_argument("--mib", type=int, default=256)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    assert args.files > args.change * 2 > 0 and args.mib > 0
    with tempfile.TemporaryDirectory() as d:
        result = exercise(Path(d), args.files, args.change, args.mib)
        print(json.dumps(result), flush=True)
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(result, indent=2) + "\n")
