"""Exercise the real migration with Python's SQLite while native tools are prepared.

This does not substitute for compiling or running the Rust catalog and engines.
"""
from pathlib import Path
import sqlite3
import tempfile
import unittest

MIGRATION = (Path(__file__).resolve().parents[1]
             / "crates/catalog/migrations/001_initial.sql").read_text(encoding="utf-8")


class CatalogContract(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "catalog.db"
        self.db = sqlite3.connect(self.path)
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(MIGRATION)
        self.db.execute("INSERT INTO sources VALUES ('s1', 'fixture', 'fixture://s1', 1)")
        self.db.execute("INSERT INTO files VALUES ('f1', 's1', 'design.md', 'hash', 1, 'ready')")
        self.db.execute("INSERT INTO documents VALUES ('d1', 'f1', 'markdown', 'Design', 1)")
        self.db.execute("INSERT INTO chunks VALUES ('c1', 'd1', 0, 1, 3, 'hash', 1)")
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.directory.cleanup()

    def test_persistence_and_source_trace(self):
        self.db.close()
        self.db = sqlite3.connect(self.path)
        row = self.db.execute("""SELECT c.chunk_id, f.path, c.start_line, c.end_line
            FROM chunks c JOIN documents d ON c.doc_id = d.doc_id
            JOIN files f ON d.file_id = f.file_id""").fetchone()
        self.assertEqual(row, ("c1", "design.md", 1, 3))
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchone(), ("ok",))

    def test_orphan_file_is_rejected(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO files VALUES ('orphan', 'absent', 'x', 'h', 1, 'ready')")

    def test_invalid_source_span_is_rejected(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO chunks VALUES ('c2', 'd1', 1, 8, 2, 'h', 1)")

    def test_job_key_prevents_duplicate_index_work(self):
        sql = "INSERT INTO index_jobs VALUES (?, 'c1', 'lance', 'upsert', 1, 'pending', 0, NULL)"
        self.db.execute(sql, ("j1",))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(sql, ("j2",))

    def test_delete_retains_compensation_job(self):
        self.db.execute("""INSERT INTO index_jobs VALUES
            ('j1', 'c1', 'lance', 'delete', 1, 'pending', 0, NULL)""")
        self.db.execute("DELETE FROM files WHERE file_id = 'f1'")
        self.assertEqual(self.db.execute("SELECT count(*) FROM chunks").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT object_id FROM index_jobs").fetchone()[0], "c1")
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
