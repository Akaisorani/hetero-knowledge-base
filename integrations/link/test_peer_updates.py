"""Isolated peers. The signer and simulated releases exist only in these tests."""
import asyncio
import base64
import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from federation import Center
from hub import Problem
import peer_updates as peer
import updates


class PeerUpdates(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.runtime = self.root / "runtime"
        self.runtime.mkdir()
        self.inbox = peer.Inbox(self.root)
        self.key = Ed25519PrivateKey.generate()
        self.kind = updates.linux_kind()
        self.enterContext(patch.object(updates, "PUBLIC", self.key.public_key().public_bytes_raw()))
        self.enterContext(patch.object(updates, "bundle", return_value=(self.runtime, self.kind)))
        self.enterContext(patch.object(sys, "platform", "linux"))
        self.enterContext(patch.object(sys, "argv", [str(self.runtime / "kb-link"), "serve"]))
        self.body = b"data" * (peer.BLOCK // 2) + b"tail"
        self.raw = self.manifest()
        self.sent = []

    def manifest(self, version="9.0.0", kind=None):
        kind = kind or self.kind
        item = dict(file=updates.FILES[kind].format(version), bytes=len(self.body),
                    sha256=hashlib.sha256(self.body).hexdigest())
        payload = json.dumps(dict(schema=1, product="heterokb", version=version, files={kind:item})).encode()
        return json.dumps(dict(data=base64.b64encode(payload).decode(),
                               signature=base64.b64encode(self.key.sign(payload)).decode())).encode()

    def transfer(self, source, item=None, path=None):
        if not path:
            return self.raw
        updates.save_package(io.BytesIO(self.body), item, path)

    def send(self, src, op, args):
        self.assertEqual(op, "peer_update")
        if "offset" in args:
            self.sent.append(args["offset"])
        return self.inbox.receive(args)

    def relay(self, send=None):
        with patch.object(peer, "center_call", send or self.send), patch.object(updates, "transfer", self.transfer):
            return peer.relay_one({"url":"kb://test"}, "github", self.root / "cache", lambda: True)

    def test_grant_and_local_policy(self):
        center = Center(self.root)
        msg = dict(method="POST", headers={"authorization":"Bearer test", "x-heterokb-host":"id"},
                   body=json.dumps(dict(op="peer_update", args={"step":"status"})))
        for scope, expected in (("private:1", 403), ("shared", 200)):
            with patch("federation.grants", return_value=("device", scope, None, "member", False, "id")):
                self.assertEqual(asyncio.run(center.request(msg))["status"], expected)
        self.assertEqual(self.relay(), "disabled")
        self.assertFalse(self.inbox.root.exists())
        self.inbox.configure("check")
        self.assertEqual(self.relay(), "available")
        self.assertEqual(self.sent, [])
        self.assertFalse(self.inbox.package.exists())
        self.inbox.configure("download")
        self.assertEqual(self.relay(), "ready")
        self.assertFalse(self.inbox.pending())
        self.inbox.configure("auto")
        self.assertTrue(self.inbox.pending())
        self.assertFalse(self.inbox.pending())
        self.inbox.configure("off")
        self.assertIsNone(self.inbox.install(automatic=True))
        self.assertFalse(self.inbox.pending())

    def test_resume_after_lost_ack_and_verify_again_on_install(self):
        self.inbox.configure("auto")

        def drop(src, op, args):
            result = self.send(src, op, args)
            if args["step"] == "block":
                raise EOFError
            return result

        with self.assertRaises(EOFError):
            self.relay(drop)
        self.assertEqual(self.inbox.status(self.kind)["received"], peer.BLOCK)
        self.assertFalse(self.inbox.pending())
        self.assertEqual(self.relay(), "ready")
        self.assertEqual(self.sent, [0, peer.BLOCK, peer.BLOCK * 2])
        self.assertTrue(self.inbox.pending())
        self.inbox.package.write_bytes(b"!" + self.body[1:])
        with patch.object(updates, "install_linux") as install, self.assertRaises(Problem):
            self.inbox.install(automatic=True)
        install.assert_not_called()
        self.assertFalse(self.inbox.pending())

    def test_invalid_or_stale_manifest(self):
        self.inbox.configure("auto")
        with patch.object(self, "key", Ed25519PrivateKey.generate()):
            wrong_signer = self.manifest()
        for bad in (b"{}", self.manifest(kind="windows"), self.raw[:-4], wrong_signer):
            with self.assertRaises(Problem):
                self.inbox.receive(dict(step="manifest", raw=base64.b64encode(bad).decode()))
        self.raw = self.manifest("1.0.0")
        self.assertEqual(self.relay(), "current")
        self.raw = self.manifest()
        self.assertEqual(self.relay(), "ready")
        with patch.object(updates, "VERSION", "9.0.0"):
            self.assertFalse(self.inbox.pending())
        self.body = b"older"
        self.raw = self.manifest("8.0.0")
        with self.assertRaises(Problem):
            self.relay()

    def test_wrong_bytes_discarded(self):
        self.inbox.configure("auto")

        def corrupt(src, op, args):
            if args.get("offset") == 0:
                args["data"] = base64.b64encode(b"!" * peer.BLOCK).decode()
            return self.send(src, op, args)

        with self.assertRaises(Problem):
            self.relay(corrupt)
        self.assertFalse(self.inbox.part.exists())
        self.assertFalse(self.inbox.pending())
        self.assertEqual(self.relay(), "ready")

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux directory exchange")
    def test_real_switch_and_previous_version(self):
        (self.runtime / "kb-link").write_text("previous")
        (self.runtime / "SHA256SUMS").write_text("0  ./kb-link\n")
        files = {"kb-link":b"#!/bin/sh\necho HKB Link 9.0.0\n",
                 "kb":b"#!/bin/sh\necho kb 9.0.0\n", "dsh-heterokb.tgz":b""}
        files["SHA256SUMS"] = "".join(hashlib.sha256(data).hexdigest()+"  ./"+name+"\n"
                                       for name, data in files.items()).encode()
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as bundle:
            for name, data in files.items():
                entry = tarfile.TarInfo(name)
                entry.mode, entry.size = 0o755, len(data)
                bundle.addfile(entry, io.BytesIO(data))
        self.body = buffer.getvalue()
        self.raw = self.manifest()
        self.inbox.configure("auto")
        self.assertEqual(self.relay(), "ready")
        self.assertTrue(self.inbox.pending())
        # A package with a valid signature but mismatched executable versions
        # must leave the previous installation usable and avoid a restart loop.
        self.inbox.manifest.write_bytes(self.manifest("9.0.1"))
        with self.assertRaises(ValueError):
            self.inbox.install(automatic=True)
        self.assertEqual((self.runtime / "kb-link").read_text(), "previous")
        self.assertFalse(self.inbox.pending())
        self.assertEqual(self.inbox.status(self.kind)["state"], "install_failed")
        self.inbox.manifest.write_bytes(self.raw)
        self.inbox.configure("auto")
        self.assertTrue(self.inbox.pending())
        previous = self.inbox.install(automatic=True)
        self.assertEqual((previous / "kb-link").read_text(), "previous")
        self.assertEqual((self.runtime / "kb-link").read_bytes(), files["kb-link"])
        self.assertFalse(self.inbox.pending())
