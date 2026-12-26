import unittest
from pathlib import Path
from unittest.mock import patch

import kernel_followup as k


def hit(key, text="", source="src", file="one", path="demo.rs", version=8):
    return dict(object_id=key, kind="chunk", excerpt=text, source=dict(
        source_id=source, file_id=file, version=version, path=path, start_line=10, end_line=20))


def row(key, text):
    return dict(source_id="src", file_id="one", file_version=8, object_id=key, excerpt=text)


def response(*hits, generation=4):
    return dict(generation=generation, embedding_model="local", evidence=list(hits))


QUESTION = "并发连接在哪里更新队列位置？"
FIELD = "state.pendingQueueOffset = nextIndex;"


class FeedbackTests(unittest.TestCase):
    def test_real_field_beats_comment_and_log_message(self):
        rows = [row("a", FIELD), row("b", 'log("concurrent queue offset connect");'),
                row("c", "/* execute secretQueueOffset */")]
        rewrites, scores = k.plan(QUESTION, rows)
        self.assertEqual(rewrites, {"src": "pendingQueueOffset nextIndex"})
        self.assertGreater(scores["a"], scores["b"])
        self.assertIn("http", k.parts("parseHTTPReply"))

    def test_scope(self):
        hits = [hit(1), hit(2), hit(3, source="other"), hit(4, file="bad'"),
                hit(5, file="two", path="demo.md")]
        self.assertEqual(k.code_keys(hits, "src"), [("src", "one")])
        with self.assertRaises(ValueError):
            k.catalog_query([("src", "x' OR TRUE")])

    def test_pinned_first_and_preserved_bodies(self):
        initial = [hit("heading"), hit("prototype"), hit("other"), hit("body", "a = b"),
                   hit("tail", "return work();")]
        extra = [hit("top"), hit("second"), hit("third"), hit("body")]
        scores = {"top": 50, "second": 40, "third": 30, "unretrieved": 100}
        result = k.combine(initial, extra, scores)
        self.assertEqual([r["object_id"] for r in result], ["heading", "top", "second", "body", "tail"])

    @patch.object(k, "run")
    def test_single_name_and_unrelated_query_do_not_expand(self, run):
        run.return_value = response(hit("a"))
        for query in ("sendMessageNow", "上周团建发票"):
            self.assertEqual(k.followup("kb", ".", query)["status"], "no-expansion")
        self.assertEqual(run.call_count, 2)

    @patch.object(k, "run")
    def test_expansion_requires_same_file_version_and_source(self, run):
        run.side_effect = [
            response(hit("first")),
            {"rows": [row("state", FIELD), {**row("x", FIELD), "file_id": "outside"}]},
            response(hit("foreign", source="other"), hit("old", version=2),
                     hit("unscoped", file="outside"), hit("state", FIELD)),
        ]
        result = k.followup("kb", ".", QUESTION, "src")
        self.assertEqual([h["object_id"] for h in result["evidence"]], ["first", "state"])
        self.assertEqual(result["rewrites"], ["pendingQueueOffset nextIndex"])
        self.assertEqual(run.call_args.args[-2:], ("--source-id", "src"))

    @patch.object(k, "run")
    def test_index_change_and_sql_errors_keep_original(self, run):
        for replies, status in [
            ([{"rows": [{**row("a", FIELD), "file_version": 9}]}], "index-changed"),
            ([{"rows": [row("a", FIELD)]}, response(hit("a"), generation=5)], "index-changed"),
            ([RuntimeError("sql unavailable")], "fallback-RuntimeError"),
        ]:
            run.side_effect = [response(hit("first")), *replies]
            result = k.followup("kb", ".", QUESTION)
            self.assertEqual(result["status"], status)
            self.assertEqual(result["evidence"], result["initial"])

    @patch.object(k, "followup")
    def test_target_used_only_to_score(self, followup):
        followup.return_value = {"initial": [hit("a", path="wrong.c")], "evidence": [hit("b")]}
        cases = [dict(group="probe", index="db", target="demo.rs:20", query="user question")]
        result = k.benchmark("kb", Path("."), {"cases": cases})
        followup.assert_called_once_with("kb", Path("db").resolve(), "user question")
        self.assertIsNone(result["cases"][0]["initial_rank"])
        self.assertEqual(result["cases"][0]["final_rank"], 1)


if __name__ == "__main__":
    unittest.main()
