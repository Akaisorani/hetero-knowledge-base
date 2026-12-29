"""Package admission and sandbox handoff regression checks. No live network."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from . import handoff, im_adapters
from .publication import load


class Packages(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.packages = Path(__file__).parent / "packages"

    def test_sandbox_output(self):
        for bot in ("qq", "wechat"):
            dest = self.root / bot
            handoff.export_task(bot + " 实时聊天", dest, "push")
            with ZipFile(self.packages / (bot + ".zip")) as z:
                raw = z.read("im.json")
            with (
                patch.object(handoff, "_command", return_value=["codex"]),
                patch.object(handoff.subprocess, "run") as run,
            ):
                run.return_value.returncode = 0
                run.return_value.stdout = raw
                delivery = handoff.invoke_agent(dest)
            (pkg,) = delivery["packages"]
            receipt = im_adapters.install(self.root, dest / pkg["name"], pkg["sha256"])
            self.assertEqual(receipt["provider"], bot)
            cfg = receipt["config"]
            with self.assertRaises(ValueError):
                im_adapters.resolve(self.root, cfg)
            sender = cfg["senders"][0]
            sender["source"]["account_id"] = "test-bot"
            sender["conversations"][0]["id"] = "peer"
            self.assertEqual(im_adapters.resolve(self.root, cfg)["provider"], bot)
            sender["token_env"] = "KB_LLM_API_KEY"
            with self.assertRaises(ValueError):
                im_adapters.resolve(self.root, cfg)
            (self.root / ".adapters" / (pkg["sha256"] + ".zip")).write_bytes(b"corrupt")
            with self.assertRaisesRegex(ValueError, "changed"):
                im_adapters.resolve(self.root, cfg)

    def test_routing_confusion(self):
        with ZipFile(self.packages / "qq.zip") as z:
            doc = json.loads(z.read("im.json"))
        doc["routes"][0]["room"] = "author.member_openid"
        path = self.root / "bad.zip"
        with ZipFile(path, "w") as z:
            z.writestr("im.json", json.dumps(doc))
        with self.assertRaisesRegex(ValueError, "mapping"):
            im_adapters.install(self.root, path)

    def test_wechat_failed_page_keeps_cursor(self):
        info = im_adapters.install(self.root, self.packages / "wechat.zip")
        cfg = info["config"]
        sender = cfg["senders"][0]
        sender["source"]["account_id"] = "test"
        sender["conversations"][0]["id"] = "peer"
        mapper = im_adapters.Receiver(cfg, im_adapters.resolve(self.root, cfg))
        state = self.root / "ilink.json"
        state.write_text('{"cursor":"prior"}', encoding="utf8")
        with patch.object(
            im_adapters.WeChat,
            "poll",
            return_value={
                "ret": 0,
                "get_updates_buf": "later",
                "msgs": [
                    {
                        "message_type": 1,
                        "from_user_id": "peer",
                        "item_list": [{"type": 1, "text_item": {"text": "missing ID"}}],
                    }
                ],
            },
        ):
            listener = im_adapters.WeChat(self.root, cfg, mapper, "synthetic")
            try:
                import time

                for _ in range(100):
                    if listener.error:
                        break
                    time.sleep(0.02)
                self.assertIn("poll failed", listener.error)
                self.assertEqual(load(state)["cursor"], "prior")
            finally:
                listener.close()
