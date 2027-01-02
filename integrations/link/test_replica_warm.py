"""Synthetic replica snapshots, no live profiles or network traffic."""
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from federated_index import Index, add, db, digest
from hub import encode
import replica_engines
import replica_graph
from replica_locks import locked
from replica_warm import Prebuilder, _Job
from test_replica_engines import record


class WarmReplica(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "replica.sqlite"
        self.root = self.path.with_suffix(".engines")
        self.index = Index(self.path)
        self.builder = Prebuilder()
        self.addCleanup(self.builder.close)

    def snapshot(self, stamp):
        with db(self.path) as sql:
            for i in (1, 2):
                oid = "chunk-" + str(i)
                item = dict(record(), object_id=oid)
                item.pop("links")
                if i == 1:
                    item["links"] = [["chunk-2", "CONTAINS", oid, "parser", 1.0]]
                payload = encode([item])
                key = digest(payload)
                if not sql.execute("SELECT 1 FROM files WHERE key=?", (key,)).fetchone():
                    add(sql, key, payload)
                    sql.execute("INSERT INTO files VALUES(?,?,NULL,'',?)", (oid, key, len(payload)))
            self.index.finish(sql, stamp)

    def wait(self):
        with self.builder.changed:
            self.assertTrue(self.builder.changed.wait_for(
                lambda: self.builder.active is None and not self.builder.pending, 15))

    def test_warm_and_reuse_native_vector_and_graph_caches(self):
        self.snapshot("first")
        # All input rows include E5 vectors; no model files are needed.
        with patch.dict(os.environ, HKB_E5_MODEL=str(self.root / "unused")):
            self.builder.schedule(self.path)
            self.wait()
            shard, = (self.root / "e5").glob("*.lance")
            created = shard.stat().st_mtime_ns
            self.assertTrue((self.root / replica_graph.graph_name("first")).exists())
            self.snapshot("next")
            self.builder.schedule(self.path, "next")
            self.wait()
            self.assertFalse((self.root / replica_graph.graph_name("first")).exists())
            self.assertEqual(shard.stat().st_mtime_ns, created)
            with patch.object(replica_engines, "embed", return_value=[1.] + [0.] * 383), \
                    patch.object(replica_engines, "build", side_effect=AssertionError), \
                    patch.object(replica_graph, "build", side_effect=AssertionError):
                hits = self.index.query(dict(query="sample", retrieval_mode="vector"))
                self.assertEqual({h["object_id"] for h in hits}, {"chunk-1", "chunk-2"})
                graph = replica_graph.traverse({"lib":self.path}, [["lib","chunk-1",1]])
                self.assertEqual(graph[0]["object_id"], "chunk-2")

    @patch.dict(os.environ, HKB_E5_MODEL="")
    def test_stale_build_cannot_publish_and_foreground_does_not_queue_behind_build(self):
        self.snapshot("old")
        entered = threading.Event()
        release = threading.Event()
        def block(job, op, path, **kwargs):
            entered.set()
            release.wait(5)
            Path(path).touch()

        with patch.object(_Job, "call", block):
            self.builder.schedule(self.path)
            try:
                self.assertTrue(entered.wait(3))
                with locked(self.path):
                    self.assertTrue(self.builder.active)
                    self.snapshot("new")
            finally:
                release.set()
            self.wait()
        self.assertFalse((self.root / replica_graph.graph_name("old")).exists())
        self.assertFalse(list(self.root.glob(".warm-*")))

    @patch.dict(os.environ, HKB_E5_MODEL="")
    def test_partial_skipped_and_withdrawal_interrupts_publication(self):
        self.snapshot("partial-1")
        self.builder.schedule(self.path)
        self.wait()
        self.assertFalse(self.root.exists())
        self.snapshot("ready")
        entered = threading.Event()
        def built(job, op, path, **kwargs):
            Path(path).touch()
            entered.set()

        with locked(self.path), patch.object(_Job, "call", built):
            self.builder.schedule(self.path, "ready")
            self.assertTrue(entered.wait(3))
            self.builder.cancel(self.path)
        self.assertFalse(list(self.root.iterdir()))
        replica_engines.purge(self.path)
        self.assertFalse(self.root.exists())

    @patch.dict(os.environ, HKB_E5_MODEL="")
    def test_newer_commits_coalesce_while_previous_job_exits(self):
        self.snapshot("first")
        entered = threading.Event()
        release = threading.Event()
        attempts = []
        def build(job, op, path, **kwargs):
            attempts.append(job.stamp)
            if job.stamp == "first":
                entered.set()
                release.wait(5)
            Path(path).touch()

        with patch.object(_Job, "call", build):
            self.builder.schedule(self.path, "first")
            try:
                self.assertTrue(entered.wait(3))
                self.snapshot("second")
                self.builder.schedule(self.path, "second")
                self.snapshot("third")
                self.builder.schedule(self.path, "third")
                self.builder.schedule(self.path, "third")
            finally:
                release.set()
            self.wait()
        self.assertEqual(attempts, ["first", "third"])
        self.assertEqual(list(self.root.iterdir()), [self.root / replica_graph.graph_name("third")])

    @patch.dict(os.environ, HKB_E5_MODEL="unused")
    def test_vector_failure_does_not_prevent_graph_build(self):
        self.snapshot("ready")
        with patch.object(replica_engines, "build", side_effect=RuntimeError), self.assertLogs(level="WARNING"):
            self.builder.schedule(self.path)
            self.wait()
        self.assertTrue((self.root / replica_graph.graph_name("ready")).exists())
