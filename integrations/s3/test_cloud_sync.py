"""Desktop publishing protocol tests with no network or account credentials."""

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "link"))
try:
    import cloud_sync as sync
finally:
    sys.path.pop(0)


class PublishTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)
        self.root = self.data / "docs"
        self.root.mkdir()
        (self.root / ".knowledge-workspace").touch()
        with sqlite3.connect(self.root / "catalog.db") as db:
            db.executescript("""
                CREATE TABLE knowledge_state(key TEXT, value TEXT);
                INSERT INTO knowledge_state VALUES ('active_generation', '1');
                CREATE TABLE sources(source_id TEXT,kind TEXT,enabled INTEGER);
                INSERT INTO sources VALUES('a','filesystem',1);
            """)
        db.close()
        self.job = sync.Sync(self.data, None, None)
        identity, stamp = sync.workspace_state(self.root)
        self.item = dict(
            path=str(self.root),
            identity=identity,
            stamp=stamp,
            auto=True,
            prefix="library",
            server="123",
            base="first",
        )
        self.job.links["space"] = self.item
        self.remote = dict(
            spaces=[dict(id="space", prefix="library", snapshot="first")]
        )
        self.job.publish = Mock(
            return_value=dict(
                snapshot="second", uploaded=1, changed_shards=1, unchanged_shards=2
            )
        )

    def change(self):
        db = sqlite3.connect(self.root / "catalog.db")
        with db:
            db.execute("UPDATE knowledge_state SET value='2'")
        db.close()

    @patch.object(sync, "Manager")
    def test_idle_pause_replacement_and_conflict_do_not_upload(self, manager):
        self.assertFalse(self.job.tick()["changed"])
        self.change()
        self.item.update(auto=False)
        self.assertFalse(self.job.tick()["enabled"])
        manager.assert_not_called()
        self.item.update(auto=True)
        self.remote["spaces"][0]["snapshot"] = "other"
        manager.return_value.call.return_value = self.remote
        self.assertRaises(ValueError, self.job.update, "space", self.item)
        self.item["identity"] = []
        self.assertRaises(ValueError, self.job.update, "space", self.item)
        self.job.publish.assert_not_called()
        manager.return_value.call.assert_called_once_with("list")

    @patch.object(sync, "Manager")
    def test_lost_ack_after_restart_no_second_upload(self, manager):
        self.change()
        manager.return_value.call.side_effect = [self.remote, TimeoutError()]
        self.assertEqual(self.job.tick()["changed"], ["space"])
        worker = sync.Sync(self.data, None, None)
        item = worker.links["space"]
        self.assertEqual(item["pending"]["snapshot"], "second")
        self.remote["spaces"][0]["snapshot"] = "second"
        manager.return_value.call.side_effect = [self.remote]
        with patch.object(worker, "publish") as upload:
            self.assertTrue(worker.update("space", item))
            self.assertEqual(item["base"], "second")
            self.assertFalse(item["error"])
            self.assertFalse(worker.tick()["changed"])
            upload.assert_not_called()

    def test_prefix_and_previous_block_reuse(self):
        prefix = sync.prefix_for("研发 / 文档", "abc")
        self.assertEqual(prefix, "hkb-libraries/研发-文档-abc")
        client = Mock()
        store = sync.Publisher(
            SimpleNamespace(
                oss_region="cn-beijing", bucket="test", index_cache=None, prefix=prefix
            ),
            client,
        )
        data = b"unchanged"
        sha = sync.digest(data)
        with patch.object(
            sync.Bucket,
            "manifest",
            return_value={"indexes": {"catalog": {"parts": [sha]}}},
        ):
            store.manifest("base")
        self.assertEqual(store.put(data), sha)
        client.put_object.assert_not_called()
        store.put(b"changed")
        store.put(b"changed")
        client.put_object.assert_called_once()
        client.head_object.assert_not_called()
