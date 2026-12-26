"""Scope control is separate from host grants and credentials."""
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

import agent_settings as panel
from client import respond
from hub import Hub, Problem, save


class AgentSettings(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home=Path(tmp.name)
        hub=self.hub()
        for ident in ["first","second","private"]:
            hub.sources[ident]=dict(id=ident,name=ident,token="fakeSecret",username="synthetic",
                enabled=ident!="private",agent_only="dsh" if ident=="private" else None)
        save(hub.path,hub.data)

    def hub(self,agent="codex"):
        return Hub(self.home,self.home,agent)

    def test_federated_child_can_be_selected_alone(self):
        hub=self.hub()
        hub.sources["first"].update(center=True,host_id="team",personal=False)
        save(hub.path,hub.data)
        child="fed-"+"a"*40
        item=dict(workspace_id=child,name="Shared",write=False,sync="on",status="synced",updated=1,
                  profile="not-a-local-profile",bridge="not-an-executable",token="not-a-credential")
        with patch("hub.center_call",return_value=[item]):
            hub.preferences([child],True,True,"hybrid")
            group=self.hub().enabled()
            self.assertEqual(list(group),[child])
            self.assertNotIn("profile",group[child])
            self.assertNotIn("bridge",group[child])
            self.assertEqual(group[child]["token"],"fakeSecret")
            panel.update(self.hub(),{"library_"+child.replace("-","_"):False})
            self.assertEqual(self.hub().enabled(),{})

    def test_default_and_isolation(self):
        hub=self.hub()
        view=panel.read(hub)
        self.assertTrue(view["values"]["notes"] and view["values"]["recall"])
        self.assertNotIn("fakeSecret",json.dumps(view))
        self.assertNotIn("library_private",view["values"])
        panel.update(hub,dict(library_first=False,mode="lexical",notes=False))
        self.assertEqual(set(self.hub().enabled()),{"second"})
        self.assertTrue(self.hub("claude").allow_notes)
        self.assertFalse(self.hub().allow_notes)
        self.assertIn("first",self.hub("claude").enabled())
        panel.update(self.hub(),dict(library_first=True,notes=True))
        self.assertIn("first",self.hub().enabled())
        self.assertTrue(self.hub().allow_notes)

    def test_agent_cannot_override_user(self):
        self.hub().preferences(["first"],False,False,"hybrid",5)
        for value in [dict(notes=True),dict(recall=True),dict(library_second=True),
                      dict(limit=True),dict(limit=30),dict(code="fake"),dict(action="enroll")]:
            with self.assertRaises(Problem):
                panel.update(self.hub(),value)
        self.assertEqual(set(self.hub().enabled()),{"first"})
        self.assertFalse(self.hub().allow_notes)

    def test_codeagent_grants_and_filters_are_separate(self):
        cac=self.hub("codeagent")
        self.assertNotIn("private",cac.enabled())
        cac.preferences(["second"],False,False,"lexical")
        self.assertEqual(set(self.hub("codeagent").enabled()),{"second"})
        with self.assertRaises(Problem):
            panel.update(self.hub("codeagent"),{"library_first":True})
        panel.update(self.hub("codeagent"),{"library_second":False})
        self.assertEqual(self.hub("codeagent").enabled(),{})
        self.assertEqual(set(self.hub("dsh").enabled()),{"first","second","private"})
        self.assertEqual(set(self.hub("codex").enabled()),{"first","second"})
        self.assertTrue(self.hub("dsh").allow_notes)
        self.assertFalse(self.hub("codeagent").allow_notes)

    def test_codeagent_headless_settings(self):
        import settings
        with patch("sys.platform","linux"), patch("sys.argv",["/opt/cac plugin/linux/kb-link"]), \
                patch.dict("os.environ", {"DISPLAY":"","WAYLAND_DISPLAY":""}):
            result=settings.launch(self.hub("codeagent"))
        self.assertFalse(result["opened"])
        self.assertIn(" -I ",result["command"])
        self.assertTrue(result["command"].endswith("configure --terminal --agent codeagent"))

    def test_panel(self):
        init=respond(self.hub(),dict(method="initialize",params={}))
        self.assertEqual(init["capabilities"]["extensions"],panel.EXTENSION)
        view=respond(self.hub(),dict(method="resources/read",params=dict(uri=panel.URI)))
        self.assertIn("ui/initialize",view["contents"][0]["text"])
        tools=respond(self.hub(),dict(method="tools/list"))["tools"]
        meta=next(t for t in tools if t["name"]=="knowledge_settings")["_meta"]
        self.assertEqual(meta["openai/ui"]["entrypoints"],[dict(type="global"),dict(type="thread")])
        self.assertNotIn("openai/settings",respond(self.hub("claude"),dict(method="initialize",params={}))["capabilities"].get("extensions",{}))
