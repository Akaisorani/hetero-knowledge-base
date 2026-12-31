"""Isolated protocol tests. No OSS, relay or user credential store access."""

import base64
from contextlib import closing
import json
import os
from pathlib import Path
import sys
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from cloud_host import (
    Host,
    Denied,
    guarded_revision,
    apply_speech_edits,
    review_clip,
    prefer_gpu,
)
from hub import Hub, encode, save

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "s3"))
try:
    import cloud_store
finally:
    sys.path.pop(0)


class NativeArchive(unittest.TestCase):
    def test_hybrid_reuses_query_and_releases_worker(self):
        import native
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "vectors/chunks.lance").mkdir(parents=True)
            with closing(sqlite3.connect(root / "lexical.sqlite")) as db, db:
                db.execute("CREATE VIRTUAL TABLE chunks USING fts5(id, text)")
                db.execute("INSERT INTO chunks VALUES('item', 'example')")
            with patch.object(native.replica, "call", return_value=[1, ["item"]]) as call:
                v = [1.0] + [0.0] * 383
                self.assertEqual(cloud_store.ranks(root, "example", v, 5), [("item", 2 / 61)])
                call.assert_called_once_with("archive_nearest", path=str((root / "vectors/chunks.lance").resolve()),
                                             vector=v, take=5)
                self.assertEqual(cloud_store.ranks(root, "example", None, 5), [("item", 1 / 61)])
                self.assertEqual(call.call_count, 1)
            with patch.object(native.replica, "close") as close:
                cloud_store.Cloud.release(None)
                close.assert_called_once()


