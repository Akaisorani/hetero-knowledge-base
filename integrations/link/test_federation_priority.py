"""Two in-memory transport endpoints, with real source worker threads."""

import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, Mock, patch

from federation import Center, Origin, Peer, serve_offer
from federated_index import db
from hub import Problem
from sync_status import TransferIssue


class Endpoint:
    def __init__(self, incoming, outgoing):
        self.recv = incoming.get
        self.send = outgoing.put


class Priority(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.up, self.down = asyncio.Queue(), asyncio.Queue()
        self.peer = Peer(Endpoint(self.down, self.up), yield_sync=True)
        self.origin = Mock()
        self.server = asyncio.create_task(serve_offer(self.origin, Endpoint(self.up, self.down)))
        self.entered = threading.Event()
        self.release = threading.Event()

    async def asyncTearDown(self):
        self.release.set()
        self.server.cancel()
        await asyncio.gather(self.server, return_exceptions=True)

    async def test_reads_pass_blocked_sync_but_writes_wait(self):
        def dispatch(job):
            if job["op"] == slow:
                self.entered.set()
                assert self.release.wait(5)
            return job["op"]

        self.origin.handle.side_effect = dispatch
        for slow in ("list", "blocks"):
            self.release.clear()
            self.entered.clear()
            self.origin.handle.reset_mock()
            sync = asyncio.create_task(self.peer.call(slow, sid="A"))
            self.assertTrue(await asyncio.to_thread(self.entered.wait, 2))
            write = asyncio.create_task(self.peer.call("contribute", sid="A"))
            for op in ("query", "notes"):
                self.assertEqual(await asyncio.wait_for(self.peer.call(op, sid="A"), 2), op)
            self.assertFalse(sync.done())
            self.assertFalse(write.done())
            self.release.set()
            self.assertEqual(await sync, slow)
            self.assertEqual(await write, "contribute")
            self.assertEqual([c.args[0]["op"] for c in self.origin.handle.call_args_list],
                             [slow, "query", "notes", "contribute"])

    async def test_cancelled_read_drains_its_own_result(self):
        def dispatch(job):
            if job["op"] == "query":
                self.entered.set()
                assert self.release.wait(5)
            return job["op"]

        self.origin.handle.side_effect = dispatch
        task = asyncio.create_task(self.peer.call("query", sid="A"))
        self.assertTrue(await asyncio.to_thread(self.entered.wait, 2))
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.release.set()
        self.assertEqual(await asyncio.wait_for(self.peer.call("list"), 2), "list")
        self.assertFalse(self.peer.failed)

    async def test_revocation_during_read_discards_result(self):
        def dispatch(job):
            self.entered.set()
            assert self.release.wait(5)
            return ["stale"]

        self.origin.handle.side_effect = dispatch
        task = asyncio.create_task(self.peer.call("query", sid="A"))
        self.assertTrue(await asyncio.to_thread(self.entered.wait, 2))
        self.peer.withdrawn.add("A")
        self.release.set()
        with self.assertRaises(Problem):
            await task
        with self.assertRaises(Problem):
            await self.peer.call("notes", sid="A")
        self.origin.handle.assert_called_once()

    async def test_legacy_and_mismatched_tags(self):
        self.peer.yield_sync = False
        self.origin.handle.return_value = "ok"
        self.assertEqual(await self.peer.call("list"), "ok")
        self.origin.handle.assert_called_once_with({"op": "list"})
        self.peer.yield_sync = True
        self.origin.handle.side_effect = TransferIssue("missing", "sample")
        with self.assertRaises(TransferIssue) as error:
            await self.peer.call("blocks", sid="A")
        self.assertEqual(error.exception.code, "missing")
        await self.down.put(dict(sync_id=444, result="wrong"))
        with self.assertRaises(Problem):
            await self.peer.call("list")
        self.assertTrue(self.peer.failed)

    async def test_mid_pass_pause_resumes_full_live_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            center = Center(Path(tmp))
            key = "fed-" + "a"*40
            self.peer.live[key] = {"sid": "A", "stamp": "v2", "delta": True}
            with patch.object(center, "receive", new=AsyncMock(return_value=None)):
                await center.sync(self.peer, key, dict(self.peer.live[key]))
            self.assertNotIn("delta", self.peer.live[key])

    async def test_list_preserves_in_flight_delta_until_handover(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".knowledge-workspace").write_bytes(b"hetero-knowledge-base/workspace-v1\n")
            origin = Origin(root, "host")
            origin.delta = {"A": {"one"}, "old": {"stale"}}
            origin.indexes["A"] = Mock()
            origin.offered = lambda: {"A": ("shared", root, {})}
            def refresh(_):
                self.assertEqual(origin.delta["A"], {"one"})
                return "v2"
            origin.indexes["A"].refresh.side_effect = refresh
            with patch("federation.state", return_value=root / "devices.sqlite"):
                with db(root / "devices.sqlite") as c:
                    c.execute("CREATE TABLE hosts AS SELECT 'host' AS identity")
                origin.handle(dict(op="list"))
            self.assertEqual(origin.delta, {})
