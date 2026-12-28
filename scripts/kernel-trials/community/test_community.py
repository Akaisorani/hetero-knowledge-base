"""Offline checks. No running cluster, network, or model required."""
from pathlib import Path
from hashlib import sha256
from tempfile import TemporaryDirectory
import unittest

from focus import builtins
from grade import HOLDOUT, FOLLOWUP, HERE, check_meter, read, site_check
from prepare import BATCHES
from retrieve import queries
from lookup import operator_symbol, verify


class CommunityTests(unittest.TestCase):
    def test_recompute_manual_reads(self):
        events = [dict(terms=[], bytes=55), dict(terms=["find", "read", "find"], bytes=100)]
        data = dict(events=events, rounds=1, seconds=5, reads=3, repeated=1, bytes=155)
        check_meter(data)
        for key, value in (("reads", 2), ("repeated", 0), ("rounds", 0), ("bytes", 100)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                check_meter({**data, key: value})

    def test_operator_overloads_require_both_types(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cat = root / "src/include/catalog"
            cat.mkdir(parents=True)
            for filename, records in [
                ("pg_operator.dat", [
                    "oprname => '->>', oprleft => 'jsonb', oprright => 'int4', oprcode => 'pick'",
                    "oprname => '->>', oprleft => 'jsonb', oprright => 'text', oprcode => 'pick'"]),
                ("pg_proc.dat", [
                    "proname => 'pick', proargtypes => 'jsonb int4', proargnames => '{a,b}', prosrc => 'by_index'",
                    "proname => 'pick', proargtypes => 'jsonb text', prosrc => 'by_key'"]),
            ]:
                (cat / filename).write_text("\n".join("{ oid => '1', " + data + " }," for data in records))
            self.assertEqual(operator_symbol("jsonb ->> int4", root), "by_index")
            self.assertEqual(operator_symbol("jsonb ->> text", root), "by_key")
            with self.assertRaises(ValueError):
                operator_symbol("json ->> int4", root)

    def test_lookup_rejects_changed_original(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            name = "src/backend/example.c"
            path = root / name
            path.parent.mkdir(parents=True)
            path.write_bytes(b"void\nexample(void)\n{\n}\n")
            index = {"files": {name: [0, sha256(path.read_bytes()).hexdigest()]}}
            row = {"site": name + ":example:2"}
            self.assertEqual(verify(index, root, row)["line"], "example(void)")
            path.write_bytes(b"/* changed */")
            with self.assertRaisesRegex(ValueError, "differs"):
                verify(index, root, row)

    def test_overloads_follow_types_and_aggregates(self):
        catalog = """
        { proname => 'items', proargtypes => 'int4 int4', prosrc => 'items_i' },
        { proname => 'items', proargtypes => 'date date', prosrc => 'items_d' },
        { proname => 'pack', proargtypes => 'any', prosrc => 'aggregate_dummy' }
        """
        self.assertEqual(builtins("SELECT items(a::date, b::date)", catalog)[0], "items_d")
        self.assertEqual(builtins("SELECT pack(note)", catalog), ["pack_transfn"])
        self.assertEqual(builtins("SELECT items FROM notes", catalog), [])

    def test_query_generation_uses_only_shared_sources(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for path, value in {
                "src/backend/utils/errcodes.txt": "45000 E ERRCODE_EXAMPLE\n",
                "src/backend/utils/misc/guc_tables.c": "",
                "src/include/catalog/pg_proc.dat": "",
                "src/backend/executor/nodeWidgetscan.c": "",
            }.items():
                dest = root / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(value, encoding="utf8")
            (root / "answer.json").write_text("secret_label", encoding="utf8")
            terms = queries("Widget Scan; SQLSTATE 45000", root)
            self.assertIn("ERRCODE_EXAMPLE", terms)
            self.assertIn("execwidgetscan widgetnext", terms)
            self.assertNotIn("secret_label", " ".join(terms))

    def test_foreign_or_outside_function_lines_rejected(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "src/backend/one.c"
            path.parent.mkdir(parents=True)
            path.write_text("int\nworker(void)\n{\n return 4;\n}\nint other;\n", encoding="utf8")
            self.assertTrue(site_check(root, "src/backend/one.c:worker:4"))
            for site in ["src/backend/one.c:worker:6", "src/backend/one.c:other:4",
                         "src/backend/one.c:worker:0", "../one.c:worker:4", "missing"]:
                self.assertFalse(site_check(root, site))

    def test_distinct_cohorts_and_grading_inputs(self):
        seen = set()
        for name in ("ops", "ddl", "sql", "next"):
            inputs = read(HERE / f"{name}-input.json")
            key = read(HERE / f"{name}-key.json")
            self.assertEqual(inputs.keys(), key.keys())
            self.assertFalse(seen.intersection(inputs))
            seen.update(inputs)
            for k, question in inputs.items():
                self.assertTrue(key[k]["url"].startswith("https://"))
                self.assertTrue(key[k]["sites"])
                self.assertNotIn("src/backend/", question)
                self.assertNotIn("https://", question)
        split = [k for ids in [BATCHES["dev"], *HOLDOUT.values(), *FOLLOWUP.values()] for k in ids.split()]
        self.assertCountEqual(seen, split)


if __name__ == "__main__":
    unittest.main()
