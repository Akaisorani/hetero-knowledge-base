"""Independent Windows credentials exercising the actual MCP HTTP service."""

from concurrent.futures import ThreadPoolExecutor
import sqlite3
import argparse
import json
import subprocess
import tempfile
import uuid
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError


def run(kb):
    with tempfile.TemporaryDirectory(prefix="kb-team-") as directory:
        base = Path(directory)
        data = base / "kb"
        state = base / "remote"

        def cli(*args, body=None, fail=False):
            r = subprocess.run(
                [kb, *args],
                input=json.dumps(body) if body else None,
                encoding="utf8",
                capture_output=True,
                timeout=60,
            )
            if fail:
                assert r.returncode, "unexpected admin success"
                return
            assert r.returncode == 0, r.stderr
            return json.loads(r.stdout)

        def admin(action, fail=False, **args):
            return cli(
                "remote",
                "desktop-mcp",
                "--state",
                state,
                body=dict(action=action, **args),
                fail=fail,
            )

        ids = []
        for index, marker in enumerate(
            (
                "PLAN_BIRCH_43 schedule approved.",
                "QA_PINE_33 signed tests.",
                "UNSHARED_VIOLET_92 confidential.",
            )
        ):
            src = base / str(index)
            src.mkdir()
            (src / "note.txt").write_text(marker, encoding="utf8")
            ids.append(
                cli("ingest", "--data-dir", data, "--root", src, "--embedding", "test")[
                    "source_id"
                ]
            )

        def project(members):
            return dict(name="工具组", id=str(uuid.uuid4()), sources=members)

        team = project(ids[:2])
        foreign = project(ids[2:])
        admin(
            "create",
            name="empty",
            project=project([]),
            workspace=str(data),
            allow_write=True,
            fail=True,
        )
        devices = {}

        def add(name, scope, write):
            device = admin(
                "create",
                name=name,
                project=scope,
                workspace=str(data),
                allow_write=write,
            )["id"]
            devices[name] = device
            return admin("credential", device=device)["token"]

        a = add("A", team, True)
        b = add("B", dict(team, sources=team["sources"][::-1]), True)
        reader = add("review", team, False)
        outsider = add("elsewhere", foreign, True)
        assert len(admin("list")["devices"]) == 4

        def start():
            nonlocal url
            p = subprocess.Popen(
                [kb, "remote", "serve", "--state", state, "--listen", "127.0.0.1:0"],
                stderr=subprocess.PIPE,
                encoding="utf8",
            )
            address = p.stderr.readline().strip().split()[-1]
            assert address.startswith("127.0.0.1:"), address
            url = "http://" + address + "/mcp"
            return p

        url = None
        host = start()

        def call(who, name, arguments=None, fail=False):
            packet = dict(
                jsonrpc="2.0",
                id=1,
                method="tools/call",
                params=dict(name=name, arguments=arguments or {}),
            )
            req = Request(
                url,
                data=json.dumps(packet).encode(),
                headers={
                    "Authorization": "Bearer " + who,
                    "Content-Type": "application/json",
                },
            )
            with urlopen(req, timeout=45) as r:
                frame = json.load(r)
            answer = frame["result"]
            if fail:
                assert answer.get("isError"), (name, answer)
                return str(answer)
            if answer.get("isError"):
                raise AssertionError((name, answer))
            return answer["structuredContent"]

        def put(i, rev=0, text="ready", **fields):
            return dict(
                kind="record.put",
                record_id=i,
                expected_revision=rev,
                text=text,
                idempotency_key=uuid.uuid4().hex,
                **fields,
            )

        write = "apply_knowledge_change"
        feed = "project_changes"

        def read(actor, term):
            return call(
                actor,
                "search_knowledge",
                dict(query=term, retrieval_mode="lexical", graph=False),
            )["citations"]

        try:
            rows = call(
                a,
                "query_sql",
                dict(
                    sql="SELECT object_id,excerpt FROM knowledge.current_objects LIMIT 50",
                    params=[],
                ),
            )["rows"]
            assert "PLAN_BIRCH_43" in str(rows) and "UNSHARED_VIOLET_92" not in str(
                rows
            )
            assert not read(a, "UNSHARED_VIOLET_92")
            assert not read(outsider, "PLAN_BIRCH_43")
            assert read(b, "QA_PINE_33")
            row = read(a, "PLAN_BIRCH_43")[0]
            ref = {k: row[k] for k in ["object_id", "file_version"]}
            assert "PLAN_BIRCH_43" in str(call(reader, "get_evidence", ref))
            call(outsider, "get_evidence", ref, True)
            other = read(outsider, "UNSHARED_VIOLET_92")[0]
            private = {k: other[k] for k in ["object_id", "file_version"]}
            call(b, write, put("bad-ref", evidence=[private]), True)
            call(
                a,
                write,
                dict(
                    put("unproven"),
                    kind="memory.put",
                    title="unproven",
                    memory_kind="decision",
                    visibility="project",
                ),
                True,
            )
            assert not call(b, feed)["changes"]
            call(reader, write, put("locked"), True)
            change = put("handoff", text="REVIEW_TEAM_54", evidence=[ref])
            first = call(a, write, change)
            retry = call(a, write, change)
            assert first["job_id"] == retry["job_id"]
            call(a, write, dict(change, text="changed"), True)
            assert call(b, feed)["changes"][0]["evidence"] == [ref]
            assert read(reader, "REVIEW_TEAM_54")
            assert not call(outsider, feed)["changes"]
            assert not read(outsider, "REVIEW_TEAM_54")
            call(
                b,
                write,
                dict(
                    put("preference", text="PRIVATE_CHESTNUT"),
                    kind="memory.put",
                    title="my note",
                    memory_kind="preference",
                ),
            )
            assert not read(reader, "PRIVATE_CHESTNUT")
            assert len(call(a, feed)["changes"]) == 1
            published = dict(
                put("signoff", text="SHARED_ASH", evidence=[ref]),
                kind="memory.put",
                title="signoff",
                memory_kind="decision",
                visibility="project",
            )
            call(a, write, published)
            assert read(reader, "SHARED_ASH")
            call(
                b,
                write,
                dict(published, expected_revision=1, idempotency_key=uuid.uuid4().hex),
                True,
            )
            assert call(b, feed)["changes"][-1]["action"] == "shared"

            def race(who):
                try:
                    return call(who, write, put("handoff", 1, "EDIT_" + str(who == a)))[
                        "revision"
                    ]
                except AssertionError as error:
                    assert "conflict" in str(error), error
                    return 0

            with ThreadPoolExecutor(max_workers=4) as pool:
                assert sorted(pool.map(race, [a, b])) == [0, 2]
                assert (
                    list(
                        pool.map(
                            lambda n: call(a if n % 2 else b, write, put(f"note{n}"))[
                                "revision"
                            ],
                            range(8),
                        )
                    )
                    == [1] * 8
                )
            call(
                reader,
                "get_evidence",
                dict(object_id="record:handoff", file_version=1),
                True,
            )
            assert call(
                reader, "get_evidence", dict(object_id="record:handoff", file_version=2)
            )["text"].startswith("EDIT_")
            admin(
                "team_call",
                project=team,
                workspace=str(data),
                tool=write,
                arguments=put("handoff", 2, "merged"),
            )
            assert (
                call(reader, feed, {"record_id": "handoff"})["changes"][-1]["actor"]
                == "desktop-owner"
            )
            before = call(reader, feed)["next_after"]
            assert before == 12
            latest = call(reader, feed, dict(before=0, limit=2))
            assert [r["seq"] for r in latest["changes"]] == [12, 11]
            assert (
                call(reader, feed, dict(before=latest["next_before"]))["changes"][0][
                    "seq"
                ]
                == 10
            )
            call(reader, feed, dict(before=0, after=1), True)
            host.terminate()
            host.wait(10)
            host = start()
            after = 0
            seen = []
            while True:
                page = call(reader, feed, dict(after=after, limit=3))
                seen.extend(c["seq"] for c in page["changes"])
                after = page["next_after"]
                if not page["has_more"]:
                    break
            assert seen == list(range(1, before + 1)), seen
            admin("cleanup", device=devices["B"], fail=True)
            # Replace an evidence-backed decision, then withdraw the replacement.
            decision = dict(
                published,
                record_id="signoff-2",
                supersedes="signoff",
                supersedes_revision=1,
                idempotency_key=uuid.uuid4().hex,
                text="CHANGED_MAPLE",
            )
            call(a, write, decision)
            changes = call(reader, feed, dict(after=before))
            assert [item["action"] for item in changes["changes"]] == [
                "shared",
                "superseded",
            ]
            assert not read(reader, "SHARED_ASH")
            assert read(reader, "CHANGED_MAPLE")
            call(
                a,
                write,
                dict(
                    kind="memory.retract",
                    record_id="signoff-2",
                    expected_revision=1,
                    idempotency_key=uuid.uuid4().hex,
                ),
            )
            assert not read(reader, "CHANGED_MAPLE")
            withdrawn = call(reader, feed, dict(after=changes["next_after"]))
            assert withdrawn["changes"][0]["action"] == "unshared"
            before = withdrawn["next_after"]
            admin("permission", device=devices["A"], allow_write=False)
            call(a, write, put("downgraded"), True)
            call(
                b,
                write,
                dict(
                    kind="record.retract",
                    record_id="handoff",
                    expected_revision=3,
                    idempotency_key=uuid.uuid4().hex,
                ),
            )
            assert (
                call(a, feed, dict(after=before))["changes"][0]["action"] == "retracted"
            )
            assert "merged" not in str(call(a, feed))
            assert not read(a, "merged")
            (base / "0" / "note.txt").write_text(
                "DECISION_AMBER_57 supersedes the old plan.", encoding="utf8"
            )
            cli(
                "ingest",
                "--data-dir",
                data,
                "--root",
                base / "0",
                "--embedding",
                "test",
            )
            assert read(reader, "DECISION_AMBER_57")
            assert not read(reader, "PLAN_BIRCH_43")
            call(reader, "get_evidence", ref, True)
            call(b, write, put("outdated", evidence=[ref]), True)
            assert not call(reader, feed, {"record_id": "outdated"})["changes"]
            assert (
                admin("close_project", workspace=str(data), project_id=team["id"])[
                    "revoked"
                ]
                == 3
            )
            admin(
                "create",
                name="stale",
                project=team,
                workspace=str(data),
                allow_write=True,
                fail=True,
            )
            preview = admin("cleanup", device=devices["B"])
            assert preview["memories"] == 1 and preview["receipts"] > 0
            assert "CHESTNUT" not in str(preview)
            admin(
                "cleanup",
                device=devices["A"],
                confirmation=preview["confirmation"],
                fail=True,
            )
            admin("cleanup", device=devices["B"], confirmation="stale", fail=True)
            assert admin(
                "cleanup", device=devices["B"], confirmation=preview["confirmation"]
            )["cleaned"]
            empty = admin("cleanup", device=devices["B"])
            assert empty["memories"] == empty["receipts"] == 0
            assert admin("cleanup", device=devices["A"])["receipts"] > 0
            with sqlite3.connect(data / "agent-records.sqlite3") as check:
                assert check.execute(
                    "SELECT COUNT(*) FROM memory_fts WHERE body LIKE '%CHESTNUT%'"
                ).fetchone() == (0,)
                assert check.execute(
                    "SELECT COUNT(*) FROM memory_revisions WHERE body='PRIVATE_CHESTNUT'"
                ).fetchone() == (0,)
                assert check.execute(
                    "SELECT COUNT(*) FROM memory_revisions WHERE body='SHARED_ASH'"
                ).fetchone() == (1,)
                assert check.execute(
                    "SELECT COUNT(*) FROM records WHERE body IS NOT NULL"
                ).fetchone() == (8,)
            check.close()
            for token in (a, b, reader):
                try:
                    call(token, feed)
                    raise AssertionError("revoked device")
                except HTTPError as e:
                    assert e.code == 401
            assert call(outsider, feed)["changes"] == []
            cli(
                "source-set",
                "--data-dir",
                data,
                "--source-id",
                ids[2],
                "--enabled",
                "no",
            )
            try:
                call(outsider, feed)
                raise AssertionError("disabled scope")
            except HTTPError as e:
                assert e.code == 403
            print(
                "PASS 4 devices, 2 teams, 3 origins, source scope, scoped SQL, private and shared memory, replacement, stale evidence, replay, conflicting edit, 8 parallel records, restart, pagination, retract, downgrade, revoke, private cleanup, disabled scope"
            )
        finally:
            host.terminate()
            host.wait(10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", type=Path, default=Path("target/debug/kb.exe"))
    run(parser.parse_args().kb.resolve())
