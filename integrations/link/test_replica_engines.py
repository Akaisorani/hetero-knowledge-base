"""Protocol tests do not require model files or the native engines."""

import base64
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from federated_index import Index, db, digest
from hub import encode, lookup, Problem
from replica_features import E5, validate
from replica_engines import fuse


def unit(dim):
    return base64.b64encode(struct.pack("<f", 1) + bytes((dim - 1) * 4)).decode()


def record():
    return dict(
        object_id="chunk-1",
        file_version=1,
        file_name="sample",
        kind="chunk",
        excerpt="transcript",
        visual=dict(type="transcript", start_ms=500, end_ms=5000, audio_only=True, model="asr"),
        model=E5,
        e5=unit(384),
        links=[["file-1", "CONTAINS", "chunk-1", "parser", 1.0]],
    )


class ReplicaProtocol(unittest.TestCase):
    def test_invalid_features(self):
        for change in (
            dict(model="remote-path"),
            dict(e5=unit(768)),
            dict(fixed=unit(384)),
            dict(e5=base64.b64encode(struct.pack("<384f", *([float("nan")] * 384))).decode()),
            dict(links=[["../bad", "CONTAINS", "chunk-1", "parser", 1]]),
            dict(links=[["file-1", "CONTAINS", "chunk-1", "parser", 1.3]]),
            dict(visual=dict(type="remote-url")),
        ):
            with self.subTest(fields=list(change)), self.assertRaises(Problem):
                validate(dict(record(), **change))

    def test_malformed_batch_rolls_back_and_metadata_is_private(self):
        with tempfile.TemporaryDirectory() as root:
            idx = Index(Path(root) / "center.sqlite")

            def packet(item):
                payload = encode([item])
                sha = digest(b"")
                key = digest(sha.encode() + payload)
                return key, dict(
                    data=base64.b64encode(payload).decode(),
                    sha=sha,
                    size=len(payload),
                    end=True,
                    check=digest(payload),
                )

            a, first = packet(record())
            b, bad = packet(dict(record(), model="unsafe"))
            with idx.receiving():
                idx.stage([("first", a), ("second", b)], True)
                with self.assertRaises(Problem):
                    idx.accept_many([(a, 0), (b, 0)], [first, bad])
                self.assertEqual(dict(idx.pending()), {a: 0, b: 0})
                idx.stage([("first", a)], True)
                idx.accept_many([(a, 0)], [first])
                idx.commit("check")
            with db(idx.path, True) as c:
                self.assertEqual(c.execute("SELECT count(*) FROM refs").fetchone()[0], 1)
            proof = idx.query(dict(object_id="chunk-1", file_version=1))[0]
            self.assertEqual(proof["visual"], record()["visual"])
            self.assertFalse(set(proof) & {"links", "e5", "model", "fixed", "naflex"})

    def test_channels(self):
        left = [dict(object_id="lex"), dict(object_id="both")]
        right = [dict(object_id="sem"), dict(object_id="both", retrieval=dict(relation="VECTOR_MATCH"))]
        row = fuse([("lexical", left), ("e5", right)], 1)[0]
        self.assertEqual(row["object_id"], "both")
        self.assertEqual(row["retrieval"]["channels"], ["lexical", "e5"])

    def test_no_silent_substitution(self):
        src = dict(status="synced", federated="fed")

        def search(source, name, args):
            if args["retrieval_mode"] == "lexical":
                return dict(citations=[dict(excerpt="fallback")])
            raise Problem()

        with patch("hub.invoke", search):
            for mode in ("vector", "vision", "multimodal"):
                with self.assertRaises(Problem):
                    lookup(src, "q", "documents", mode, 3)
            rows, warnings = lookup(src, "q", "documents", "hybrid", 3)
            self.assertTrue(warnings)
            self.assertEqual(rows, [dict(excerpt="fallback")])


if __name__ == "__main__":
    unittest.main()
