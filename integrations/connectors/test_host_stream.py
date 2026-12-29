"""Exercise the running connector scheduler with a private IM sender and HKB."""

from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import secrets
import tempfile
import time
import unittest
from unittest.mock import patch

from . import im_outbox
from .host import Host
from .publication import Engine
from .test_stream import ROOM, SOURCE, event


@contextmanager
def running(engine):
    host = Host(engine)
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(host.serve)

        def wait_for(condition):
            end = time.monotonic() + 90
            while time.monotonic() < end:
                if job.done():
                    job.result()
                    raise AssertionError("scheduler stopped unexpectedly")
                row, = host.dispatch({"op": "list"})["instances"]
                if row.get("error") or row.get("listen_error"):
                    raise AssertionError(row.get("error") or row.get("listen_error"))
                if condition(row):
                    return row
                time.sleep(0.1)
            raise AssertionError("scheduler did not make progress")

        try:
            yield host, wait_for
        finally:
            host.stopping = True
            host.wake.set()
            job.result(timeout=90)


@unittest.skipUnless(os.environ.get("HKB_TEST_EXE"), "set HKB_TEST_EXE to a connector-capable CLI")
class HostStreamTest(unittest.TestCase):
    def test_scheduler(self):
        token = secrets.token_hex(24)
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, HKB_IM_TEST=token):
            d = Path(temp)
            engine = Engine(os.environ["HKB_TEST_EXE"], d / "kb", d / "private", test=True)
            source = dict(template="im.push", port=0, senders=[dict(
                id="bot", token_env="HKB_IM_TEST", source=SOURCE, conversations=[ROOM])])
            sender = d / "outbox"

            def messages():
                return engine.call("sql", "--query", "SELECT * FROM knowledge.messages",
                                   "--data-dir", engine.workspace)["rows"]

            with running(engine) as (host, wait_for):
                host.dispatch(dict(op="add", name="chat", config=source))
                url = wait_for(lambda s: s.get("url"))["url"]
                for i in range(3):
                    im_outbox.enqueue(sender, event(str(i)))
                self.assertEqual(3, im_outbox.flush(sender, url, token)["sent"])
                first = wait_for(lambda s: s["published"] == 3 and "generation" in s)
                self.assertEqual(3, len(messages()))
                host.dispatch(dict(op="pause", name="chat"))
                self.assertNotIn("url", host.summary("chat"))
                im_outbox.enqueue(sender, event("1", revision=2, text="updated"))
                self.assertEqual(1, im_outbox.flush(sender, url, token)["pending"])
                host.dispatch(dict(op="resume", name="chat"))
                url = wait_for(lambda s: s.get("url"))["url"]
                self.assertEqual(1, im_outbox.flush(sender, url, token)["sent"])
                second = wait_for(lambda s: s["published"] == 4 and s["generation"] > first["generation"])
                self.assertEqual(first["source_id"], second["source_id"])
                self.assertEqual(2, next(m for m in messages() if m["message_id"] == "1")["revision"])

            with running(engine) as (host, wait_for):
                url = wait_for(lambda s: s.get("url"))["url"]
                im_outbox.enqueue(sender, event("1", revision=3, text=None))
                im_outbox.enqueue(sender, event("1"))
                self.assertEqual(2, im_outbox.flush(sender, url, token)["sent"])
                last = wait_for(lambda s: s["published"] == 5 and s["generation"] > second["generation"])
                self.assertEqual(last["received"], last["published"])
                self.assertEqual({"0", "2"}, {row["message_id"] for row in messages()})
                self.assertEqual("chat", host.dispatch(dict(op="remove", name="chat"))["removed"])
                self.assertEqual([], host.dispatch({"op": "list"})["instances"])
