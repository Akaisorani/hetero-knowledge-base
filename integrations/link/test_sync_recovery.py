"""Isolated sync failures, concurrent indexing, and offline replica relocation."""
import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import federated_index
from federated_index import BLOCK, Index, db, digest
from federation import Center
from hub import Problem, encode
import replica_store
from sync_status import TransferIssue
from test_federated_index import KB, ingest


class Sender:
    def __init__(self, index, library):
        self.index = index
        self.failed = False
        self.withdrawn = set()
        self.live = {library: {}}
        self.requests = []
        self.legacy = False

    async def call(self, action, **params):
        if action == "manifest":
            return self.index.page(params["after"])
        if action == "delta":
            return True
        assert action == "blocks"
        files = params["files"]
        self.requests.append(files[0])
        if self.legacy:
            try:
                return [self.index.block(k, off) for k, off in files]
            except (OSError, Problem) as exc:
                raise TransferIssue("remote") from exc
        return self.index.blocks(files)


@unittest.skipUnless(KB.exists(), "requires HKB_RUNTIME")
class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()
        self.origin = Index(self.root / "export.sqlite")
        self.home = self.root / "profile"
        self.home.mkdir()
        self.center = Center(self.home)
        self.lib = "fed-" + "f" * 40
        with db(self.center.registry) as c:
            c.execute("INSERT INTO libraries VALUES(?,?,?,?,?,?)",
                      (self.lib, "member", "sid", "team", "on", 0))
        self.sender = Sender(self.origin, self.lib)

    def snapshot(self, version, bodies):
        items = {}
        for name, content in bodies.items():
            file = self.inputs / name
            file.write_bytes(content)
            payload = encode([dict(object_id=name, file_name=name, kind="chunk", file_version=version,
                                   excerpt=content[:10].decode(), page=None, start_line=None, end_line=None)])
            sha = digest(content)
            items[digest(sha.encode()+payload)] = (name, str(file), sha, payload)
        with patch("federated_index.export", return_value=items.values()), \
                patch("federated_index.fingerprint", return_value=str(version)):
            self.origin.refresh(self.inputs)
        return sorted(items.items())

    def transfer(self):
        ref = dict(stamp=self.origin.status()[0], sid="sid")
        with patch.object(self.center, "library"):
            asyncio.run(self.center.sync(self.sender, self.lib, ref, "alice · design"))
        return self.center.progress.get(self.lib)

    def test_changed_original_does_not_block_other_files_or_lose_resume(self):
        files = {"one":b"FIRST1", "two":b"SECOND2", "three":b"THIRD3"}
        rows = self.snapshot(1, files)
        bad_key, (name, path, _, _) = rows[1]
        Path(path).write_bytes(b"changed since scan")
        with self.assertLogs(level="WARNING") as log:
            first = self.transfer()
            self.assertEqual((first["done"], first["total"], first["blocked"]), (2, 3, 1))
            self.assertIn("原件已变化", first["error"])
            self.assertIn(name, first["error"])
            self.assertIn("alice · design", log.output[0])
            self.assertNotIn(str(self.inputs), log.output[0])
            idx = Index(self.center.path(self.lib))
            self.assertFalse(idx.status()[0])
            self.assertTrue(idx.partial())
            before = len(self.sender.requests)
            self.transfer()
            self.assertEqual(len(self.sender.requests), before)
            with patch("time.time", return_value=first["retry_at"] + 1):
                second = self.transfer()
            self.assertEqual(second["retry_at"] - first["retry_at"], 11)
        self.assertEqual(len(log.output), 1)
        Path(path).write_bytes(files[name])
        self.sender.requests.clear()
        with patch("time.time", return_value=second["retry_at"] + 1):
            complete = self.transfer()
        self.assertEqual(self.sender.requests, [(bad_key, 0)])
        self.assertEqual(complete["stage"], "完成")
        self.assertNotIn("error", complete)
        self.assertEqual(idx.status()[0], "1")
        self.assertEqual(complete["received"], first["received"] + len(files[name]) + len(rows[1][1][3]))

    def test_failed_packet_checksum_isolated_and_retried(self):
        rows = self.snapshot(1, {"one":b"FIRST1", "two":b"SECOND2", "three":b"THIRD3"})
        bad = rows[1][0]
        blocks = self.origin.blocks

        def damaged(files):
            packets = blocks(files)
            for (key, _), packet in zip(files, packets):
                if key == bad:
                    packet["check"] = "0" * 64
            return packets

        with patch.object(self.origin, "blocks", side_effect=damaged), self.assertLogs(level="WARNING"):
            info = self.transfer()
        self.assertEqual(info["stage"], "校验写入")
        self.assertFalse(Index(self.center.path(self.lib)).status()[0])
        self.assertIn("摘要不匹配", info["error"])
        self.assertEqual((info["done"], info["blocked"]), (2, 1))
        self.sender.requests.clear()
        with patch("time.time", return_value=info["retry_at"] + 1):
            self.assertEqual(self.transfer()["stage"], "完成")
        self.assertEqual(self.sender.requests, [(bad, 0)])

    def test_old_source_batch_rejection_keeps_good_incremental_changes_searchable(self):
        self.snapshot(1, {"one":b"OLD1", "two":b"OLD2", "three":b"OLD3"})
        self.transfer()
        items = self.snapshot(2, {"one":b"NEW1", "two":b"NEW2", "three":b"NEW3"})
        _, (_, path, _, _) = items[1]
        Path(path).unlink()
        self.sender.legacy = True
        with self.assertLogs(level="WARNING"):
            info = self.transfer()
        self.assertEqual(info["done"], 2)
        idx = Index(self.center.path(self.lib))
        self.assertTrue(idx.status()[0].startswith("partial-"))
        for i in (0, 2):
            self.assertTrue(idx.query(dict(object_id=items[i][1][0], file_version=2)))
        self.assertTrue(idx.query(dict(object_id=items[1][1][0], file_version=1)))
        self.snapshot(3, {"one":b"NEW1", "two":b"NEW2", "three":b"NEW3"})
        self.assertEqual(self.transfer()["stage"], "完成")
        self.assertEqual(idx.status()[0], "3")

    def test_index_advance_during_export_and_withdrawal(self):
        work = self.root / "library"
        (self.inputs / "file.md").write_text("STEADY")
        ingest(self.inputs, work)
        export = federated_index.export

        def advance(root, scopes):
            yield from export(root, scopes)
            (self.inputs / "later.md").write_text("LATER")
            ingest(self.inputs, root)

        with patch("federated_index.export", advance):
            stamp = self.origin.refresh(work)
        self.assertEqual(self.transfer()["stage"], "完成")
        self.assertTrue(self.origin.query(dict(query="STEADY")))
        self.assertNotEqual(stamp, self.origin.refresh(work))
        self.assertTrue(self.origin.query(dict(query="LATER")))

        def withdraw(root, scopes):
            scopes[root] = {"old"} if not called else set()
            called.append(True)
            return str(len(called))

        called = []
        before = self.origin.status()
        with patch("federated_index.fingerprint", withdraw), self.assertRaises(Problem):
            self.origin.refresh(work)
        self.assertEqual(before, self.origin.status())

    def test_move_including_resume_engines_and_rollback(self):
        files = {"a":b"small", "b":b"large" + b" " * (2 * BLOCK)}
        self.snapshot(1, files)
        db_path = self.center.path(self.lib)
        idx = Index(db_path)
        idx.stage(self.origin.page(""), True)
        for _, key in self.origin.page(""):
            idx.accept(key, 0, self.origin.block(key, 0))
        pending = idx.pending()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0][1], BLOCK)
        cache = db_path.with_suffix(".engines") / "cache"
        cache.mkdir(parents=True)
        (cache / "part").write_bytes(b"vector")
        destination = self.root / "all-replicas"
        with replica_store.guard(self.home):
            with self.assertRaises(Problem), replica_store.guard(self.home, True):
                self.fail("exclusive migration entered during service")
        with replica_store.guard(self.home, True):
            with patch("replica_store.copy_verified", side_effect=OSError("injected copy failure")), \
                    self.assertRaises(OSError):
                replica_store.migrate(self.center, destination)
            self.assertTrue(db_path.exists())
            self.assertEqual(list(destination.iterdir()), [])
            self.assertEqual(Center(self.home).path(self.lib), db_path)
            other = destination / "unrelated"
            other.write_text("keep")
            with self.assertRaises(Problem):
                replica_store.migrate(self.center, destination)
            self.assertEqual(other.read_text(), "keep")
            other.unlink()
            result = replica_store.migrate(self.center, destination)
        self.assertEqual(result["moved"], 1)
        self.assertFalse(result["cleanup_pending"])
        self.assertFalse(db_path.exists())
        self.assertFalse(cache.exists())
        self.center = Center(self.home)
        new_path = self.center.path(self.lib)
        self.assertEqual(new_path.parent, destination)
        self.assertEqual((new_path.with_suffix(".engines") / "cache/part").read_bytes(), b"vector")
        self.assertEqual(Index(new_path).pending(), pending)
        self.assertEqual(self.transfer()["stage"], "完成")
        self.assertEqual(self.sender.requests[0], pending[0])
        with replica_store.guard(self.home, True):
            replica_store.migrate(self.center, self.center.root.resolve())
        self.assertEqual(Center(self.home).path(self.lib), db_path)
        self.assertEqual(Index(db_path).status()[0], "1")
        self.assertTrue(self.origin.path.exists())
