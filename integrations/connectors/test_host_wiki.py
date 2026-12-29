"""Exercise Host.dispatch against an isolated native index and a loopback wiki."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

if __package__:
    from .host import Host
    from .publication import Engine
else:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from integrations.connectors.host import Host
    from integrations.connectors.publication import Engine


class Service(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.server.model_calls.append(self.path)
        self.send_error(400)

    def do_GET(self):
        parsed = urlsplit(self.path)
        self.server.calls.append((parsed.path, parse_qs(parsed.query)))
        if self.headers.get("Authorization") != "Bearer example-identity" or self.server.revoked:
            return self.send_error(403)
        item = dict(id="release-note", revision=42, title="公告", url="/wiki/note",
                    excerpt="REMOTE_EXCERPT_109875", scope="release")
        if parsed.path == "/api/search":
            value = dict(results=[item])
        elif parsed.path == "/api/pages/release-note":
            value = dict(item, text="REMOTE_TEXT_203796")
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(value).encode())


@unittest.skipUnless(os.environ.get("HKB_TEST_EXE"), "set HKB_TEST_EXE for the native index")
class HostWiki(unittest.TestCase):
    def test_local_and_online(self):
        with tempfile.TemporaryDirectory() as directory, ThreadingHTTPServer(("127.0.0.1", 0), Service) as server:
            root = Path(directory)
            inputs = root / "input"
            inputs.mkdir()
            (inputs / "note.md").write_text("VANGUARD4200 local fact LOCAL_ONLY_58321", encoding="utf8")
            engine = Engine(os.environ["HKB_TEST_EXE"], root / "knowledge", root / "home", test=True)
            engine.call("ingest", "--root", inputs, "--data-dir", engine.workspace, "--embedding", "test")
            host = Host(engine)
            server.calls = []
            server.model_calls = []
            server.revoked = False
            base = f"http://127.0.0.1:{server.server_port}"
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                with patch.dict(os.environ, HKB_WIKI_TEST="example-identity", KB_LLM_API_KEY="mock-key",
                                KB_LLM_API_URL=base + "/v1/chat/completions", KB_LLM_MODEL="mock-model"):
                    config = dict(template="wiki.rest", endpoint=base + "/api", scope="release",
                                  token_env="HKB_WIKI_TEST")
                    host.dispatch(dict(op="add", name="manual", config=config))
                    self.assertFalse(server.calls)
                    query = "VANGUARD4200 QUERY_NONCE_729421"
                    request = dict(op="search", sources=["manual"], query=query)
                    response = host.dispatch(request)
                    self.assertFalse(response["partial"], response["sources"])
                    self.assertEqual(server.calls, [("/api/search", dict(scope=["release"], q=[query], limit=["10"]))])
                    result = response["evidence"]
                    self.assertIn("LOCAL_ONLY_58321", result[0]["excerpt"])
                    self.assertEqual("online", result[1]["kind"])
                    self.assertEqual("REMOTE_EXCERPT_109875", result[1]["excerpt"])
                    read = dict(op="read", citation=result[1]["citation"])
                    proof = host.dispatch(read)
                    self.assertEqual(proof["status"], "current")
                    self.assertEqual(proof["text"], "REMOTE_TEXT_203796")
                    server.revoked = True
                    self.assertEqual(host.dispatch(read), {"status": "denied"})
                    restricted = host.dispatch(request)
                    self.assertTrue(restricted["partial"])
                    self.assertEqual("ok", restricted["sources"][0]["status"])
                    self.assertIn("LOCAL_ONLY_58321", restricted["evidence"][0]["excerpt"])
                    self.assertNotIn("REMOTE_EXCERPT", str(restricted))
                    self.assertEqual([], server.model_calls)
                    for path in root.rglob("*"):
                        if path.is_file():
                            data = path.read_bytes()
                            for marker in (b"QUERY_NONCE_729421", b"REMOTE_EXCERPT_109875", b"REMOTE_TEXT_203796",
                                           b"example-identity", b"mock-key"):
                                self.assertFalse(marker in data, str(path))
            finally:
                server.shutdown()


if __name__ == "__main__":
    unittest.main()
