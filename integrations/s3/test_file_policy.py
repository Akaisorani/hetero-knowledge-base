"""Exercise the desktop metadata companion without an external model."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from metadata_catalog import LIMIT, build, data_only


class FilePolicy(unittest.TestCase):
    def test_size_boundaries(self):
        for ext, mib in (("txt", 16), ("py", 16), ("pdf", 128), ("csv", 128), ("tsv", 128)):
            with self.subTest(ext=ext):
                self.assertFalse(data_only(ext, mib * LIMIT))
                self.assertTrue(data_only(ext, mib * LIMIT + 1))

    def test_mixed_directory(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch) / "source"
            root.mkdir()
            cache = root.parent / "cache"
            def scan():
                return build(root, cache, discover=True, large=True, unknown=False)

            def sized(filename, size):
                with (root / filename).open("wb") as handle:
                    handle.write(b"PRIVATE_CONTENT_CANARY")
                    handle.truncate(size)

            sized("lecture.pptx", 128 * LIMIT)
            sized("notes.txt", 16 * LIMIT)
            sized("book.pdf", 128 * LIMIT + 1)
            sized("table.csv", 128 * LIMIT + 1)
            sized("samples.parquet", 100)
            sized("credentials.csv", 129 * LIMIT)
            sized("unrecognized.xyz", 50)
            result = scan()
            cards = Path(result["directory"])
            text = "".join(p.read_text(encoding="utf-8") for p in cards.glob("*.txt"))
            self.assertEqual(result["cards"], 3)
            for item in ("book.pdf", "table.csv", "PARQUET"):
                self.assertIn(item, text)
            for item in ("lecture", "notes", "credentials", "unrecognized", "PRIVATE_CONTENT_CANARY"):
                self.assertNotIn(item, text)
            self.assertEqual(scan()["reused"], 3)
            sized("book.pdf", 3000)
            self.assertEqual(scan()["cards"], 2)
            self.assertEqual(len(list(cards.glob("*.txt"))), 2)
            off = build(root, cache, discover=True, large=False, unknown=False)
            self.assertEqual(off["cards"], 0)
            self.assertFalse(list(cards.glob("*.txt")))


if __name__ == "__main__":
    unittest.main()
