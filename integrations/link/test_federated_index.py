"""Only inputs/ is scanned. All expected outcomes live here."""

from pathlib import Path
import asyncio
import json
import os
import subprocess
import tempfile
import unittest

from federated_index import Index, db, BLOCK
from federation import Center
from hub import Problem

RUNTIME = Path(os.environ.get("HKB_RUNTIME", Path(__file__).resolve().parents[2] / "target/release"))
KB = RUNTIME / ("kb.exe" if os.name == "nt" else "kb")


def ingest(folder, dest):
    subprocess.run(
        [KB, "ingest", "--root", folder, "--data-dir", dest, "--embedding", "test"],
        check=True,
        stdout=subprocess.DEVNULL,
        timeout=60,
    )


@unittest.skipUnless(KB.exists(), "requires HKB_RUNTIME")
class Versions(unittest.TestCase):
    def test_shards_and_disabled_sources(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t)
            root = p / "inputs"
            root.mkdir()
            for n in range(3):
                (root / f"sample{n}.md").write_text(f"PARTITION{n} 中文资料", encoding="utf8")
            dest = p / "workspace"

            def run(*args):
                return subprocess.run(
                    [KB, *args], check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60
                ).stdout

            sid = json.loads(
                run("large-source", "register", dest, root, "md", "test", "--files-per-part", "1")
            )["source_id"]
            run("large-source", "scan", dest, sid)
            idx = Index(p / "index")
            idx.refresh(dest)
            self.assertEqual(len(idx.page("")), 3)
            self.assertTrue(idx.query(dict(query="中文资料")))
            run("source-set", "--source-id", sid, "--enabled", "no", "--data-dir", dest)
            idx.refresh(dest)
            self.assertFalse(idx.query(dict(query="中文资料")))

    def test_change_rules_during_pass(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / "inputs"
            root.mkdir()
            for name in ("one.md", "two.md", "three.md", "keep.txt"):
                (root / name).write_text("RULEFILE " + name)

            def run(command, *args):
                return json.loads(subprocess.check_output(
                    [KB, "large-source", command, Path(t) / "workspace", *args],
                    stderr=subprocess.PIPE, timeout=60,
                ))

            sid = run("register", root, "md", "test", "--files-per-part", "1")["source_id"]
            self.assertEqual(run("scan", sid, "--steps", "1")["phase"], "building")
            self.assertEqual(run("register", root, "txt", "test")["source_id"], sid)
            self.assertEqual(run("list")[0]["phase"], "queued")
            result = run("scan", sid)
            self.assertEqual((result["phase"], result["files"]), ("idle", 1))

    def test_delta_resume(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t)
            folder = p / "inputs"
            folder.mkdir()
            doc = folder / "main.md"
            doc.write_text("OLDFLAG599\n" + "qwerty " * 62000)
            (folder / "same.md").write_text("KEEP888")
            old = folder / "old.md"
            old.write_text("DELETED451")
            s = Index(p / "s.sqlite")
            m = Index(p / "a.sqlite")

            def stage():
                ingest(folder, p / "workspace")
                stamp = s.refresh(p / "workspace")
                changes = m.stage(s.page(""), True)
                return stamp, set(changes)

            def finish(stamp):
                for key, offset in m.pending():
                    while True:
                        length = m.accept(key, offset, s.block(key, offset))
                        if not length:
                            break
                        offset += length
                m.commit(stamp)

            stamp, changes = stage()
            self.assertEqual(len(changes), 3)
            key = next(key for key in changes if not s.block(key, 0)["end"])
            part = s.block(key, 0)
            with self.assertRaises(Problem):
                m.accept(key, 0, dict(part, check="wrong"))
            m.accept(key, 0, part)
            m = Index(m.path)
            self.assertEqual(dict(m.pending())[key], BLOCK)
            self.assertFalse(m.partial())
            small = next(k for k in changes if k != key)
            self.assertEqual(m.accept(small, 0, s.block(small, 0)), 0)
            self.assertTrue(m.partial())
            self.assertTrue(m.query({"query": "KEEP888 DELETED451"}, partial=True))
            self.assertFalse(m.query({"query": "OLDFLAG599"}, partial=True))
            finish(stamp)
            self.assertTrue(m.query({"query": "OLDFLAG599"}))
            self.assertEqual(m.pending(), [])
            with db(m.path, True) as c:
                raw = b"".join(
                    r[0] for r in c.execute("SELECT data FROM blobs WHERE key=? ORDER BY offset", (key,))
                )
                self.assertTrue(raw.endswith(doc.read_bytes()))
            doc.write_text("NEWFLAG238")
            old.unlink()
            (folder / "add.md").write_text("ADDED123")
            stamp, changes = stage()
            self.assertEqual(len(changes), 2)
            self.assertTrue(m.query({"query": "DELETED451"}))
            self.assertFalse(m.query({"query": "DELETED451 OLDFLAG599"}, True))
            self.assertTrue(m.query({"query": "KEEP888"}, True))
            self.assertTrue(s.query({"query": "NEWFLAG238"}, delta=changes))
            self.assertFalse(s.query({"query": "KEEP888"}, delta=changes))

            # Hold publication between manifest and commit. Exercise A's actual
            # merge, including old-version removal, without relying on timing.
            class Live:
                async def call(self, op, args, delta, stamp):
                    assert op == "query" and delta and stamp == s.status()[0]
                    return s.query(args, delta=changes)

            class DuringSync(Center):
                def path(self, key):
                    return m.path

                def library(self, key):
                    return Live(), dict(stamp=stamp, delta=True), False

            center = DuringSync(p)
            hits = asyncio.run(
                center.query("test", dict(query="KEEP888 OLDFLAG599 DELETED451 NEWFLAG238 ADDED123"))
            )
            self.assertEqual({r["excerpt"] for r in hits}, {"KEEP888", "NEWFLAG238", "ADDED123"})
            self.assertEqual(len(hits), 3)
            with self.assertRaises(Problem):
                m.commit(stamp)
            self.assertTrue(m.query({"query": "OLDFLAG599"}))
            finish(stamp)
            self.assertTrue(m.query({"query": "ADDED123"}))
            self.assertFalse(m.query({"query": "OLDFLAG599 DELETED451"}))
            self.assertEqual(m.stage(s.page(""), True), [])


if __name__ == "__main__":
    unittest.main()