class RemoteHost(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.notes = {}
        self.host = Host(self.root, "route", self)
        self.addCleanup(self.host.db.close)
        self.sid = self.admin("create", name="one", shared=True, writable=True)["id"]
        self.code = self.admin("invite")["join_code"]

    def trim(self, *args):
        pass

    def attach(self, db):
        from cloud_tiers import Tiers

        return Tiers(db, self)

    def terms(self, value):
        return value

    def put(self, scope, data):
        self.notes[scope] = data
        return scope

    def read(self, scope, key):
        self.assertEqual(scope, key)
        return self.notes[scope]

    def documents(self, space, oid=None, version=None, **kw):
        return [dict(text="source")] if oid == "doc" and version == 1 else []

    def snapshot(self, prefix, sha):
        if sha not in ("good", "new"):
            raise ValueError("missing")
        return None, dict(version=3)

    def call(self, path, token, **data):
        return self.host.call(path, token, data, "host", "operator")

    def admin(self, op, **data):
        return self.call("/v1/admin", "operator", op=op, **data)

    def join(self, username, **kw):
        return self.call(
            "/v1/enroll", self.code, username=username, workspace_id=self.sid, **kw
        )

    def test_enroll_spaced_name_and_invalid_username(self):
        user = self.join("Wu Jie")
        self.assertEqual(user["username"], "wu jie")
        self.assertEqual(self.join(" wu jie ", recovery_key=user["recovery_key"])["username"], "wu jie")
        with self.assertRaises(Denied) as result:
            self.join("   ")
        self.assertEqual(result.exception.args, (400, "invalid_username"))

    def rpc(self, token, tool, **kw):
        return self.call(
            "/mcp", token, method="tools/call", params=dict(name=tool, arguments=kw)
        )["result"]["structuredContent"]

    def note(self):
        return dict(
            kind="memory.put",
            record_id="test",
            expected_revision=0,
            idempotency_key="test",
            title="note",
            text="check",
            visibility="private",
            evidence=[],
        )

    def test_personal_pages_are_scoped(self):
        a, b = self.join("one"), self.join("two")
        owner, other = (user["libraries"][1]["token"] for user in (a, b))
        for i in range(13):
            note = dict(self.note(), record_id=str(i), idempotency_key=str(i))
            self.rpc(owner, "apply_knowledge_change", **note)
        page = self.rpc(owner, "list_private_notes")
        self.assertEqual(len(page["citations"]), 12)
        self.assertEqual(page["before"], "memory:1")
        end = self.rpc(owner, "list_private_notes", before=page["before"])
        self.assertEqual(end["citations"][0]["object_id"], "memory:0")
        self.assertIsNone(end["before"])
        self.assertFalse(self.rpc(other, "list_private_notes")["citations"])
        with self.assertRaises(Denied):
            self.rpc(other, "list_private_notes", before=page["before"])
        with self.assertRaises(Denied):
            self.rpc(a["token"], "list_private_notes")

    def test_speech_scope_and_transport(self):
        user = self.join("speech")
        private = user["libraries"][1]
        raw = b"\xff" * 736000
        pcm = base64.urlsafe_b64encode(raw).decode()
        args = dict(
            consent="review-clip-v1",
            pcm=pcm,
            terms=["CPU", "云计算"],
            far=False,
            english=True,
        )
        self.assertLess(len(json.dumps(args)), 1024 * 1024)
        tool = "review_speech_clip"

        def prepare(**overrides):
            return self.rpc(private["token"], tool, **(args | overrides))

        result = prepare()
        self.assertEqual(base64.b64decode(result["pcm"]), raw)
        self.assertTrue(result["english"])
        self.assertFalse(result["proofread"])
        self.assertFalse(result["gpu"])
        self.assertFalse(prepare(gpu=True)["gpu"])
        self.assertTrue(prepare(gpu="operator-gpu-v1")["gpu"])
        self.assertTrue(prepare(proofread="deepseek-speech-v1")["proofread"])
        for bad in [
            dict(consent=False),
            dict(terms=["<tag>"]),
            dict(terms=["x"] * 21),
            dict(terms=["a" * 32] * 10),
            dict(far=1),
            dict(pcm="%%%"),
            dict(pcm=pcm + "AAAA"),
            dict(pcm=base64.b64encode(bytes(32001)).decode()),
        ]:
            with self.assertRaises(Denied):
                prepare(**bad)
        with self.assertRaises(Denied):
            self.rpc(user["token"], tool, **args)
        self.admin("revoke", id=private["device_id"])
        with self.assertRaises(Denied):
            prepare()

    def test_second_pass_protects_negation_and_stable_readings(self):
        first = "We use the current working set for the test."
        second = "We use the correct working set for the test."
        packet = dict(
            local=first, alternate="We use a wooden set for that test.", english=True
        )
        self.assertTrue(prefer_gpu(packet, second))
        self.assertFalse(prefer_gpu(packet | dict(alternate=first), second))
        self.assertFalse(prefer_gpu(packet | dict(english=False), second))
        for invalid in (
            "We use 32 working sets for the test.",
            "We never use the correct working set for the test.",
            "Unrelated sentences with no common topic.",
            "a phrase " * 20,
            "",
        ):
            self.assertFalse(prefer_gpu(packet, invalid))

    def test_speech_edits_require_corroboration_and_original_spans(self):
        d = dict(
            primary="We need to keep this old result for 4 days.",
            alternate="keep this cold result",
            independent="Never keep this",
            terms=["cold", "14", "never", "storage"],
        )
        self.assertEqual(
            apply_speech_edits(
                d,
                [
                    ["old", "cold"],
                    ["result", "book"],
                    ["4", "14"],
                    ["keep", "never"],
                    ["his", "storage"],
                ],
            ),
            "We need to keep this cold result for 4 days.",
        )
        self.assertEqual(apply_speech_edits(d, [["old", "cold"]] * 7), d["primary"])
        self.assertEqual(apply_speech_edits(d, [["old", "<script>"]]), d["primary"])

    def test_speech_revision(self):
        draft = "We will use version 3 of the product."
        for other in [
            "We will use version 4 of the product.",
            "Completely unrelated content",
            "",
            None,
        ]:
            self.assertEqual(guarded_revision(draft, other), draft)
        changed = "We will use version 3 of the project."
        self.assertEqual(guarded_revision(draft, changed), changed)

    def test_answer_checks_consent_owner_version_and_revocation(self):
        a, b = self.join("one"), self.join("two")
        private = a["libraries"][1]
        self.rpc(private["token"], "apply_knowledge_change", **self.note())
        ref = dict(token=private["token"], object_id="memory:test", file_version=1)
        args = dict(query="question", references=[ref], consent="deepseek-v1")

        def prepare(user=a):
            return self.call(
                "/mcp",
                user["token"],
                method="tools/call",
                params=dict(name="synthesize_answer", arguments=args),
            )

        with self.assertRaises(Denied):
            prepare()
        self.host.llm = dict(enabled=True, api_key="test")
        with self.assertRaises(Denied):
            prepare(b)
        self.assertEqual(
            prepare(),
            dict(
                question="question", previous="", sources=[dict(index=1, text="check")]
            ),
        )
        args["consent"] = False
        with self.assertRaises(Denied):
            prepare()
        args["consent"] = "deepseek-v1"
        ref["file_version"] = 2
        with self.assertRaises(Denied):
            prepare()
        ref["file_version"] = 1
        self.admin("revoke", id=private["device_id"])
        with self.assertRaises(Denied):
            prepare()

    def test_admin_grant_separation_and_rotation(self):
        a = self.join("user")
        for token in [a["token"], self.code, a["recovery_key"], ""]:
            with self.assertRaises(Denied):
                self.call("/v1/admin", token, op="invite", rotate=True)
        self.admin("invite", rotate=True)
        with self.assertRaises(Denied):
            self.join("other")
        self.rpc(a["token"], "recall_memories", query="check")
        self.admin("revoke", id=a["device_id"])
        with self.assertRaises(Denied):
            self.rpc(a["token"], "recall_memories", query="check")

    def test_private_scope_and_retries(self):
        a = self.join("one")
        with self.assertRaises(Denied):
            self.join("ONE")
        b = self.join("two")
        a2 = self.join("one", recovery_key=a["recovery_key"])
        token = a["libraries"][1]["token"]
        result = self.rpc(token, "apply_knowledge_change", **self.note())
        self.assertEqual(
            result, self.rpc(token, "apply_knowledge_change", **self.note())
        )
        with self.assertRaises(Denied):
            self.rpc(
                token, "apply_knowledge_change", **dict(self.note(), text="changed")
            )
        ref = dict(object_id=result["object_id"], file_version=1)
        self.assertEqual(
            self.rpc(a2["libraries"][1]["token"], "get_evidence", **ref)["text"],
            "check",
        )
        for other in (a["token"], b["libraries"][1]["token"]):
            with self.assertRaises(Denied):
                self.rpc(other, "get_evidence", **ref)
            self.assertFalse(
                self.rpc(other, "recall_memories", query="check")["citations"]
            )

    def test_changed_snapshot_revokes_access_and_failed_update_preserves_it(self):
        token = self.join("one")["token"]
        with self.assertRaises(ValueError):
            self.admin("configure", id=self.sid, prefix="lib", snapshot="missing")
        self.rpc(token, "get_evidence", object_id="doc", file_version=1)
        self.admin("configure", id=self.sid, prefix="lib", snapshot="good")
        with self.assertRaises(Denied):
            self.rpc(token, "get_evidence", object_id="doc", file_version=1)

    def test_restore_keeps_revocations_and_local_queue(self):
        config = dict(region="cn-beijing", bucket="test", credentials={})
        secret = os.urandom(32)

        def open_host(folder):
            with patch.object(cloud_store, "storage_client") as client:
                cloud = cloud_store.Cloud(folder, config, secret, "trial")
            self.host = Host(folder, "route", cloud)
            self.addCleanup(self.host.db.close)
            return client.return_value

        self.host.db.close()
        before = open_host(self.root)
        owner = self.join("one")["libraries"][1]
        other = self.join("two")["libraries"][1]
        token = owner["token"]
        written = self.rpc(token, "apply_knowledge_change", **self.note())
        self.admin("revoke", id=other["device_id"])
        self.admin("invite", rotate=True)
        restored = self.root / "restored"
        restored.mkdir()
        with closing(sqlite3.connect(restored / "host.db")) as copy:
            self.host.db.backup(copy)
            self.assertEqual(copy.execute("PRAGMA quick_check").fetchone()[0], "ok")
        self.host.db.close()

        after = open_host(restored)
        with self.assertRaises(Denied):
            self.join("three")  # pre-rotation invitation
        with self.assertRaises(Denied):
            self.rpc(other["token"], "list_private_notes")
        ref = dict(object_id=written["object_id"], file_version=1)
        self.assertEqual(self.rpc(token, "get_evidence", **ref)["text"], "check")
        self.assertEqual(self.rpc(token, "apply_knowledge_change", **self.note()), written)
        self.assertEqual(len(self.rpc(token, "list_private_notes")["citations"]), 1)
        self.assertFalse(before.method_calls or after.method_calls)

    def test_rolling_publish_preserves_devices_and_rejects_stale_base(self):
        token = self.join("member")["token"]
        target = dict(id=self.sid, prefix="hkb-libraries/资料-" + self.sid)
        self.admin("advance", **target, base="", snapshot="good")
        with self.assertRaises(Denied):
            self.admin("advance", **target, base="", snapshot="new")
        with self.assertRaises(Denied):
            self.admin(
                "advance", id=self.sid, prefix="other", base="good", snapshot="new"
            )
        with self.assertRaises(ValueError):
            self.admin("advance", **target, base="good", snapshot="missing")
        self.assertEqual(self.admin("list")["spaces"][0]["snapshot"], "good")
        self.admin("advance", **target, base="good", snapshot="new")
        replay = self.admin("advance", **target, base="good", snapshot="new")
        self.assertFalse(replay["updated"])
        self.rpc(token, "get_evidence", object_id="doc", file_version=1)
        self.admin("configure", id=self.sid, shared=False)
        with self.assertRaises(Denied):
            self.rpc(token, "get_evidence", object_id="doc", file_version=1)

    def test_provenance_downgrade_pause_delete(self):
        a = self.join("a")
        shared = dict(
            self.note(),
            visibility="project",
            evidence=[dict(object_id="doc", file_version=1)],
        )
        with self.assertRaises(Denied):
            self.rpc(a["token"], "apply_knowledge_change", **shared)
        shared.update(title="source", text="source")
        self.rpc(a["token"], "apply_knowledge_change", **shared)
        self.admin("configure", id=self.sid, writable=False)
        with self.assertRaises(Denied):
            self.rpc(a["token"], "apply_knowledge_change", **shared)
        self.admin("configure", id=self.sid, shared=False)
        self.admin("configure", id=self.sid, shared=True)
        with self.assertRaises(Denied):
            self.rpc(a["token"], "recall_memories", query="source")
        with self.assertRaises(Denied):
            self.admin("delete", id=self.sid, confirm="wrong")
        self.admin("delete", id=self.sid, confirm="one")
        self.assertFalse(self.admin("list")["spaces"])

    def test_failed_put_does_not_commit(self):
        token = self.join("writer")["libraries"][1]["token"]
        with patch.object(self, "put", side_effect=OSError):
            with self.assertRaises(OSError):
                self.rpc(token, "apply_knowledge_change", **self.note())
        self.assertFalse(self.host.one("SELECT * FROM records"))
        self.rpc(token, "apply_knowledge_change", **self.note())

    def test_archive_failure_retains_local_notes_and_retry_batches(self):
        config = dict(region="cn-beijing", bucket="test", credentials={})
        with patch.object(cloud_store, "storage_client") as create:
            cloud = cloud_store.Cloud(self.root, config, os.urandom(32), "trial")
        tiers = cloud.attach(self.host.db)
        for i in range(4):
            key = cloud.put(str(i), b"local-private-body")
            self.host.run("INSERT INTO records(blob) VALUES (?)", key)
        self.host.db.commit()
        create.return_value.put_object.assert_not_called()
        self.assertNotIn(
            b"local-private-body", self.host.one("SELECT data FROM hot")[0]
        )
        tiers.configure(0, 0)
        cloud.archive.get = lambda key: b"bad readback"
        with self.assertLogs(level="WARNING"):
            self.assertFalse(tiers.maintain())
        self.assertTrue(tiers.status()["archive_failed"])
        self.assertEqual(cloud.read("3", key), b"local-private-body")
        self.assertFalse(tiers.maintain())
        self.assertEqual(create.return_value.put_object.call_count, 1)
        cloud.archive.get = lambda key: create.return_value.put_object.call_args.kwargs[
            "Body"
        ]
        tiers.configure(0, 0)
        self.assertTrue(tiers.maintain())
        self.assertEqual(create.return_value.put_object.call_count, 2)
        self.assertEqual(tiers.status()["local_bytes"], 0)
        rows = self.host.run("SELECT blob FROM records ORDER BY id").fetchall()
        self.assertEqual(len(set(r[0].split(":")[0] for r in rows)), 1)
        for i, row in enumerate(rows):
            self.assertEqual(cloud.read(str(i), row[0]), b"local-private-body")

    def test_saved_default_only(self):
        save(
            self.root / "knowledge-links.bin",
            dict(
                sources={
                    "a": dict(url="kb://akaisora.tech:38763/route"),
                    "b": dict(url="kb://other.host:38763/route"),
                }
            ),
        )
        links = Hub(self.root, self.root).sources
        self.assertEqual(links["a"]["url"], "kb://hkb.akaisora.tech:38763/route")
        self.assertEqual(links["b"]["url"], "kb://other.host:38763/route")

    def test_original_block_cache_avoids_repeated_reads_and_honors_zero(self):
        from unittest.mock import Mock

        config = dict(region="cn-beijing", bucket="test", credentials={})
        with patch.object(cloud_store, "storage_client"):
            cloud = cloud_store.Cloud(self.root, config, os.urandom(32), "trial")
        tiers = cloud.attach(self.host.db)
        data = b"sample original"
        sha = cloud_store.digest(data)
        store = Mock()
        store.get.return_value = data
        for _ in range(2):
            cloud.verify(store, dict(blocks=[sha], size=len(data)), sha)
        store.get.assert_called_once_with(sha)
        tiers.configure(4096, 0)
        cloud.verify(store, dict(blocks=[sha], size=len(data)), sha)
        self.assertEqual(store.get.call_count, 2)
        self.assertFalse(list((self.root / "cache").glob("*.kb-block")))

    def test_oss_authentication_cache_pressure_and_long_note(self):
        from cryptography.exceptions import InvalidTag

        config = dict(region="cn-beijing", bucket="test", credentials={})
        with patch.object(cloud_store, "storage_client") as create:
            client = create.return_value
            cloud = cloud_store.Cloud(self.root, config, os.urandom(32), "trial")
            tiers = cloud.attach(self.host.db)
            data = encode(dict(text="sample " * 200 + "GLACIER773"))
            self.assertIn(
                cloud.terms("GLACIER773"), cloud.terms(json.loads(data)["text"])
            )
            remote = {}

            def store(**kw):
                remote[kw["Key"].split("/")[-1]] = kw["Body"]

            client.put_object.side_effect = store
            cloud.archive.get = remote.__getitem__
            key = cloud.put("a/note", data)
            self.host.run("INSERT INTO records(blob) VALUES (?)", key)
            self.host.db.commit()
            self.assertEqual(cloud.read("a/note", key), data)
            self.assertFalse(remote)
            self.assertFalse(tiers.maintain())
            with patch.object(cloud_store.shutil, "disk_usage") as usage:
                usage.return_value.free = 1024
                cloud.trim()
                self.assertTrue(tiers.maintain())
            key = self.host.one("SELECT blob FROM records")[0]
            self.assertNotIn(b"GLACIER773", remote[key.split(":")[0]])
            self.assertFalse(list((self.root / "cache").glob("*.kb-block")))
            self.assertEqual(cloud.read("a/note", key), data)
            with self.assertRaises(InvalidTag):
                cloud.read("b/note", key)


class ReviewRoute(unittest.IsolatedAsyncioTestCase):
    async def test_gpu_requires_opt_in_and_restores_cpu_on_failure(self):
        p = dict(
            local="keep me", alternate="", english=False, proofread=False, gpu=False
        )
        with patch("cloud_host.speech_backend", return_value="cpu") as backend:
            row = await review_clip(p, {})
            self.assertFalse(row["gpu"])
            self.assertEqual(row["revised"], "keep me")
            backend.assert_awaited_once_with("/run/hkb-speech/asr.sock", p)
        p["gpu"] = True
        for failure in [FileNotFoundError(), TimeoutError(), KeyError(), ""]:
            with patch(
                "cloud_host.speech_backend", side_effect=[failure, "cpu"]
            ) as backend:
                row = await review_clip(p, {})
                self.assertEqual(row, dict(text="cpu", gpu=False, revised="keep me"))
                self.assertEqual(backend.await_count, 2)
        with patch("cloud_host.speech_backend", return_value="gpu") as backend:
            self.assertTrue((await review_clip(p, {}))["gpu"])
            backend.assert_awaited_once_with("/run/hkb-gpu/gpu.sock", p)
        with patch("cloud_host.speech_backend", side_effect=OSError()):
            with self.assertRaises(Denied):
                await review_clip(p, {})
