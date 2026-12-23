"""Validate read-only release selection and resume semantics on an isolated directory."""
import base64
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

from aiohttp.test_utils import AioHTTPTestCase
import server


class Releases(AioHTTPTestCase):
    async def get_application(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.enterContext(patch.object(server, "ROOT", self.root))
        return server.app()

    async def test_desktop_only_publishes_manifest_assets(self):
        digest = "d" * 64
        url = "/desktop/" + digest
        (self.root / digest).write_bytes(b"1234")
        self.assertEqual((await self.client.get(url)).status, 404)
        data = json.dumps(dict(files=dict(linux=dict(sha256=digest)))).encode()
        meta = dict(data=base64.b64encode(data).decode(), signature="example")
        (self.root / "updates.json").write_text(json.dumps(meta))
        self.assertEqual(await (await self.client.get("/desktop/updates.json")).json(), meta)
        self.assertEqual(await (await self.client.get(url)).read(), b"1234")
        self.assertEqual((await self.client.get("/desktop/" + "a" * 64)).status, 404)
        self.assertEqual((await self.client.post(url)).status, 405)
        self.assertEqual((await self.client.get("/desktop/current.json")).status, 404)

    async def test_current_only(self):
        info = "/android/current.json"
        self.assertEqual(await (await self.client.get(info)).json(), {"code": 0})
        sha = "b" * 64
        url = "/android/" + sha + ".apk"
        (self.root / (sha + ".apk")).write_bytes(b"0123456789")
        self.assertEqual((await self.client.get(url)).status, 404)
        meta = {"sha256": sha, "code": 11}
        (self.root / "current.json").write_text(json.dumps(meta))
        self.assertEqual(await (await self.client.get(info)).json(), meta)
        self.assertEqual((await self.client.post(url)).status, 405)
        resume = await self.client.get(url, headers={"Range": "bytes=4-"})
        self.assertEqual(resume.status, 206)
        self.assertEqual(resume.headers["Content-Range"], "bytes 4-9/10")
        self.assertEqual(await resume.read(), b"456789")
        self.assertEqual((await self.client.get(url, headers={"Range": "bytes=11-"})).status, 416)
        self.assertEqual((await self.client.get("/android/identity.pem")).status, 404)
