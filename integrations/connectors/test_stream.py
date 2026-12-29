"""Offline IM connector acceptance. Set HKB_TEST_EXE to include a real HKB workspace."""

import json
import os
from pathlib import Path
import secrets
import statistics
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

if __package__:
    from . import im_outbox, stream
else:
    import im_outbox
    import stream


SOURCE = {"platform": "test", "tenant_id": "example", "account_id": "bot"}
ROOM = {"kind": "group", "id": "team"}
DATE = "2026-12-10T12:34:56Z"


def event(key="msg", revision=1, text="Synthetic orange"):
    payload = dict(message_id=key, revision=revision, occurred_at=DATE)
    if text is None:
        payload["type"] = "message.withdraw"
    else:
        payload.update(type="message.upsert", message=dict(sent_at=DATE, sender={"id": "author"}, text=text))
    return dict(version=1, source=SOURCE, conversation=ROOM, event=payload)


class StreamTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.root = self.path / "index-input"
        self.db = self.path / "state"
        self.sender = self.path / "sender"
        self.token = secrets.token_hex(24)
        env = patch.dict(os.environ, HKB_IM_TEST=self.token)
        env.start()
        self.addCleanup(env.stop)
        self.config = dict(template="im.push", port=0, senders=[
            dict(id="test", token_env="HKB_IM_TEST", source=SOURCE, conversations=[ROOM])])

    def start(self):
        server = stream.listen(self.db, self.config)
        self.addCleanup(server.close)
        self.url = server.url
        self.config["port"] = urlsplit(self.url).port
        return server

    def post(self, payload, code=200, token=None):
        result = im_outbox._post(self.url, token or self.token, stream.inbox.encode(payload))
        self.assertEqual(code, result)

    def stage(self):
        return stream.prepare(self.db, self.root, self.config)

    def test_auth_and_scope(self):
        self.assertIsNone(self.stage())
        with patch.dict(os.environ, {}, clear=True):
            stream.validate(self.config)
            self.assertRaises(ValueError, stream.listen, self.db, self.config)
        sender, = self.config["senders"]
        self.assertRaises(ValueError, stream.validate,
                          dict(self.config, senders=[dict(sender, source=dict(SOURCE, token="forbidden"))]))
        self.start()
        self.post(event(), 401, "wrong")
        self.post(dict(event(), conversation=dict(ROOM, id="not-authorized")), 403)
        self.post(dict(event(), source=dict(SOURCE, account_id="other")), 403)
        self.post(event(revision=-1), 400)
        self.assertEqual(0, stream.status(self.db)["received"])
        self.config["senders"][0]["conversations"] = [dict(ROOM, id="moved")]
        self.assertRaises(ValueError, self.stage)

    def test_replay_and_rebuild(self):
        self.start().close()
        self.start()
        self.post(event())
        self.post(event())
        self.post(event(text="conflict"), 409)
        self.post(event(revision=3, text="edited"))
        self.post(event(revision=2))
        self.assertEqual(2, self.stage())
        # Simulate a crash between writing the files and publishing the index.
        self.assertEqual(0, stream.status(self.db)["published"])
        self.assertEqual(2, self.stage())
        self.post(event(revision=4, text=None))
        stream.commit(self.db, 2)
        self.assertEqual(1, stream.status(self.db)["pending"])
        self.assertRaises(ValueError, stream.commit, self.db, 3)
        self.assertEqual(3, self.stage())
        self.post(event(revision=5), 409)
        self.post(event(revision=3))
        stream.commit(self.db, 3)
        self.assertIsNone(self.stage())
        path, = self.root.glob("*.json")
        self.assertFalse(json.loads(path.read_bytes())["conversations"][0]["messages"])
        path.unlink()
        (self.root / ".im-tmp-crash.tmp").touch()
        self.assertEqual(3, self.stage())
        self.assertTrue(path.exists())
        stream.commit(self.db, 3)

    def test_sender_offline_and_backpressure(self):
        self.config["queue_limit"] = 1
        self.start().close()
        for key in ("first", "first", "second"):
            im_outbox.enqueue(self.sender, event(key))
        report = im_outbox.flush(self.sender, self.url, self.token)
        self.assertEqual((2, "connection"), (report["pending"], report["error"]))
        self.start()
        report = im_outbox.flush(self.sender, self.url, self.token)
        self.assertEqual((1, 1, 503), (report["sent"], report["pending"], report["error"]))
        self.post(event("first"))  # Acknowledgement lost: duplicates still succeed while full.
        stream.commit(self.db, self.stage())
        self.assertEqual(1, im_outbox.flush(self.sender, self.url, self.token)["sent"])
        stream.commit(self.db, self.stage())
        im_outbox.enqueue(self.sender, event("first", text="conflict"))
        im_outbox.enqueue(self.sender, event("third"))
        report = im_outbox.flush(self.sender, self.url, self.token)
        self.assertEqual((1, 1), (report["sent"], report["blocked"]))

    def test_atomic_staging_and_corruption(self):
        self.start()
        for i in range(stream.SEGMENT_SIZE + 1):
            self.post(event(str(i)))
        stream.commit(self.db, self.stage())
        self.post(event("1", revision=2, text="revised"))
        stage = self.path / "candidate"
        stream.prepare(self.db, stage, self.config, previous=self.root)
        self.assertEqual(2, len(list(stage.glob("*.json"))))
        self.assertFalse(any(b"revised" in path.read_bytes() for path in self.root.glob("*.json")))
        unchanged, = self.root.glob("*-1.json")
        unchanged.write_bytes(b"corrupt")
        self.assertRaises(ValueError, stream.prepare, self.db, self.path / "next", self.config,
                          previous=self.root)

    def test_sharding(self):
        self.start()
        timings = []
        for i in range(70):
            started = time.perf_counter()
            self.post(event(str(i), text="X" * 32768))
            timings.append((time.perf_counter() - started) * 1000)
        self.assertEqual(70, self.stage())
        parts = list(self.root.glob("*.json"))
        self.assertGreater(len(parts), 1)
        self.assertGreater(sum(path.stat().st_size for path in parts), stream.inbox.MAX_EXPORT)
        self.assertTrue(all(path.stat().st_size <= stream.inbox.MAX_EXPORT for path in parts))
        prior = [f.read_bytes() for f in parts]
        stream.commit(self.db, 70)
        self.post(event("1", 2, None))
        self.assertEqual(71, self.stage())
        self.assertEqual(1, sum(data != path.read_bytes() for data, path in zip(prior, parts)))
        print(f"IM receive HTTP P95 (70 x 32KiB): {statistics.quantiles(timings, n=20)[-1]:.1f} ms")

    @unittest.skipUnless(os.environ.get("HKB_TEST_EXE"), "set HKB_TEST_EXE to test indexing")
    def test_hkb(self):
        def cli(*args):
            result = subprocess.run([os.environ["HKB_TEST_EXE"], *args, "--data-dir", self.path / "workspace"],
                                    capture_output=True, timeout=120)
            self.assertEqual(0, result.returncode, result.stderr.decode("utf-8", "replace"))
            return json.loads(result.stdout)

        timings = []

        def publish():
            started = time.perf_counter()
            water = self.stage()
            cli("ingest", "--root", self.root, "--embedding", "test")
            stream.commit(self.db, water)
            timings.append((time.perf_counter() - started) * 1000)
            return cli("sql", "--query", "SELECT * FROM knowledge.messages")["rows"]

        server = self.start()
        self.post(event())
        for i in range(stream.SEGMENT_SIZE):
            self.post(event(str(i), text="Synthetic unrelated"))
        messages = publish()
        self.assertEqual(stream.SEGMENT_SIZE + 1, len(messages))
        msg = next(row for row in messages if row["message_id"] == "msg")
        self.assertTrue(cli("search", "orange", "--baseline")["evidence"])
        self.post(event(revision=2, text="Synthetic mango"))
        edited = next(row for row in publish() if row["message_id"] == "msg")
        self.assertEqual(msg["object_id"], edited["object_id"])
        self.assertEqual(2, edited["revision"])
        self.assertEqual("Synthetic mango", cli("evidence", "--object-id", msg["object_id"])["text"])
        self.post(event(revision=3, text=None))
        server.close()
        self.start()
        self.post(event())
        self.assertEqual(stream.SEGMENT_SIZE, len(publish()))
        self.assertEqual("missing", cli("evidence", "--object-id", msg["object_id"])["status"])
        print("IM prepare to publication ms", [round(ms) for ms in timings])

        # Optional load run. Every batch is verified against HKB's published
        # message table before recording the conservative visibility latency.
        batches = int(os.environ.get("HKB_STREAM_BATCHES", "0"))
        if batches:
            receipts, visible = [], []
            timings.clear()
            for batch in range(batches):
                acknowledged = {}
                for offset in range(10):
                    key = f"load-{batch}-{offset}"
                    started = time.perf_counter()
                    self.post(event(key, text=f"Connector benchmark record {key}"))
                    acknowledged[key] = time.perf_counter()
                    receipts.append((acknowledged[key] - started) * 1000)
                current = {item["message_id"] for item in publish()}
                finished = time.perf_counter()
                self.assertTrue(current.issuperset(acknowledged))
                visible.extend((finished - start) * 1000 for start in acknowledged.values())
            for metric, values in (("receive", receipts), ("publication", timings), ("visible", visible)):
                p95 = statistics.quantiles(values, n=20, method="inclusive")[-1] if len(values) > 1 else values[0]
                print(f"IM {metric} P95 ({len(values)} samples): {p95:.1f} ms")


if __name__ == "__main__":
    unittest.main()
