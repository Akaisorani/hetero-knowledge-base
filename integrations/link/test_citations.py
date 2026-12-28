"""User-facing source labels never replace the machine evidence reference."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from client import TOOLS, respond, source_label
from hub import search


class CitationTest(unittest.TestCase):
    def test_discovery_prompts_relevant_read_only_lookup_without_a_command(self):
        for agent in ("dsh", "codex", "claude", "codeagent"):
            with self.subTest(agent=agent):
                hub = SimpleNamespace(agent=agent, dispatch=Mock())
                response = respond(hub, dict(method="initialize", params={"protocolVersion":"2025-06-18"}))
                for guide in (response["instructions"], TOOLS["search_knowledge"][1]["description"]):
                    self.assertIn("No HKB command", guide)
                    self.assertIn("prior decisions", guide)
                    self.assertIn("Respect opt-outs", guide)
                    self.assertIn("only enabled libraries", guide)
                    self.assertIn("does not authorize writes", guide)
                hub.dispatch.assert_not_called()

    def test_agent_search_keeps_only_disclosed_document_locations(self):
        item = dict(object_id="chunk-example", file_version=2, file_name=r"C:\private\sample.docx",
                    page=3, start_line=17, end_line=24, excerpt="sample", kind="chunk", visual={}, retrieval={})
        hidden = dict(object_id="chunk-hidden", file_version=1, source=dict(path="/private/hidden"), excerpt="sample")
        with patch("hub.lookup", return_value=([item,hidden], [])):
            rows = search({"team":dict(name="Team")},dict(query="sample",limit=2))["citations"]
        self.assertEqual(source_label(rows[0]), "Team · sample.docx · p. 3 · L17–24")
        self.assertTrue({"kind","visual","retrieval","source","file_name"}.isdisjoint(rows[1]))
        self.assertTrue({"kind","visual","retrieval"}.isdisjoint(rows[0]))
        self.assertNotIn("private",json.dumps(rows))

    def test_search_and_follow_up(self):
        reference = dict(library="center:library", object_id="chunk-" + "a" * 64, file_version=17)
        source = dict(reference, name="团队资料", file_name="需求分析.docx", start_line=257, end_line=285)
        for agent in ("dsh", "codex", "claude", "codeagent"):
            with self.subTest(agent=agent):
                hub = SimpleNamespace(agent=agent, dispatch=Mock(side_effect=[
                    dict(citations=[dict(source)]), dict(source, text="body")
                ]))
                for name, args in (("search_knowledge", dict(query="需求")), ("get_evidence", reference)):
                    self.assertIn("source_label", TOOLS[name][1]["description"])
                    reply = respond(hub, dict(method="tools/call", params=dict(name=name, arguments=args)))
                    result = reply["structuredContent"]
                    self.assertEqual(json.loads(reply["content"][0]["text"]), result)
                    row = result["citations"][0] if name == "search_knowledge" else result
                    self.assertEqual(row["source_label"], "团队资料 · 需求分析.docx · L257–285")
                    self.assertEqual({k: row[k] for k in reference}, reference)
                hub.dispatch.assert_called_with(dict(reference, action="evidence"))

    def test_missing_and_partial_metadata(self):
        self.assertEqual(source_label(dict(object_id="chunk-secret", file_version=7)), "")
        self.assertEqual(source_label(dict(title=" memo\nA ", page=3, start_line=9, end_line=9)),
                         "memo A · p. 3 · L9")
        self.assertEqual(source_label(dict(title="memo", page=True, start_line=0, end_line=-1)), "memo")
