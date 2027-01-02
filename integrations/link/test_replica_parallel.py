"""Concurrency controls for foreground replica reads, without a live profile."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from federated_index import Index, add, db, digest
from federation import Center
from hub import encode
import link
import native
import network
from replica_locks import locked
from test_replica_engines import record


class ParallelReads(unittest.TestCase):
    def test_same_query_shares_encoding_only_for_same_model_and_short_window(self):
        gate = threading.Barrier(4, timeout=5)
        def read(_):
            gate.wait()
            return native.query_vector("e5", "sample query", "model-a")

        with patch.dict(native._vectors, {}, clear=True), patch("native.call", return_value=[1.]) as embed, \
                patch("native.time.monotonic", return_value=10) as clock, ThreadPoolExecutor(4) as pool:
            self.assertEqual(list(pool.map(read, range(4))), [[1.]] * 4)
            self.assertEqual(embed.call_count, 1)
            self.assertNotIn("sample query", repr(native._vectors))
            native.query_vector("e5", "sample query", "model-b")
            native.query_vector("e5", "unrelated", "model-a")
            clock.return_value = 21
            native.query_vector("e5", "sample query", "model-a")
            self.assertEqual(embed.call_count, 4)
            embed.side_effect = RuntimeError()
            with self.assertRaises(RuntimeError):
                native.query_vector("e5", "retry", "model-a")
            embed.side_effect = None
            self.assertEqual(native.query_vector("e5", "retry", "model-a"), [1.])

    def test_busy_default_executor_does_not_queue_foreground_reads(self):
        async def race():
            loop = asyncio.get_running_loop()
            loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
            gate = threading.Event()
            started = asyncio.Event()

            def slow_export():
                loop.call_soon_threadsafe(started.set)
                gate.wait(10)

            with link.read_pool():
                busy = asyncio.create_task(link.offload(slow_export))
                try:
                    await asyncio.wait_for(started.wait(), 3)
                    result = await asyncio.wait_for(link.interactive(lambda: "found"), 3)
                    self.assertEqual(result, "found")
                    self.assertFalse(busy.done())
                finally:
                    gate.set()
                    await busy
        asyncio.run(race())

    def test_independent_lance_queries_overlap_and_do_not_mix_results(self):
        barrier = threading.Barrier(2, timeout=8)
        def embed(*_):
            barrier.wait()
            return [1.] + [0.] * 383

        with tempfile.TemporaryDirectory() as root:
            indexes = {}
            for label in ("left", "right"):
                idx = indexes[label] = Index(Path(root) / (label + ".sqlite"))
                payload = encode([dict(record(), object_id=label, links=[])])
                key = digest(payload)
                with db(idx.path) as sql:
                    add(sql, key, payload)
                    sql.execute("INSERT INTO files VALUES(?,?,NULL,'',?)", (label,key,len(payload)))
                    idx.finish(sql, "g1")

            def search(label):
                hits = indexes[label].query(dict(query="sample", retrieval_mode="vector"))
                return [h["object_id"] for h in hits]

            with patch("replica_engines.embed", side_effect=embed), ThreadPoolExecutor(2) as pool:
                order = ["left", "right"] * 4
                self.assertEqual(list(pool.map(search, order)), [[label] for label in order])

    def test_graph_worker_pinned_and_released_after_exception(self):
        barrier = threading.Barrier(2, timeout=5)
        def read(_):
            with native.foreground():
                first = native.call("open_graphs")
                barrier.wait()
                with native.foreground():
                    self.assertIs(first, native.call("adjacent"))
                self.assertIs(first, native.call("close_graphs"))
                return first

        with patch.object(native.Worker, "call", lambda self, op: self), ThreadPoolExecutor(2) as pool:
            with self.assertRaises(ValueError), native.foreground():
                raise ValueError()
            self.assertEqual(len(set(pool.map(read, range(2)))), 2)
            self.assertNotIn(native.call("export"), native._readers)

    def test_opposite_graph_orders_and_cancelled_publication(self):
        with tempfile.TemporaryDirectory() as root, ThreadPoolExecutor(2) as pool:
            a, b = Path(root)/"a", Path(root)/"b"
            stop = threading.Event()
            def visit(paths):
                with locked(*paths, cancel=stop):
                    with locked(*paths):
                        return True
            with locked(b):
                waiting = pool.submit(visit, [a,b])
                stop.set()
                with self.assertRaises(InterruptedError):
                    waiting.result(2)
            stop.clear()
            self.assertEqual(list(pool.map(visit, [[b,a],[a,b]])), [True,True])

    def test_start_only_schedules_existing_enabled_replicas(self):
        with tempfile.TemporaryDirectory() as root, patch("replica_warm.Prebuilder") as builder:
            center = Center(Path(root))
            keys = ["fed-" + digit * 40 for digit in "abc"]
            with db(center.registry) as sql:
                for key, mode in zip(keys, ("on", "off", "on")):
                    sql.execute("INSERT INTO libraries VALUES(?,?,?,?,?,?)",
                                (key,"device",key,"team",mode,0))
            for key in keys[:2]:
                Index(center.path(key))
            network.start_prebuilder(center)
            builder.return_value.schedule.assert_called_once_with(center.path(keys[0]))
            center.purge(keys[0])
            builder.return_value.cancel.assert_called_once_with(center.path(keys[0]))
