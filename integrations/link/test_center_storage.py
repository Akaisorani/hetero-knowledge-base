"""Synthetic originals only. No network or workstation credentials."""

import base64
import os
import sqlite3
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from center_storage import (
    Archive,
    configure,
    DEFAULT,
    inventory,
    maintain,
    read_original,
    SECRET,
)
from federated_index import BLOCK, db, digest, Index
from federation import Center
from hub import encode, Problem, save


class Objects:
    def __init__(self):
        self.data = {}

    def put(self, raw):
        key = digest(raw)
        self.data[key] = raw
        return key

    def get(self, key):
        return self.data[key]


class Storage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.center = Center(self.home)
        self.lib = "fed-" + "7" * 40
        with db(self.center.registry) as c:
            c.execute(
                "INSERT INTO libraries VALUES(?,?,?,?,?,?)",
                (self.lib, "member", "lib", "demo", "on", 0),
            )
        self.idx = Index(self.center.path(self.lib))
        self.ref = dict(object_id="object-10", file_version=1)
        self.content = b"isolated" * 810000
        body = encode(
            [dict(self.ref, kind="chunk", file_name="input", excerpt="localneedle")]
        )
        sha = digest(self.content)
        self.key = digest(sha.encode() + body)
        self.idx.stage([("file", self.key)], True)
        blob = body + self.content
        for pos in range(0, len(blob), BLOCK):
            raw = blob[pos : pos + BLOCK]
            self.idx.accept(
                self.key,
                pos,
                dict(
                    data=base64.b64encode(raw).decode(),
                    check=digest(raw),
                    end=pos + len(raw) == len(blob),
                    size=len(body),
                    sha=sha,
                ),
            )
        self.idx.commit("v1")
        save(self.home / SECRET, dict(secret=os.urandom(32).hex()))
        configure(self.home, dict(DEFAULT, capacity_mib=6, cache_mib=1))
        self.store = Objects()
        self.archive = Archive(self.home, self.store)

    def read(self, offset=0):
        result = read_original(
            self.home, self.idx.path, dict(self.ref, offset=offset), self.archive
        )
        self.assertEqual(result["sha256"], digest(self.content))
        self.assertEqual(
            base64.b64decode(result["data"]), self.content[offset : offset + BLOCK]
        )
        return result

    def test_center_pause_persists_until_withdrawal(self):
        with patch("federation.control") as control:
            with self.assertRaises(Problem):
                self.center.pause_replica(self.lib, "yes")
            with self.assertRaises(Problem):
                self.center.pause_replica("private:member", True)
            self.center.pause_replica(self.lib, True)
            control.assert_called_once_with(self.home, "active", device="member")
        reopened = Center(self.home)
        self.assertTrue(reopened.paused(self.lib))
        self.read()
        reopened.drop("member")
        self.assertFalse(reopened.paused(self.lib))

    def test_cold_read_and_stale_evidence(self):
        self.read()
        maintain(self.center, self.archive)
        self.assertEqual(inventory(self.center)[0]["cold"], 1)
        with db(self.idx.path, True) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM blobs").fetchone()[0], 0)
        self.assertTrue(all(b"isolated" not in obj for obj in self.store.data.values()))
        self.read(16 * BLOCK - 512)
        self.assertTrue(self.read(len(self.content) - 3)["end"])
        self.store.data.clear()
        self.read(len(self.content) - 3)
        self.assertGreater(self.archive.cache.hits, 0)
        with self.assertRaises(KeyError):
            self.read()
        self.assertTrue(self.idx.query(dict(query="localneedle")))
        self.assertFalse(self.idx.stage([("file", self.key)], True))
        self.idx.commit("v2")
        self.idx.stage([], True)
        self.idx.commit("v3")
        self.assertEqual(inventory(self.center)[0]["history"], 1)
        with self.assertRaises(Problem):
            self.read(1)

    def test_admin_recovery_is_verified_and_exclusive(self):
        from center_storage import recover

        maintain(self.center, self.archive)
        self.idx.stage([], True)
        self.idx.commit("removed")
        args = self.home, self.idx.path, self.key, self.home, self.archive
        restored = recover(*args)
        self.assertEqual(
            (self.home / (restored + ".original")).read_bytes(), self.content
        )
        with self.assertRaises(FileExistsError):
            recover(*args)

    def test_error_keeps_hot_and_local_only_works(self):
        self.store.get = lambda key: b"damaged"
        with self.assertRaises(Problem):
            maintain(self.center, self.archive)
        self.read()
        self.assertEqual(inventory(self.center)[0]["cold"], 0)
        configure(self.home, dict(DEFAULT, enabled=False))
        maintain(self.center, self.archive)
        (self.home / SECRET).unlink()
        maintain(self.center)
        self.read()
        with self.assertRaises(Problem):
            configure(self.home, dict(DEFAULT, high=50, low=60))

    def test_withdraw_in_flight_does_not_recreate_replica(self):
        original_get = self.store.get

        def withdraw(key):
            self.center.drop("member")
            return original_get(key)

        self.store.get = withdraw
        with self.assertRaises(sqlite3.OperationalError):
            maintain(self.center, self.archive)
        self.assertFalse(self.idx.path.exists())


if __name__ == "__main__":
    unittest.main()
