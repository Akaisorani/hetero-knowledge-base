"""End-to-end JSON synchronization with the real HKB engine and scheduler."""

from concurrent.futures import ThreadPoolExecutor
import http.server
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest

from integrations.connectors.host import Host
from integrations.connectors.publication import Engine
from integrations.connectors.test_templates import Origin


ROOT = Path(__file__).resolve().parents[2]
KB = Path(
    os.environ.get(
        "HKB_TEST_KB", ROOT / ("target/debug/kb.exe" if os.name == "nt" else "target/debug/kb")
    )
)


@unittest.skipUnless(KB.exists(), "build kb-cli or set HKB_TEST_KB")
class HostTemplateTests(unittest.TestCase):
    def test_scheduler(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            http.server.ThreadingHTTPServer(("127.0.0.1", 0), Origin) as origin,
        ):
            origin.requests = []
            origin.fixtures = {
                "/api": {
                    "items": [{"id": "article", "text": "MarigoldHill report."}],
                    "next": "?p=2",
                },
                "/api?p=2": {
                    "items": [{"id": "old", "text": "BluebellCorner street."}],
                    "next": None,
                },
            }
            thread = threading.Thread(target=origin.serve_forever, daemon=True)
            thread.start()
            try:
                engine = Engine(KB, Path(tmp) / "knowledge", Path(tmp) / "home", test=True)
                self.exercise(Host(engine), origin)
            finally:
                origin.shutdown()
                thread.join()

    def exercise(self, host, origin):
        def action(op, **args):
            return host.dispatch(dict(op=op, name="articles", **args))

        def matches(q):
            report = host.engine.call(
                "search", q, "--baseline", "--data-dir", host.engine.workspace
            )
            return any(q in hit["excerpt"] for hit in report["evidence"])

        endpoint = f"http://127.0.0.1:{origin.server_port}/api"
        plan = action("plan", description=f"每 3 分钟同步 JSON {endpoint}", local=True)
        self.assertEqual(plan["planner"], "local")
        cfg = dict(plan["config"], authoritative=True)
        preview = action("preview", config=cfg)
        self.assertEqual(len(preview["sample"]), 2)
        self.assertFalse(host.engine.workspace.exists())
        action("add", config=cfg)
        first = action("run")
        self.assertTrue(matches("MarigoldHill") and matches("BluebellCorner"))
        noop = action("run")
        self.assertFalse(noop["changed"])
        self.assertEqual(noop["generation"], first["generation"])
        paused = action("pause")
        self.assertFalse(paused["enabled"])
        before = len(origin.requests)
        with self.assertRaisesRegex(ValueError, "paused"):
            action("run")
        origin.fixtures["/api"] = {
            "items": [
                {"id": "article", "text": "RedTulipLane report."},
                {"id": "new", "text": "ChestnutYard station."},
            ],
            "next": None,
        }
        with ThreadPoolExecutor(max_workers=1) as worker:
            scheduler = worker.submit(host.serve)
            try:
                time.sleep(1.1)
                self.assertFalse(scheduler.done())
                self.assertEqual(len(origin.requests), before)
                action("resume")
                deadline = time.monotonic() + 120
                while time.monotonic() < deadline:
                    status = action("list")["instances"][0]
                    self.assertFalse(status.get("error"), status)
                    if status["generation"] > first["generation"] and status.get("last_success"):
                        break
                    time.sleep(0.1)
                else:
                    self.fail("scheduler did not publish a new generation")
            finally:
                host.stopping = True
                host.wake.set()
                scheduler.result(timeout=120)
        self.assertEqual(status["next_run"] - status["last_success"], 180)
        self.assertTrue(matches("RedTulipLane") and matches("ChestnutYard"))
        self.assertFalse(matches("MarigoldHill") or matches("BluebellCorner"))
        self.assertEqual(status["source_id"], first["source_id"])
        self.assertEqual(status["objects"], 2)
        origin.fixtures["/api"] = {"items": [{"id": "new", "text": "PineView station."}]}
        self.assertEqual(action("rebuild")["source_id"], first["source_id"])
        self.assertTrue(matches("PineView"))
        self.assertFalse(matches("ChestnutYard"))
        action("remove")
        self.assertEqual(action("list")["instances"], [])


if __name__ == "__main__":
    unittest.main()
