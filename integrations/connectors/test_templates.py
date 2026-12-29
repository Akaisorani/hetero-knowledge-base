"""Offline P1 checks. The fake origin receives only fixture input, never assertions."""

import http.server
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

if __package__:
    from . import handoff, templates
else:
    import handoff
    import templates


class Origin(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.requests.append(self.path)
        value = self.server.fixtures.get(self.path, (404, {}))
        if isinstance(value, tuple):
            status, headers = value
            body = b""
        elif isinstance(value, str):
            status = 200
            body = value.encode()
            headers = {"Content-Type": "text/html"}
            if self.path == "/guide/":
                headers["ETag"] = '"v1"'
                if self.headers.get("If-None-Match") == headers["ETag"]:
                    status, body = 304, b""
                    self.server.cache_hits += 1
        else:
            status = 200
            body = json.dumps(value).encode()
            headers = {"Content-Type": "application/json"}
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)


class TemplateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Origin)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join()
        cls.server.server_close()

    def setUp(self):
        self.server.fixtures = {}
        self.server.requests = []
        self.server.cache_hits = 0

    def test_plan(self):
        url = self.url + "/guide/"
        description = f"每隔 5 分钟同步 {url}"
        self.assertEqual(templates.plan_request(description)["input"], {"description": description})
        plan = templates.local_plan(description)
        self.assertEqual(plan["every_minutes"], 5)
        self.assertEqual(plan["path_prefix"], "/guide/")
        self.assertEqual(templates.validate(plan), plan)
        candidate = {"template": "http_json", "url": url}
        self.assertFalse(templates.validate_plan(candidate, description)["authoritative"])
        self.assertEqual(templates.local_plan("实时查询研发 Wiki")["template"], "custom")
        for bad in (
            {"authoritative": True},
            {"page_limit": True},
            {"every_minutes": -1},
            {"page_limit": 201},
            {"script": "run"},
            {"path_prefix": "/"},
            {"url": url + "more"},
            {"url": "https://other.example.org/"},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                templates.validate_plan({**candidate, **bad}, description)
        for value in ("token=synthetic", url + "?api_key=value", "https://user:pw@example.org/"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                templates.plan_request(value)

    def test_online_plan_is_not_a_crawl(self):
        for intent, path, kind in (
            ("MediaWiki", "/w/api.php", "wiki.mediawiki"),
            ("Wiki MCP", "/mcp", "wiki.mcp"),
            ("wiki.rest", "/wiki/api", "wiki.rest"),
        ):
            endpoint = self.url + path
            description = f"联邦查询 {intent} {endpoint}"
            expected = {"template": kind, "endpoint": endpoint}
            self.assertEqual(templates.local_plan(description), expected)
            model = {"template": "web", "url": endpoint, "token_env": "UNAPPROVED"}
            self.assertEqual(templates.validate_plan(model, description), expected)

    def test_html_incremental(self):
        self.server.fixtures.update(
            {
                "/guide/": """<head><title>Guide</title></head>
                <nav><a href="intro#part">Intro</a></nav>
                <a href="/guide-backup/page">sibling</a><a href="%2e%2e/other">other</a>
                <a href="https://example.org/">external</a>
                <main><p>Release 1</p><script>ignore</script><div class="ad">ads</div></main>""",
                "/guide/intro": '<main id="intro">First page</main><a href="./">back</a>',
            }
        )
        config = {
            "url": self.url + "/guide/",
            "template": "web",
            "selector": "main",
            "exclude": [".ad"],
        }
        result = templates.pull(config)
        self.assertEqual(self.server.requests, ["/guide/", "/guide/intro"])
        self.assertEqual([r["text"] for r in result["upserts"]], ["Release 1", "First page"])
        self.assertEqual(result["upserts"][0]["title"], "Guide")
        state = result["state"]
        self.assertFalse(templates.pull(config, state)["upserts"])
        self.assertEqual(self.server.cache_hits, 1)
        self.server.fixtures["/guide/intro"] = "<main>Updated page</main>"
        change = templates.pull(config, state)
        self.assertEqual([r["text"] for r in change["upserts"]], ["Updated page"])
        self.assertEqual(change["upserts"][0]["id"], result["upserts"][1]["id"])
        self.assertEqual(templates.pull(config, state), change)
        self.server.fixtures.clear()
        with self.assertRaisesRegex(ValueError, "404"):
            templates.pull(config, state)

    def test_redirects_and_boundaries(self):
        config = {"template": "web", "url": self.url + "/guide/"}
        fixtures = self.server.fixtures
        for location in ["/private/", "//example.org/", "/guide/%2e%2e/login", "/guide/%252e%252e"]:
            fixtures["/guide/"] = (302, {"Location": location})
            with self.subTest(location=location), self.assertRaises(ValueError):
                templates.pull(config)
        self.assertEqual(set(self.server.requests), {"/guide/"})
        fixtures.update(
            {
                "/guide/": (301, {"Location": "index.html"}),
                "/guide/index.html": '<div class="box">Document</div>',
            }
        )
        docs = templates.pull({**config, "selector": ".box"})["upserts"]
        self.assertEqual(docs[0]["text"], "Document")
        with self.assertRaisesRegex(ValueError, "empty"):
            templates.pull({**config, "selector": "#missing"})

    def test_json_paginated_delta(self):
        config = {
            "template": "http_json",
            "url": self.url + "/api",
            "items": "data.rows",
            "text": "article.body",
            "authoritative": True,
        }
        first = {"id": 1, "revision": 3, "article": {"body": "First"}}
        second = {"id": "A", "article": {"body": "Second"}}
        fixtures = self.server.fixtures
        fixtures["/api"] = {"data": {"rows": [first]}, "next": "?p=2"}
        fixtures["/api?p=2"] = {"data": {"rows": [second]}}
        result = templates.pull(config)
        self.assertEqual([r["id"] for r in result["upserts"]], ["1", "A"])
        self.assertEqual(templates.pull(config, result["state"])["upserts"], [])
        self.assertEqual(self.server.requests, ["/api", "/api?p=2"] * 2)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            templates.pull({**config, "page_limit": 1})
        fixtures["/api?p=2"] = (503, {})
        with self.assertRaisesRegex(ValueError, "503"):
            templates.pull(config, result["state"])
        fixtures["/api?p=2"] = (200, {"Content-Length": "12"})
        with self.assertRaisesRegex(ValueError, "incomplete"):
            templates.pull(config, result["state"])
        fixtures["/api?p=2"] = {"data": {"rows": []}, "next": "/api"}
        with self.assertRaisesRegex(ValueError, "loop"):
            templates.pull(config, result["state"])
        first["article"]["body"] = "Updated"
        fixtures["/api?p=2"] = {"data": {"rows": []}}
        with self.assertRaisesRegex(ValueError, "same revision"):
            templates.pull(config, result["state"])
        first["revision"] = 4
        change = templates.pull(config, result["state"])
        self.assertEqual(change["removed"], ["A"])
        self.assertEqual([r["text"] for r in change["upserts"]], ["Updated"])
        self.assertEqual(templates.pull(config, result["state"]), change)
        self.assertEqual(templates.pull(config, change["state"])["removed"], [])

    def test_json_conservative(self):
        config = {"template": "http_json", "url": self.url + "/records", "items": "", "next": ""}
        row = {"id": "stable", "text": "A"}
        self.server.fixtures["/records"] = [row]
        state = templates.pull(config)["state"]
        self.server.fixtures["/records"] = []
        self.assertEqual(
            templates.pull(config, state), {"upserts": [], "removed": [], "state": state}
        )
        self.server.fixtures["/records"] = [row, row]
        with self.assertRaisesRegex(ValueError, "duplicate"):
            templates.pull(config, state)
        with self.assertRaisesRegex(ValueError, "configuration changed"):
            templates.pull({**config, "url": self.url + "/other"}, state)


class HandoffTests(unittest.TestCase):
    def test_export_and_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(handoff.subprocess, "run") as run:
            target = Path(tmp) / "task"
            exported = handoff.export_task("手册 & demo", target)
            self.assertTrue(Path(exported["task"]).is_file())
            data = json.loads((target / "examples.json").read_text(encoding="utf-8"))
            self.assertEqual(data["plugin.json"]["source_protocol"], 1)
            self.assertEqual(data["changes"]["since"], "s1")
            for kind in ("push", "search"):
                handoff.export_task("demo", Path(tmp) / kind, kind)
            with self.assertRaises(FileExistsError):
                handoff.export_task("cannot overwrite", target)
            with self.assertRaises(ValueError):
                handoff.invoke_agent(target, "arbitrary")
            run.assert_not_called()
            run.return_value.returncode = 0
            with patch.dict(os.environ, {"KB_LLM_API_KEY": "private", "SECRET_X": "private"}):
                for agent in ("codex", "dsh"):
                    with patch.object(handoff.shutil, "which", return_value=str(Path(tmp) / agent)):
                        result = handoff.invoke_agent(target, agent)
                    self.assertEqual(result["status"], "review_required")
                    kwargs = run.call_args.kwargs
                    self.assertFalse(kwargs["shell"])
                    self.assertNotIn("KB_LLM_API_KEY", kwargs["env"])
                    self.assertNotIn("SECRET_X", kwargs["env"])
                    self.assertNotIn("demo", str(run.call_args.args))
                    self.assertEqual(kwargs["cwd"], target.resolve())


if __name__ == "__main__":
    unittest.main()
