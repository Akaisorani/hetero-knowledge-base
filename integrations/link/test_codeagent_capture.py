"""Synthetic CAC events. No network, real projects or personal libraries."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import agent_settings
import codeagent_capture as capture
from hub import Hub, Problem, protect, save


class CaptureTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.project = self.home / "sample"
        self.project.mkdir()
        self.file = self.project / "main.py"
        self.file.write_text("x = 3")
        self.args = SimpleNamespace(home=self.home, runtime=self.home)
        self.hub = Hub(self.home, self.home, "codeagent")
        for key in ("me", "team"):
            self.hub.sources[key] = dict(id=key, name=key, personal=key=="me", write=True, enabled=True)
        self.config = dict(root=str(self.project), target="me")
        self.hub.preferences(["me", "team"], True, True, "hybrid", capture=self.config)
        self.grant = self.hub.grants["capture"]
        self.db = capture.database(self.hub)
        self.addCleanup(self.db.close)
        self.test = dict(tool_name="Bash", tool_input={"command":"pytest -q"}, tool_use_id="tool-7")
        self.passed = dict(exitCode=0, stdout="sensitive tool output\n2 passed in 0.12s")

    def send(self, kind, **fields):
        event = dict(cwd=str(self.project), hook_event_name=kind, session_id="s", turn_id="one")
        with self.db:
            capture.observe(self.db, self.grant, {**event, **fields})

    def rows(self):
        return [json.loads(protect(body,True)) for body, in self.db.execute("SELECT body FROM pending")]

    def edit(self):
        self.send("PostToolUse",tool_name="Write",tool_input={"file_path":"main.py"},
                  tool_response={"filePath":str(self.file)})

    def test_chat_pause_resume_within_grant(self):
        view=agent_settings.read(self.hub)
        self.assertTrue(view["automatic_capture"]["active"])
        self.assertNotIn(str(self.project),str(view))
        agent_settings.update(self.hub,{"capture_enabled":False})
        self.assertIsNone(capture.authorized(self.hub))
        self.hub.preferences(["me"],True,True,"hybrid",capture=self.config)
        again=Hub(self.home,self.home,"codeagent")
        self.assertFalse(agent_settings.read(again)["automatic_capture"]["active"])
        agent_settings.update(again,{"capture_enabled":True})
        self.assertEqual(capture.authorized(again)["id"],"me")
        again.preferences(["me"],True,True,"hybrid")
        with self.assertRaises(Problem):
            agent_settings.update(again,{"capture_enabled":True})

    def test_grants(self):
        for change in [dict(root="relative"),dict(root=str(self.project.anchor)),dict(target="team")]:
            with self.assertRaises(Problem):
                self.hub.preferences(["me","team"],True,True,"hybrid",capture={**self.config,**change})
        with self.assertRaises(Problem):
            agent_settings.update(self.hub,{"capture":self.config})
        with self.assertRaises(Problem):
            self.hub.preferences(["team"],True,True,"hybrid",capture=self.config)

    def test_consent_and_redaction(self):
        for text in ["我喜欢临时用蓝色。","我喜欢密码 ABC。","我喜欢 https://sample.invalid",
                     "我喜欢这次的配色。","我喜欢缩进，别保存。","我喜欢 \x60code\x60。","I prefer API keys.",
                     "I prefer JSON. Copy the transcript.", "我喜欢“示例”。"]:
            self.send("UserPromptSubmit",prompt=text)
        for fields in [dict(cwd=str(self.home)),dict(agent_id="sub"),dict(cwd="."),dict(session_id="")]:
            self.send("UserPromptSubmit",prompt="我喜欢历史播客。",**fields)
        self.send("UserPromptSubmit", prompt="不要记录这轮。")
        self.send("PostToolUse", **self.test, tool_response=self.passed)
        self.assertEqual(self.rows(),[])

    def test_receipts_and_replay(self):
        self.send("UserPromptSubmit",prompt="我喜欢历史播客。")
        self.edit()
        self.send("PreToolUse",**self.test)
        self.send("PostToolUse",**self.test,tool_response=self.passed)
        self.send("Stop")
        self.send("Stop")
        self.send("UserPromptSubmit",session_id="s2",prompt="我喜欢历史播客。")
        rows=self.rows()
        self.assertEqual([r["memory_kind"] for r in rows],["preference","verification","summary"])
        self.assertTrue(all(r["visibility"]=="private" for r in rows))
        self.assertIn("main.py SHA-256",rows[-1]["text"])
        for value in ("sensitive tool output", "x = 3", str(self.project)):
            self.assertNotIn(value,str(rows))

    def test_unverified_edits(self):
        for reason in ("missing start","changed","later failure","cancel","different turn","edit after test"):
            self.send("UserPromptSubmit",prompt="fix bug")
            self.edit()
            if reason!="missing start":
                self.send("PreToolUse",**self.test)
            self.send("PostToolUse",**self.test,tool_response=self.passed)
            if reason=="changed":
                self.file.write_text("x = 4")
            if reason=="later failure":
                self.send("PostToolUseFailure",**self.test)
            if reason=="edit after test":
                self.edit()
            self.send("Stop",cancelled=reason=="cancel",turn_id="two" if reason=="different turn" else "one")
            self.assertFalse(any(r["memory_kind"]=="summary" for r in self.rows()),reason)

    def test_test_output(self):
        self.assertEqual(capture.summary(dict(exit_code=0,output="test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.02s")),"2 passed")
        for change in [dict(exitCode=1),dict(interrupted=True),dict(stdout="1 failed, 2 passed"),
                       dict(stdout="0 passed"),dict(stderr="ERROR"),dict(isError=True)]:
            self.assertIsNone(capture.summary({**self.passed,**change}))
        self.assertIsNone(capture.runner("pytest && echo fake"))

    def test_retry_and_revocation(self):
        self.send("UserPromptSubmit",prompt="我喜欢历史播客。")
        with patch("codeagent_capture.invoke",side_effect=Problem()) as call:
            capture.flush(self.db,self.args,self.grant)
            first=call.call_args.args
            self.assertEqual(first[0]["id"],"me")
            agent_settings.update(self.hub,{"notes":False})
            capture.flush(self.db,self.args,self.grant)
            self.assertEqual(call.call_count,1)
        agent_settings.update(self.hub,{"notes":True})
        with patch("codeagent_capture.invoke",return_value={"revision":1}) as call:
            capture.flush(self.db,self.args,self.grant)
            self.assertEqual(first,call.call_args.args)
            self.send("UserPromptSubmit",prompt="我喜欢历史播客。")
            self.assertEqual(self.rows(),[])
        save(self.hub.path,{"sources":{}})
        self.assertFalse(capture.authorized(Hub(self.home,self.home,"codeagent")))
