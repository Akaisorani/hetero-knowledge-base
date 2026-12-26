"""Exercise the remote release switch with isolated, synthetic packages."""
import base64
import hashlib
import json
from pathlib import Path
import runpy
import tempfile
import unittest

switch = runpy.run_path(str(Path(__file__).with_name("switch_update.py")))["switch"]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def desktop(*assets):
    files = {str(i): {"sha256": sha(data), "bytes": len(data)} for i, data in enumerate(assets)}
    payload = json.dumps({"files": files}).encode()
    return json.dumps({"data": base64.b64encode(payload).decode()}).encode()


def android(code, data):
    return json.dumps({"code": code, "sha256": sha(data), "bytes": len(data)}).encode()


class SwitchTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def stage(self, raw):
        (self.root / (sha(raw) + ".json")).write_bytes(raw)
        return sha(raw)

    def test_desktop_only_retires_superseded_files(self):
        for data in (b"old", b"shared", b"new", b"future"):
            (self.root / sha(data)).write_bytes(data)
        apk = self.root / (sha(b"old") + ".apk")
        apk.write_bytes(b"old")
        old, new = desktop(b"old", b"shared"), desktop(b"new", b"shared")
        switch(self.root, "updates.json", "-", self.stage(old))
        switch(self.root, "updates.json", sha(old), self.stage(new))
        self.assertEqual((self.root / "updates.json").read_bytes(), new)
        self.assertFalse((self.root / sha(b"old")).exists())
        for data in (b"shared", b"new", b"future"):
            self.assertEqual((self.root / sha(data)).read_bytes(), data)
        self.assertTrue(apk.exists())

    def test_android_preserves_paused_package(self):
        first = android(1, b"first")
        (self.root / "paused-1.json").write_bytes(first)
        previous = "-"
        for code, data in enumerate((b"first", b"second", b"third"), 1):
            (self.root / (sha(data) + ".part")).write_bytes(data)
            raw = android(code, data)
            switch(self.root, "current.json", previous, self.stage(raw))
            previous = sha(raw)
        self.assertEqual((self.root / "current.json").read_bytes(), android(3, b"third"))
        self.assertEqual({p.read_bytes() for p in self.root.glob("*.apk")}, {b"first", b"third"})

    def test_failure_preserves_live_release(self):
        old = desktop(b"old")
        live = self.root / "updates.json"
        live.write_bytes(old)
        original = self.root / sha(b"old")
        original.write_bytes(b"old")
        staged = self.stage(desktop(b"new"))
        candidate = self.root / sha(b"new")
        candidate.write_bytes(b"new")
        with self.assertRaisesRegex(ValueError, "changed"):
            switch(self.root, live.name, sha(b"stale"), staged)
        candidate.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "Invalid package"):
            switch(self.root, live.name, sha(old), staged)
        (self.root / (staged + ".json")).write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "Invalid staged manifest"):
            switch(self.root, live.name, sha(old), staged)
        self.assertEqual(live.read_bytes(), old)
        self.assertEqual(original.read_bytes(), b"old")
