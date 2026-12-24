"""Local negative controls. No external traffic."""
import asyncio
import json
from pathlib import Path
import ssl
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from gateway import Gateway
from join import endpoint
from link import connect, Relay
from setup_link import create


class FederationReconnect(unittest.IsolatedAsyncioTestCase):
    async def test_only_safe_center_reads_retry_a_broken_pipe_once(self):
        import network

        for op in ("list", "query", "traverse", "notes", "original", "manage", "contribute", "withdraw", "drop", "other"):
            with self.subTest(op=op):
                session = AsyncMock()
                session.send.side_effect = [BrokenPipeError(), "ok"]
                msg = dict(path="/v1/federation", method="POST", body=json.dumps(dict(op=op)))
                with patch.dict(network._sessions, {"test": session}):
                    if op in {"list", "query", "traverse", "notes", "original"}:
                        self.assertEqual(await network.exchange("test", msg), "ok")
                        self.assertEqual(session.send.await_count, 2)
                    else:
                        with self.assertRaises(BrokenPipeError):
                            await network.exchange("test", msg)
                        self.assertEqual(session.send.await_count, 1)


    async def test_relay_pacing_never_delays_direct_or_interactive_calls(self):
        from federation import Center, Peer
        with tempfile.TemporaryDirectory() as tmp:
            center = Center(Path(tmp))
            center.relay_rate = 128 * 1024
            peer = Peer(Relay(None))
            peer.call = AsyncMock(return_value="x"*1024)
            with patch("federation.asyncio.sleep", new_callable=AsyncMock) as wait:
                await center.transfer(peer, "blocks")
                self.assertGreater(wait.await_args.args[0], 1024/center.relay_rate)
                peer.pipe = None
                await center.transfer(peer, "manifest")
                await peer.call("query")
                wait.assert_awaited_once()


class LinkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "pair"
        create(self.root, "127.0.0.1", 38763)
        routes = json.loads((self.root / "routes.json").read_text())
        self.sockets = []
        self.server = await asyncio.start_server(Gateway(routes).handle, "127.0.0.1", 0, limit=4096)
        self.port = self.server.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        for sock in self.sockets:
            sock.close()
        self.server.close()
        await self.server.wait_closed()

    async def peer(self, role, **overrides):
        folder = self.root / role
        config = json.loads((folder / "route.json").read_text())
        config.update(port=self.port, **overrides)
        sock = await asyncio.to_thread(connect, config, folder, role == "host")
        self.sockets.append(sock)
        return sock

    async def test_gateway_rejects_wrong_key(self):
        with self.assertRaises((EOFError, ConnectionError)):
            await asyncio.wait_for(self.peer("client", key="ab" * 32), 4)

    async def test_relay_credentials_cannot_impersonate_host(self):
        other = self.root.parent / "other"
        create(other, "127.0.0.1", 38763)
        (self.root / "host/identity.pem").write_bytes((other / "host/identity.pem").read_bytes())
        a, b = await asyncio.gather(self.peer("host"), self.peer("client"), return_exceptions=True)
        self.assertIsInstance(b, ssl.SSLCertVerificationError)
        self.assertIsInstance(a, OSError)

    async def test_large_frame(self):
        a, b = await asyncio.gather(self.peer("host"), self.peer("client"))
        item = {"text": "跨网" * 100000}
        _, result = await asyncio.gather(Relay(a).send(item), Relay(b).recv())
        self.assertEqual(item, result)

    async def test_cancel_idle_relay_releases_worker(self):
        import threading
        a, _ = await asyncio.gather(self.peer("host"), self.peer("client"))
        entered, finished = threading.Event(), threading.Event()

        class IdleRelay(Relay):
            def read(self):
                entered.set()
                try:
                    return super().read()
                finally:
                    finished.set()

        waiting = asyncio.create_task(IdleRelay(a).recv())
        self.assertTrue(await asyncio.to_thread(entered.wait, 2))
        waiting.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiting
        self.assertTrue(await asyncio.to_thread(finished.wait, 2))

    async def test_windows_status_sharing_violation(self):
        from network import publish_status
        import os
        from unittest.mock import patch
        target=self.root/"status.json"
        real=os.replace
        def contend(path,dest):
            if replace.call_count < 3:
                raise PermissionError()
            real(path,dest)
        with patch("network.os.replace",side_effect=contend) as replace:
            self.assertTrue(await publish_status(target,{"online":True}))
        with patch("network.os.replace",side_effect=PermissionError):
            self.assertFalse(await publish_status(target,{"online":False}))
        self.assertEqual(json.loads(target.read_bytes()),{"online":True})
        self.assertTrue(await publish_status(target,{"online":False}))

    def test_invalid_origins(self):
        for url in ("http://example.org", "https://user@site.invalid",
                    "https://site.invalid/file", "https://site.invalid/?token=x"):
            with self.assertRaises(ValueError):
                endpoint(url)


if __name__ == "__main__":
    unittest.main()
