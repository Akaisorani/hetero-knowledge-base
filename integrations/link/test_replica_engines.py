"""Protocol tests use the local kb-center worker, without model files."""

import base64
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from federated_index import Index, db, digest
from federation import contribute, notes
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
        visual=dict(
            type="transcript", start_ms=500, end_ms=5000, audio_only=True, model="asr"
        ),
        model=E5,
        e5=unit(384),
        links=[["file-1", "CONTAINS", "chunk-1", "parser", 1.0]],
    )


class ReplicaProtocol(unittest.TestCase):
    def test_sparse_delta_uses_its_own_exact_index(self):
        import native
        with tempfile.TemporaryDirectory() as tmp:
            idx = Index(Path(tmp) / "export.sqlite")
            with db(idx.path) as c:
                c.execute("INSERT INTO state VALUES('generation',1)")
                for i in range(48):
                    key = digest(str(i).encode())
                    item = dict(record(), object_id=f"chunk-{i}")
                    c.execute("INSERT INTO files VALUES(?,?,NULL,'',0)", (str(i), key))
                    c.execute("INSERT INTO refs(key,oid,value) VALUES(?,?,?)",
                              (key, item["object_id"], encode(item).decode()))
            args = dict(query="sample", retrieval_mode="vector", limit=3)
            with patch("replica_engines.embed", return_value=[1.] + [0.] * 383), \
                    patch("native.call", wraps=native.call) as calls:
                self.assertEqual(idx.query(args, delta=set()), [])
                calls.assert_not_called()
                self.assertEqual(len(idx.query(args)), 3)
                calls.reset_mock()
                for i in (47, 47, 23):
                    rows = idx.query(args, delta={digest(str(i).encode())})
                    self.assertEqual([r["object_id"] for r in rows], [f"chunk-{i}"])
                self.assertEqual(len(idx.query(args)), 3)
                self.assertEqual([c.args[0] for c in calls.call_args_list],
                                 ["build", "nearest", "nearest", "build", "nearest", "nearest"])

    def test_legacy_note_retry_and_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            folder = home / "federation"
            folder.mkdir()
            rid = "2b0bd36b-be57-4766-b86c-7637769be408"
            oid = "memory:link-" + rid
            target = "fed-" + "a" * 40
            args = dict(
                title="legacy",
                text="example",
                relation="cite",
                request_id=rid,
                object_id="source-1",
                file_version=2,
                target=target,
            )
            old = dict(
                title="legacy",
                text="example",
                author="reader",
                relation="cite",
                reference=dict(
                    workspace_id=target, object_id="source-1", file_version=2
                ),
                object_id=oid,
                file_version=1,
                visibility="private",
            )
            with db(folder / "contributions.sqlite") as c:
                c.execute("""CREATE TABLE notes(scope TEXT,id TEXT,target TEXT,oid TEXT,
                    version INTEGER,created INTEGER,value TEXT,PRIMARY KEY(scope,id))""")
                c.execute(
                    "INSERT INTO notes VALUES(?,?,?,?,?,?,?)",
                    (
                        "private:a",
                        oid,
                        target,
                        "source-1",
                        2,
                        888,
                        encode(old).decode(),
                    ),
                )
            self.assertEqual(
                contribute(home, "private:a", "reader", args)["object_id"], oid
            )
            with self.assertRaises(Problem):
                contribute(home, "private:a", "reader", dict(args, text="collision"))
            query = dict(refs=[[target, "source-1", 2]])
            self.assertEqual(notes(home, "private:a", query), [dict(old, created=888)])
            self.assertEqual(notes(home, "private:b", query), [])
            self.assertEqual(
                notes(home, "private:a", dict(refs=[[target, "source-1", 3]])), []
            )

    def test_invalid_features(self):
        for change in (
            dict(model="remote-path"),
            dict(e5=unit(768)),
            dict(fixed=unit(384)),
            dict(
                e5=base64.b64encode(
                    struct.pack("<384f", *([float("nan")] * 384))
                ).decode()
            ),
            dict(links=[["../bad", "CONTAINS", "chunk-1", "parser", 1]]),
            dict(links=[["file-1", "CONTAINS", "chunk-1", "parser", 1.3]]),
            dict(visual=dict(type="remote-url")),
        ):
            with self.subTest(fields=list(change)), self.assertRaises(Problem):
                validate(dict(record(), **change))
            # Check the receiving engine independently of source validation.
            with (
                self.subTest(receiver=list(change)),
                tempfile.TemporaryDirectory() as tmp,
            ):
                idx = Index(Path(tmp) / "replica.sqlite")
                payload = encode([dict(record(), **change)])
                sha = digest(b"")
                key = digest(sha.encode() + payload)
                idx.stage([("file", key)], True)
                packet = dict(
                    data=base64.b64encode(payload).decode(),
                    sha=sha,
                    size=len(payload),
                    end=True,
                    check=digest(payload),
                )
                with self.assertRaises(Problem):
                    idx.accept(key, 0, packet)
                self.assertEqual(idx.pending(), [(key, 0)])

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
                self.assertEqual(
                    c.execute("SELECT count(*) FROM refs").fetchone()[0], 1
                )
            proof = idx.query(dict(object_id="chunk-1", file_version=1))[0]
            self.assertEqual(proof["visual"], record()["visual"])
            self.assertFalse(set(proof) & {"links", "e5", "model", "fixed", "naflex"})

    def test_channels(self):
        left = [dict(object_id="lex"), dict(object_id="both")]
        right = [
            dict(object_id="sem"),
            dict(object_id="both", retrieval=dict(relation="VECTOR_MATCH")),
        ]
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
