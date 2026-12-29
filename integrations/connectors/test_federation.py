"""Offline verification of on-demand federation, independent of a live wiki."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

if __package__:
    from . import federation as fed
else:
    import federation as fed


class Wiki(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, data=None, status=200, **extra):
        body = b"" if data is None else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for k, v in extra.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except ConnectionError:
            pass

    def do_GET(self):
        path = urlsplit(self.path)
        q = parse_qs(path.query)
        self.server.calls.append((path.path, q))
        if path.path == "/w/api.php":
            if q.get("list") == ["search"]:
                return self.send(dict(query=dict(search=[
                    dict(pageid=14, timestamp="t1", snippet="<span>产能</span> &amp; 现状")
                ])))
            revision = dict(revid=914, timestamp="t1", slots={"main": {"content": "完整页面"}})
            return self.send(dict(query=dict(pages=[dict(
                ns=0, pageid=14, title="周报", fullurl=self.server.base + "/wiki/A",
                revisions=[revision])])))
        if path.path == "/slow/search":
            time.sleep(1.5)
            return self.send([])
        if path.path == "/too-big/search":
            return self.send(["X" * (2 * 1024 * 1024)])
        if path.path == "/redirect/search":
            return self.send(None, 302, Location=self.server.base + "/should-not-call")
        if path.path == "/bad/search":
            return self.send(dict(results=[dict(id=1, scope="finance", text="INELIGIBLE")]))
        if self.headers.get("Authorization") != "Bearer alice":
            return self.send({"error": "do not print response failure details"}, 403)
        if q.get("scope") != ["研发"]:
            return self.send(None, 403)
        doc = dict(id="release 3", scope="研发", title="版本", revision=self.server.revision,
                   url="/wiki/3", excerpt="周五演练", private="OFF_LIMITS")
        if path.path == "/api/search":
            return self.send(dict(results=[doc, doc, dict(doc, id="4", url="javascript:alert(1)")]))
        if path.path == "/api/pages/release%203":
            return self.send(dict(doc, text="完整周五演练计划"))
        return self.send(None, 404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((body["method"], body["params"]))
        if body["method"] == "initialize":
            init = dict(protocolVersion="2025-06-18", capabilities={"tools": {}})
            return self.send(dict(jsonrpc="2.0", id=body["id"], result=init),
                             **{"Mcp-Session-Id": "session"})
        if (self.headers.get("Mcp-Session-Id") != "session"
                or self.headers.get("MCP-Protocol-Version") != "2025-06-18"):
            return self.send(None, 403)
        if body["method"] == "notifications/initialized":
            return self.send(None, 202)
        doc = dict(id="X", title="订货", revision=7, text="采购条款")
        name = body["params"]["name"]
        if name == "read":
            return self.send(dict(jsonrpc="2.0", id=body["id"], result={
                "content": [{"type": "text", "text": json.dumps(doc)}]
            }))
        message = dict(jsonrpc="2.0", id=body["id"], result=dict(structuredContent={"items": [doc]}))
        if self.path == "/error":
            message["result"]["isError"] = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b': ping\r\n\r\ndata: {"method":"notifications/progress"}\r\n\r\n')
        self.wfile.write(b"data: " + json.dumps(message).encode() + b"\r\n\r\n")


class Online(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Wiki)
        cls.server.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.server.calls = []
        self.server.revision = "A"
        self.source = dict(template="wiki.rest", scope="研发", endpoint=self.server.base + "/api",
                           token_env="HKB_WIKI_FIXTURE")
        self.selected = {"研发": self.source}
        self.tokens = {"研发": "alice"}

    def test_identity_and_reauthorization(self):
        with patch.dict(os.environ, HKB_WIKI_FIXTURE="alice"):
            anonymous = fed.search(self.selected, "演练", tokens={})
            self.assertTrue(anonymous["partial"])
            self.assertEqual([], self.server.calls)
            results = fed.search(self.selected, "演练")
        self.assertFalse(results["partial"])
        self.assertEqual(len(results["evidence"]), 2)
        self.assertIsNone(results["evidence"][1]["locator"])
        self.assertNotIn("OFF_LIMITS", str(results))
        citation = results["evidence"][0]["citation"]
        self.assertEqual(fed.read({}, citation)["status"], "denied")
        other = fed.search(self.selected, "演练", tokens={"研发": "bob"})
        self.assertEqual(other["evidence"], [])
        self.assertEqual(other["sources"][0]["status"], "denied")
        self.assertNotIn("failure details", str(other))
        denied = fed.read(self.selected, citation, tokens={"研发": "bob"})
        self.assertEqual({"status": "denied"}, denied)
        first = fed.read(self.selected, citation, tokens=self.tokens)
        self.assertEqual(first["status"], "current")
        self.assertEqual(first["text"], "完整周五演练计划")
        self.server.revision = "B"
        newer = fed.read(self.selected, citation, tokens=self.tokens)
        self.assertEqual(newer["status"], "changed")
        self.server.revision = None
        self.assertEqual(fed.read(self.selected, citation, tokens=self.tokens)["status"], "current_only")
        self.source["scope"] = "other"
        self.assertEqual(fed.read(self.selected, citation, tokens=self.tokens)["status"], "source_changed")

    def test_fusion_timeout_scope_and_output_bounds(self):
        sources = {**self.selected}
        for name in ("slow", "too-big", "redirect", "bad"):
            sources[name] = dict(self.source, endpoint=self.server.base + "/" + name,
                                 timeout_ms=100 if name == "slow" else 2000)
        start = time.monotonic()
        def local():
            time.sleep(.2)
            return {"evidence": [{"object_id": "local-A", "excerpt": "LOCAL_SECRET"},
                                 {"object_id": "local-B", "score": 999}]}

        result = fed.search(sources, "部署", local=local, tokens=dict.fromkeys(sources, "alice"))
        self.assertLess(time.monotonic() - start, 1.3)
        self.assertTrue(result["partial"])
        self.assertEqual([s["status"] for s in result["sources"]],
                         ["ok", "ok", "timeout", "oversized", "redirect", "denied"])
        self.assertNotIn("INELIGIBLE", str(result))
        self.assertEqual([e["object_id"] for e in result["evidence"]], ["local-A", "release 3", "local-B", "4"])
        self.assertNotIn("LOCAL_SECRET", str(self.server.calls))
        self.assertNotIn("should-not-call", str(self.server.calls))
        self.assertIn(("/api/search", {"q": ["部署"], "limit": ["10"], "scope": ["研发"]}), self.server.calls)

    def test_mcp(self):
        cfg = {"m": dict(template="wiki.mcp", endpoint=self.server.base + "/mcp")}
        result = fed.search(cfg, "采购")
        self.assertFalse(result["partial"])
        self.assertEqual(self.server.calls[2], ("tools/call", dict(
            name="search", arguments={"query": "采购", "limit": 10})))
        doc = fed.read(cfg, result["evidence"][0]["citation"])
        self.assertEqual(doc["text"], "采购条款")
        self.assertEqual(doc["status"], "current")
        self.assertEqual(self.server.calls[-1], ("tools/call", dict(name="read", arguments={"id": "X"})))
        cfg["m"]["endpoint"] = self.server.base + "/error"
        self.assertEqual(fed.search(cfg, "采购")["sources"][0]["status"], "tool_error")

    def test_mediawiki(self):
        sources = {"mw": dict(template="wiki.mediawiki", endpoint=self.server.base + "/w/api.php")}
        result = fed.search(sources, "产能")
        self.assertFalse(result["partial"])
        hit = result["evidence"][0]
        self.assertEqual(hit["excerpt"], "产能 & 现状")
        self.assertEqual(hit["revision"], "914")
        self.assertEqual(fed.read(sources, hit["citation"])["text"], "完整页面")

    def test_policy(self):
        for bad in (dict(endpoint="http://wiki.intranet"), dict(endpoint="https://user:pwd@host/"),
                    dict(endpoint="https://wiki.com/api?key=123"), dict(token_env="KB_LLM_API_KEY"),
                    dict(template="wiki.mcp", search_tool="write"), dict(share=True),
                    dict(timeout_ms=0), dict(retention="index"), dict(token="user")):
            with self.assertRaises(ValueError):
                fed.validate({**self.source, **bad})


NATIVE_EXE = os.environ.get("HKB_FEDERATION_TEST_KB") or os.environ.get("HKB_TEST_EXE")


@unittest.skipUnless(NATIVE_EXE, "set HKB_TEST_EXE for native roundtrip")
class NativeMcp(unittest.TestCase):
    def test_hkb_server(self):
        kb = str(Path(NATIVE_EXE).resolve(strict=True))

        def invoke(*args, payload=None):
            return subprocess.run([kb, *map(str, args)], input=payload, text=True, encoding="utf8",
                                  check=True, capture_output=True, timeout=45).stdout

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state, workspace, inputs = root / "remote", root / "knowledge", root / "inputs"
            inputs.mkdir()
            (inputs / "agenda.md").write_text("VAPOR13842 approved. Meet tomorrow.", encoding="utf8")
            source = json.loads(invoke("ingest", "--root", inputs, "--data-dir", workspace,
                                       "--embedding", "test"))["source_id"]
            profile = root / "profile.json"
            profile.write_text(json.dumps(dict(version=1, workspace_id="wiki-test", scope_id="test",
                              principal_id="device", data_dir=str(workspace), kb_path=kb,
                              native_grants=[dict(source_id=source, whole_source=True)],
                              allow_excerpts=True)), encoding="utf8")
            invitation = json.loads(invoke("remote", "invite", "--state", state, "--profile", profile))
            with subprocess.Popen([kb, "remote", "serve", "--state", str(state), "--listen", "127.0.0.1:0"],
                                  text=True, stderr=subprocess.PIPE) as process:
                try:
                    address = process.stderr.readline().strip().split()[-1]
                    self.assertTrue(address.startswith("127.0.0.1:"))
                    base = "http://" + address
                    credential = root / "device"
                    receipt = json.loads(invoke("remote", "pair", "--url", base, "--host-id",
                                                invitation["host_id"], "--credential", credential,
                                                payload=invitation["code"] + "\n"))
                    tokens = {"m": invoke("remote", "mcp-token", "--credential", credential).strip()}
                    sources = {"m": dict(template="wiki.mcp", endpoint=base + "/mcp", timeout_ms=15000,
                                         search_tool="search_knowledge", read_tool="get_evidence")}
                    result = fed.search(sources, "VAPOR13842", tokens=tokens)
                    self.assertFalse(result["partial"], result["sources"])
                    hit = result["evidence"][0]
                    self.assertTrue(hit["title"])
                    self.assertIn("VAPOR13842", hit["excerpt"])
                    doc = fed.read(sources, hit["citation"], tokens=tokens)
                    self.assertEqual(doc["status"], "current")
                    self.assertIn("Meet tomorrow", doc["text"])
                    invoke("remote", "revoke", "--state", state, "--device", receipt["device_id"])
                    self.assertEqual(fed.read(sources, hit["citation"], tokens=tokens), {"status": "denied"})
                finally:
                    process.terminate()


if __name__ == "__main__":
    unittest.main()
