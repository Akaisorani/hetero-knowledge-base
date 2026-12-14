"""Exercise a partial snapshot, restore, continuation, migration and corruption rejection."""

import argparse
import json
import subprocess
import sqlite3
import tempfile
import time
from pathlib import Path


def compare_routes(run, moved, key, count):
    # Only modify the independent, disposable migrated test workspace.
    inventory = moved / "partitioned-sources" / key / "inventory.db"
    db = sqlite3.connect(inventory)
    terms = [f"FOLIO_{n:06}" for n in (0, count // 2, count - 1)] + [
        "FOLIO_MISSING",
        "review",
    ]
    results = []
    try:
        for route in ("filter", "full"):
            if route == "full":
                db.execute("ALTER TABLE keyword_filters RENAME TO filters_disabled")
                db.commit()
            records = []
            for term in terms:
                start = time.monotonic()
                response = run(
                    "search",
                    term,
                    "--data-dir",
                    moved,
                    "--source-id",
                    key,
                    "--retrieval-mode",
                    "lexical",
                    "--top-k",
                    "3",
                    "--limit",
                    "3",
                    "--hops",
                    "0",
                )
                elapsed = time.monotonic() - start
                rows = response["evidence"]
                if term == "FOLIO_MISSING":
                    assert not rows
                else:
                    assert rows and term in rows[0]["excerpt"], (term, rows)
                    assert all(r["source"]["source_id"] == key for r in rows)
                records.append(
                    ([r["object_id"] for r in rows], round(elapsed * 1000, 1))
                )
            results.append(records)
    finally:
        if db.execute(
            "SELECT count(*) FROM sqlite_master WHERE name='filters_disabled'"
        ).fetchone()[0]:
            db.execute("ALTER TABLE filters_disabled RENAME TO keyword_filters")
            db.commit()
        db.close()
    assert [r[0] for r in results[0]] == [r[0] for r in results[1]]
    return dict(
        equal=len(terms),
        filtered_ms=[r[1] for r in results[0]],
        full_ms=[r[1] for r in results[1]],
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", type=Path, default=Path("target/debug/kb.exe"))
    parser.add_argument("--model", default="test")
    parser.add_argument("--count", type=int, default=19)
    options = parser.parse_args()

    def run(*args, reject=False):
        result = subprocess.run(
            [options.kb, *args], capture_output=True, encoding="utf8"
        )
        if reject:
            assert result.returncode and "checksum" in result.stderr, result.stderr
            return
        assert result.returncode == 0, result.stderr[-1500:]
        return json.loads(result.stdout)

    with tempfile.TemporaryDirectory(dir=".local") as scratch:
        root = Path(scratch).resolve()
        source = root / "source"
        source.mkdir()
        for n in range(options.count):
            (source / f"item-{n:06}.txt").write_text(
                f"FOLIO_{n:06} review item {n}.", encoding="utf8"
            )
        workspace, backup, restored, moved = [
            root / name for name in ("w", "b", "r", "m")
        ]
        part = min(512, max(1, options.count // 4))
        key = run(
            "large-source",
            "register",
            workspace,
            source,
            "txt",
            options.model,
            "--files-per-part",
            str(part),
        )["source_id"]
        start = time.monotonic()
        first = run("large-source", "scan", workspace, key, "--steps", "1")
        assert first["remaining"] > 0 and first["published"] == 1
        hit = run(
            "search",
            "review",
            "--data-dir",
            workspace,
            "--retrieval-mode",
            "lexical",
            "--top-k",
            "1",
            "--limit",
            "1",
        )["evidence"][0]

        def check(location):
            read = run(
                "evidence",
                "--data-dir",
                location,
                "--object-id",
                hit["object_id"],
                "--file-version",
                str(hit["source"]["version"]),
            )
            assert (
                read["status"] == "current"
                and read["source"]["file_hash"] == hit["source"]["file_hash"]
            )

        run("backup", "--data-dir", workspace, "--backup-dir", backup)
        run("restore", "--data-dir", restored, "--backup-dir", backup)
        check(restored)
        finished = run("large-source", "scan", restored, key)
        assert finished["files"] == options.count and finished["remaining"] == 0
        run("workspace-migrate", "--data-dir", restored, "--destination", moved)
        check(moved)
        check(workspace)
        comparison = compare_routes(run, moved, key, options.count)
        original = next(backup.rglob("inventory.db"))
        with original.open("ab") as stream:
            stream.write(b"corrupt")
        run(
            "restore",
            "--data-dir",
            root / "broken",
            "--backup-dir",
            backup,
            reject=True,
        )
        assert not (root / "broken").exists()
        print(
            json.dumps(
                dict(
                    status="PASS",
                    files=finished["files"],
                    parts=finished["published"],
                    routes=comparison,
                    model=options.model,
                    seconds=round(time.monotonic() - start, 2),
                )
            )
        )


if __name__ == "__main__":
    main()
