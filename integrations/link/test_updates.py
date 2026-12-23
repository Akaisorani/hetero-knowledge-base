import base64
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import hub
import updates


class Updates(unittest.TestCase):
    def setUp(self):
        self.key = Ed25519PrivateKey.generate()
        public = self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        self.enterContext(patch.object(updates, "PUBLIC", public))

    def manifest(self, version, name=None):
        item = dict(file=name or updates.FILES["windows"].format(version), bytes=1, sha256="d" * 64)
        payload = json.dumps(dict(schema=1, product="heterokb", version=version, files={"windows": item})).encode()
        return json.dumps(dict(data=base64.b64encode(payload).decode(),
                               signature=base64.b64encode(self.key.sign(payload)).decode())).encode()

    def test_signature_version_and_platform(self):
        self.assertFalse(updates.verify(self.manifest("1.0.0"), "windows")["newer"])
        self.assertFalse(updates.verify(self.manifest(updates.VERSION), "windows")["newer"])
        self.assertGreater(updates.version("1.10.0"), updates.version("1.9.0"))
        tampered = json.loads(self.manifest("9.0.0"))
        tampered["data"] = json.loads(self.manifest("9.0.1"))["data"]
        with self.assertRaises(InvalidSignature):
            updates.verify(json.dumps(tampered), "windows")
        with self.assertRaises(ValueError):
            updates.verify(self.manifest("9.0.0", "../foo.exe"), "windows")

    def test_fallback_and_fixed_source(self):
        with patch.object(updates, "transfer", side_effect=[b"bad", self.manifest("9.0.0")]):
            self.assertEqual(updates.check("windows", "auto")["source"], "github")
        with patch.object(updates, "transfer", return_value=b"bad") as get:
            with self.assertRaises(RuntimeError):
                updates.check("windows", "sas207")
            get.assert_called_once_with("sas207")

    def test_redirect_and_digest(self):
        with patch.object(updates.http.client, "HTTPSConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 302
            response.getheader.return_value = "https://untrusted.example/file"
            with self.assertRaises(ValueError):
                updates.transfer("github")
            connection.assert_called_once()
            response.status = 200
            response.read.side_effect = [b"x", b""]
            item = dict(updates.verify(self.manifest("9.0.0"), "windows"), source="github")
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(RuntimeError):
                    updates.download(item, "github", Path(tmp))
                self.assertEqual(list(Path(tmp).iterdir()), [])

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux directory exchange")
    def test_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            root.mkdir()
            (root / "kb-link").write_bytes(b"old")
            path = root.parent / "release.tgz"
            for bad in (True, False):
                with tarfile.open(path, "w:gz") as archive:
                    for name in ("kb-link", "../outside" if bad else "dsh-heterokb.tgz"):
                        file = tarfile.TarInfo(name)
                        data = b"#!/bin/sh\nexit 0\n"
                        file.mode, file.size = 0o755, len(data)
                        archive.addfile(file, io.BytesIO(data))
                if bad:
                    with self.assertRaises(ValueError):
                        updates.install_linux(root, path, "client")
                    self.assertFalse((root.parent / "outside").exists())
            extra = root / "personal.txt"
            extra.touch()
            with self.assertRaises(ValueError):
                updates.install_linux(root, path, "client")
            extra.unlink()
            backup = updates.install_linux(root, path, "client")
            self.assertEqual((backup / "kb-link").read_bytes(), b"old")
            self.assertTrue((root / "dsh-heterokb.tgz").is_file())


class Versions(unittest.TestCase):
    def test_independent_protocol(self):
        self.assertEqual(hub.compatibility(dict(app_version="1.0.0", api_version=1))["state"], "compatible")
        self.assertEqual(hub.compatibility(dict(api_version=2))["state"], "incompatible")
        self.assertEqual(hub.compatibility({})["state"], "legacy")
        self.assertEqual(hub.compatibility(dict(api_version=True))["state"], "unknown")

    def test_consolidate_by_host(self):
        hosts = {k: dict(host_id="aa", url=url) for k, url in zip("abcd", ["A", "A", "B", "C"])}
        with patch.object(hub, "fetch", side_effect=lambda url, *_: {
            "A": dict(host_id="aa", api_version=2, app_version="2.0.0"),
            "B": dict(host_id="bb")}[url]) as get:
            states = hub.peer_versions(hosts)
            self.assertEqual(get.call_count, 3)
            self.assertEqual(states["a"], states["b"])
            self.assertEqual(states["a"]["state"], "incompatible")
            self.assertEqual(states["c"]["state"], "identity")
            self.assertEqual(states["d"]["state"], "unreachable")
