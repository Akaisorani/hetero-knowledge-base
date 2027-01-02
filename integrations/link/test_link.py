"""Local negative controls. No external traffic."""
import asyncio
import json
from pathlib import Path
import ssl
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from gateway import Gateway
from join import endpoint
from link import Client, reconnect, connect, Relay, Pipe, Direct, negotiate, transport, control, serve_host
from setup_link import create


class FederationReconnect(unittest.IsolatedAsyncioTestCase):
    async def test_slow_reads_overlap_without_mixing_frames_or_parallelizing_writes(self):
        import network
        url = "kb://localhost:38763/test"
        gate = asyncio.Event()
        full = asyncio.Event()
        pipes = []
        class Tunnel:
            def __init__(self):
                self.sock = Mock()
                self.pending = None
                pipes.append(self)
            async def send(self, message):
                assert self.pending is None
                self.pending = message
                if len(pipes) == 4:
                    full.set()
            async def recv(self):
                await gate.wait()
                response, self.pending = self.pending, None
                return self, response

        def call(op, i):
            msg = dict(path="/v1/federation", method="POST", body=json.dumps(dict(op=op, id=i)))
            return asyncio.create_task(network.exchange(url, msg))

        with patch.dict(network._sessions, {}, clear=True), patch.dict(network._read_slots, {}, clear=True), \
                patch("network.offload", new=AsyncMock()), patch("network.negotiate", side_effect=lambda *_: Tunnel()):
            reads = [call("query", i) for i in range(8)]
            try:
                await asyncio.wait_for(full.wait(), 3)
                write = call("contribute", 8)
                await asyncio.sleep(0)
                self.assertFalse(write.done())
            finally:
                gate.set()
            results = await asyncio.gather(*reads, write)
            self.assertEqual(len(pipes), 4)
            self.assertEqual([json.loads(m["body"])["id"] for _,m in results], list(range(9)))
            self.assertIs(results[-1][0], network._sessions[url].pipe)
            self.assertIs((await call("query", 9))[0], network._sessions[url].pipe)
            for session in network._sessions.values():
                await session.close()

    async def test_only_clean_frame_boundary_is_normal(self):
        for data, exit_code, error in (
            (b"", 0, None), (b"", 1, ConnectionResetError),
            (b"\x00", 0, asyncio.IncompleteReadError),
            (b"\0\0\0\x04", 0, asyncio.IncompleteReadError),
            (b"\0\0\0\x04ab", 0, asyncio.IncompleteReadError),
        ):
            with self.subTest(data=data, exit_code=exit_code), patch("builtins.print") as log:
                proc = Mock(stdout=asyncio.StreamReader(), wait=AsyncMock(return_value=exit_code))
                proc.stdout.feed_data(data)
                proc.stdout.feed_eof()
                if error:
                    with self.assertRaises(error):
                        await serve_host(Direct(proc), 0)
                    log.assert_not_called()
                else:
                    await serve_host(Direct(proc), 0)
                    log.assert_called_once_with("INFO session closed", "Direct", flush=True)
        sock = Mock()
        sock.recv.side_effect = [b"\0\0\0\x04", b""]
        with self.assertRaises(asyncio.IncompleteReadError):
            await serve_host(Relay(sock), 0)

    async def test_idle_session_closes_without_next_request(self):
        import network
        client = network.Session("kb://localhost:38763/test")
        client.IDLE = .05
        pipe = AsyncMock(spec=Relay)
        pipe.sock = Mock()
        pipe.recv.return_value = "pong"
        with patch("network.offload", new=AsyncMock()), patch("network.negotiate", return_value=pipe) as negotiate:
            for _ in range(2):
                self.assertEqual(await client.send("ping"), "pong")
            self.assertEqual(negotiate.await_count, 1)
            await asyncio.sleep(.15)
            self.assertIsNone(client.pipe)
            pipe.sock.close.assert_called_once()
            await client.send("ping")
            self.assertEqual(negotiate.await_count, 2)
            await client.close()

    async def test_fast_reenable_replaces_waiting_offer(self):
        import federation
        from types import SimpleNamespace

        # No poll sees the disabled state. The previous offer never receives EOF.
        hub = SimpleNamespace(data={"provide": {"host": "device"}},
                              sources={"device": {"host_id": "host"}})
        events = []
        yield_now = asyncio.sleep

        async def offer(home, host, src):
            label = src.get("offer_session", "legacy")
            events.append(("start", label))
            try:
                await asyncio.Future()
            finally:
                events.append(("stop", label))

        polls = 0

        async def poll(_):
            nonlocal polls
            await yield_now(0)
            polls += 1
            if polls == 1:
                hub.sources["device"]["offer_session"] = "new"
            if polls >= 4:
                raise asyncio.CancelledError

        with patch.object(federation, "Hub", return_value=hub), \
             patch.object(federation, "offer", offer), patch.object(asyncio, "sleep", poll):
            with self.assertRaises(asyncio.CancelledError):
                await federation.maintain(Path("."))
        self.assertEqual(events, [("start", "legacy"), ("stop", "legacy"),
                                  ("start", "new"), ("stop", "new")])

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

    @unittest.skipUnless(transport().is_file(), "build kb-transport for local WebRTC")
    async def test_direct_and_relay(self):
        from network import options
        for relay_only in (False, True):
            a, b = await asyncio.gather(self.peer("host"), self.peer("client"))
            opts = options()
            opts.relay_only = relay_only
            left, right = await asyncio.wait_for(asyncio.gather(
                negotiate(Relay(a), opts, True), negotiate(Relay(b), options(), False)
            ), 15)
            try:
                self.assertIsInstance(left, Relay if relay_only else Direct)
                self.assertIsInstance(right, type(left))
                item = {"text": "跨网" * 100000}
                _, response = await asyncio.gather(left.send(item), right.recv())
                self.assertEqual(item, response)
                await right.send({"ok": True})
                self.assertEqual(await left.recv(), {"ok": True})
            finally:
                if not relay_only:
                    await asyncio.gather(left.close(), right.close())

    @unittest.skipUnless(transport().is_file(), "build kb-transport for local proxy")
    async def test_control_and_loopback(self):
        from network import options
        cfg = json.loads((self.root/"host/route.json").read_bytes())
        cfg.update(gateway="127.0.0.1", port=self.port, automatic=False)
        opts = options(self.root / "host")
        controller = asyncio.create_task(control(cfg, opts))
        proxy = await Pipe.start("proxy")
        async def reply(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}")
            await writer.drain()
            writer.close()
        async def request(port, path, extra=""):
            rd, wr = await asyncio.open_connection("127.0.0.1", port)
            wr.write(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n{extra}\r\n".encode())
            await wr.drain()
            data=await asyncio.wait_for(rd.read(), 5)
            wr.close()
            return data
        try:
            await proxy.send({"port":0})
            port=(await proxy.recv())["port"]
            self.assertIn(b" 403 ",await request(port,"/mcp","Origin: http://example.invalid\r\n"))
            self.assertIn(b" 404 ",await request(port,"/other"))
            async with await asyncio.start_server(reply, "127.0.0.1", 0) as http:
                opts.port = http.sockets[0].getsockname()[1]
                for _ in range(40):
                    if cfg.get("online"):
                        break
                    await asyncio.sleep(.05)
                self.assertTrue(cfg.get("online"))
                folder = self.root / "client"
                config = json.loads((folder / "route.json").read_bytes())
                config.update(gateway="127.0.0.1", port=self.port)
                client = Client()
                tasks = [asyncio.create_task(client.proxy(proxy)),
                         asyncio.create_task(reconnect(client, config, options(folder)))]
                try:
                    for _ in range(100):
                        if client.tunnel is not None:
                            break
                        await asyncio.sleep(.05)
                    self.assertIsInstance(client.tunnel, Direct)
                    for _ in range(2):
                        self.assertTrue((await request(port, "/mcp")).endswith(b"{}"))
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            controller.cancel()
            await asyncio.gather(controller,return_exceptions=True)
            await proxy.close()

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
