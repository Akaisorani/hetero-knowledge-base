"""Scope control is separate from host grants and credentials."""
import hashlib
import json
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from pathlib import Path

import agent_settings as panel
from client import respond
from hub import Hub, Problem, save
import portable
import settings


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

    def test_refresh_lists_new_shares_without_enrolling_or_extending_search(self):
        hub=self.hub("dsh")
        local=hub.register(dict(action="register",path=str(self.fixture_workspace()),name="Local"))
        for key in ("first", "private"):
            hub.sources[key].update(center=True,host_id=key,personal=False,workspace_id="shared")
        save(hub.path,hub.data)
        shares={"first":[], "private":[]}
        def catalog(src,op):
            self.assertEqual(op,"list")
            return shares[src["host_id"]]
        def child(c):
            return dict(workspace_id="fed-"+c*40,name="Shared "+c,write=False,sync="on",status="synced",updated=1)
        with patch("hub.center_call",side_effect=catalog):
            hub.preferences([local["id"]],True,True,"hybrid")
            def refresh():
                view=settings.configure_request(hub,dict(action="load"))
                self.assertNotIn("fakeSecret",json.dumps(view))
                return {i["id"]:i["enabled"] for i in view["libraries"]}
            self.assertNotIn(child("a")["workspace_id"],refresh())
            shares["first"].append(child("a"))       # Desktop connection
            shares["private"].append(child("b"))     # DSH connection
            a,b=[child(k)["workspace_id"] for k in "ab"]
            listed=refresh()
            self.assertFalse(listed[a] or listed[b])
            self.assertEqual(set(hub.enabled()),{local["id"]})
            self.hub("dsh").preferences([a,b],True,True,"hybrid")
            self.assertEqual(set(self.hub("dsh").enabled()),{a,b})
            shares["first"].append(child("c"))
            view=settings.configure_request(self.hub("dsh"),dict(action="load"))
            self.assertFalse(next(i for i in view["libraries"] if i["id"]==child("c")["workspace_id"])["enabled"])
            self.assertEqual(set(self.hub("dsh").enabled()),{a,b})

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

    def test_codeagent_duplicate_requires_registry_host_and_workspace(self):
        hub=self.hub("codeagent")
        local=hub.register(dict(action="register",path=str(self.fixture_workspace()),name="共享知识库"))
        registry=self.home/"mcp-server/access/devices.sqlite3"
        registry.parent.mkdir(parents=True)
        db=sqlite3.connect(registry)
        self.addCleanup(db.close)
        db.executescript("CREATE TABLE hosts(id INTEGER PRIMARY KEY, identity TEXT); INSERT INTO hosts VALUES(1,'host');"
                         "CREATE TABLE shares(id TEXT, root TEXT);")
        db.execute("INSERT INTO shares VALUES('shared',?)",(local["path"],))
        db.commit()
        hub.sources["first"].update(name="共享知识库",host_id="host",workspace_id="shared",
                                    center=True,server_id="123456789012",write=False)
        hub.sources["second"].update(name="共享知识库",host_id="another",workspace_id="shared")
        child=dict(workspace_id="fed-"+"e"*40,name="Publisher · 默认知识库",write=False,
                   sync="on",status="partial",updated=0)
        with patch("hub.center_call",return_value=[child]):
            hub.preferences([local["id"],"first","second",child["workspace_id"]],True,True,"hybrid")
            view=panel.read(hub)
            rows={r["id"]:r for r in view["libraries"]}
            self.assertEqual(rows["first"]["same_workspace_as"],local["id"])
            self.assertNotIn("same_workspace_as",rows["second"])
            self.assertEqual(rows["first"]["type"],"shared")
            self.assertIn("提供者 Publisher",rows[child["workspace_id"]]["description"])
            self.assertIn("仅部分",rows[child["workspace_id"]]["description"])
            self.assertNotIn("fakeSecret",json.dumps(view))
            self.assertNotIn(local["path"],str(view))
            panel.update(hub,{rows[local["id"]]["setting"]:False})
            active=hub.dispatch(dict(action="libraries"))["libraries"]
            self.assertNotIn(local["id"],[r["id"] for r in active])
            self.assertNotIn("same_workspace_as",next(r for r in active if r["id"]=="first"))
            self.assertIn("first",hub.enabled())

    def test_published_replica_defaults_and_explicit_scopes(self):
        hub=self.hub(None)
        local=hub.register(dict(action="register",path=str(self.fixture_workspace()),name="默认知识库"))
        registry=self.home/"mcp-server/access/devices.sqlite3"
        registry.parent.mkdir(parents=True)
        db=sqlite3.connect(registry)
        self.addCleanup(db.close)
        db.executescript("CREATE TABLE hosts(id INTEGER PRIMARY KEY, identity TEXT); INSERT INTO hosts VALUES(1,'pc');"
                         "CREATE TABLE shares(id TEXT, root TEXT);")
        db.execute("INSERT INTO shares VALUES('shared',?)",(local["path"],))
        db.commit()
        hub.sources["first"].update(host_id="team",workspace_id="shared",center=True)
        hub.sources["second"].update(host_id="team",workspace_id="private:user",center=True,personal=True)
        save(hub.path,hub.data)
        def row(origin):
            raw=json.dumps(["team","user",origin,"shared"],separators=(",",":")).encode()
            return dict(workspace_id="fed-"+hashlib.sha256(raw).hexdigest()[:40],name="synthetic · 默认知识库",
                        sync="on",status="partial",updated=0,write=False)
        mine,other=row("pc"),row("laptop")
        key=mine["workspace_id"]
        def desktop():
            return {l["id"]:l for l in self.hub(None).dispatch(dict(action="libraries"),True)["libraries"]}
        with patch("hub.center_call",return_value=[mine,other]):
            rows=desktop()
            self.assertEqual(rows[key]["same_workspace_as"],local["id"])
            self.assertTrue(rows[local["id"]]["enabled"] and not rows[key]["enabled"])
            self.assertTrue(rows[other["workspace_id"]]["enabled"])
            # A registered, inactive library is not automatically granted to an agent.
            self.assertIn(key,self.hub().enabled())
            self.assertNotIn(local["id"],self.hub().enabled())
            hub.local.write_bytes(Path(hub.data["locals"][local["id"]]["profile"]).read_bytes())
            self.assertTrue(desktop()["local"]["enabled"])
            self.assertNotIn(key,self.hub().enabled())
            setting="library_"+key.replace("-","_")
            panel.update(self.hub(),{setting:True})
            self.assertIn(key,self.hub().enabled())
            self.assertNotIn(key,self.hub("claude").enabled())
            self.hub("dsh").preferences([key],True,False,"hybrid")
            self.assertEqual(set(self.hub("dsh").enabled()),{key})
            self.hub(None).dispatch(dict(action="toggle",library=key,enabled=True),True)
            self.hub(None).dispatch(dict(action="toggle",library="local",enabled=False),True)
            rows=desktop()
            self.assertTrue(rows[key]["enabled"] and not rows["local"]["enabled"])
            self.assertNotIn(key,self.hub("claude").enabled())

    def fixture_workspace(self):
        path=self.home/"test-library"
        path.mkdir()
        (path/".knowledge-workspace").write_bytes(b"hetero-knowledge-base/workspace-v1\n")
        return path

    def test_terminal_retry_gateway_key_and_invalid_selection(self):
        args=SimpleNamespace(home=self.home,runtime=self.home,agent="codeagent",gateway=None)
        events=[Problem("请检查网关"),dict(workspaces=[dict(name="test",write=False,workspace_id="s")]),
                Problem("请检查身份"),dict(recovery_key="")]
        answers=["123456789012","","1","example.invalid:38763","x","3","1","testuser","5"]
        with patch("sys.stdin.isatty",return_value=True),patch("builtins.print"), \
                patch("builtins.input",side_effect=answers),patch("portable.getpass",side_effect=["join","bad","good"]), \
                patch.object(Hub,"dispatch",side_effect=events) as dispatch:
            portable.connect(args)
        data=[call.args[0] for call in dispatch.call_args_list]
        self.assertEqual([e["action"] for e in data],["discover","discover","enroll","enroll"])
        self.assertEqual(data[1]["gateway"],"example.invalid:38763")
        self.assertEqual(data[3],dict(data[2],proof="good"))
        self.assertEqual(data[3]["code"],"join")

    def test_terminal_capture_single_target_retry_and_previous_root(self):
        hub=self.hub("codeagent")
        items=[dict(id="me",name="Me",description="My library",personal=True,write=True)]
        with patch("builtins.print"), patch("builtins.input",side_effect=["y","missing",""]), \
                patch("pathlib.Path.cwd",return_value=self.home):
            capture=settings.terminal_capture(hub,items,["me"])
        self.assertEqual(capture,dict(root=str(self.home.resolve()),target="me"))
        hub.grants["capture"]=capture
        with patch("builtins.print"),patch("builtins.input",side_effect=["",""]):
            self.assertEqual(settings.terminal_capture(hub,items,["me"]),capture)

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
