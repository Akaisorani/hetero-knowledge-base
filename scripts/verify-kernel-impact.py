"""Exercise analyze_change through the real stdio bridge and scoped CLI worker.

The permission test uses two generated source directories. The optional
history test uses a separate database containing only the published notes.
Neither database is used by the source-only blind replay.
"""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Timer


BIN = Path(__file__).resolve().parents[1] / "target" / "release"
EXT = ".exe" if os.name == "nt" else ""
TOOL = "analyze_change"
QUERY = {"symbol": "AdvanceWindow", "state": "pending_rows"}


def source(caller, marker):
    return f"""static int pending_rows;

int AdvanceWindow(int step)
{{
    pending_rows += step;
    return pending_rows; /* {marker} */
}}

int {caller}(int value)
{{
    return AdvanceWindow(value);
}}
"""


def ref(site):
    return {k: site[k] for k in ("object_id", "file_version")}


def find(report, sid, role, symbol):
    matches = [s for s in report["evidence"]
               if (s["source_id"], s["role"], s["symbol"]) == (sid, role, symbol)]
    assert matches, (role, symbol, report)
    return matches[0]


@contextmanager
def session(bridge, profile, settings, forbidden):
    profile.write_text(json.dumps(settings), encoding="utf8")
    with subprocess.Popen([bridge, "--profile", profile], cwd=profile.parent,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        serial = 0

        def rpc(method, **params):
            nonlocal serial
            serial += 1
            child.stdin.write(json.dumps(dict(jsonrpc="2.0", id=serial, method=method,
                                              params=params)).encode() + b"\n")
            child.stdin.flush()
            timer = Timer(90, child.kill)
            timer.start()
            try:
                raw = child.stdout.readline()
            finally:
                timer.cancel()
            assert raw, (method, "bridge exited or timed out")
            reply = json.loads(raw)
            # Inspect both the structured result and the serialized text and
            # error channels, including caller expansion and check hints.
            for token in forbidden:
                assert token not in json.dumps(reply, ensure_ascii=False), (method, "leaked", token)
            assert reply["id"] == serial and "result" in reply, reply
            return reply["result"]

        def call(tool, args, errors=()):
            result = rpc("tools/call", name=tool, arguments=args)
            text = result["content"][0]["text"]
            if errors:
                assert result.get("isError") and text in errors, (tool, errors, result)
                assert "structuredContent" not in result, result
                return
            assert not result.get("isError"), result
            assert json.loads(text) == result["structuredContent"]
            return result["structuredContent"]

        try:
            rpc("initialize", protocolVersion="2025-06-18", capabilities={},
                clientInfo={"name": "kernel-impact-fixture", "version": "1"})
            child.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
            child.stdin.flush()
            tools = {t["name"]: t for t in rpc("tools/list")["tools"]}
            yield tools, call
        finally:
            child.stdin.close()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()


def check(base, kb, bridge):
    workspace, profile = base / "workspace", base / "profile.json"
    visible, hidden = base / "selected", base / "excluded"
    visible.mkdir()
    hidden.mkdir()
    path = visible / "checkpoint.c"
    path.write_text(source("PublicFlush", "VISIBLE_V1"), encoding="utf8")
    (hidden / "private_worker.cpp").write_text(source("PrivateFlush", "HIDDEN_V1"), encoding="utf8")

    def ingest(folder):
        p = subprocess.run([kb, "ingest", "--root", folder, "--data-dir", workspace,
                            "--extensions", "c,cpp", "--embedding", "test"],
                           cwd=base, capture_output=True, timeout=90)
        assert p.returncode == 0, p.stderr[-500:]
        data = json.loads(p.stdout)
        assert data["scan"]["indexed"] == 1 and not data["scan"]["failed_paths"], data
        return data["source_id"]

    selected, excluded = ingest(visible), ingest(hidden)
    assert selected != excluded
    common = dict(version=1, workspace_id="impact", scope_id="review", principal_id="reader",
                  kb_path=str(kb), data_dir=str(workspace), allow_write=False, allow_excerpts=True)
    restricted = dict(common, native_grants=[dict(source_id=selected, whole_source=True)])
    denied = ("permission_denied",)
    absent = ("evidence_unavailable", "stale_evidence")
    with session(bridge, profile, dict(common, whole_workspace=True), {base.name}) as (tools, call):
        assert TOOL in tools and tools[TOOL]["annotations"]["readOnlyHint"]
        report = call(TOOL, QUERY)
        assert report["basis"] == "static_candidates_only" and not report["truncated"], report
        assert report["stale_files"] == 0
        original = find(report, selected, "definition", QUERY["symbol"])
        private = find(report, excluded, "definition", QUERY["symbol"])
        assert "HIDDEN_V1" in json.dumps(report) and "VISIBLE_V1" in json.dumps(report)
        assert "PrivateFlush" in report["expanded_callers"], report
        for bad in [{}, {"symbol": 1}, {"symbol": "1st"}, {"symbol": "x"},
                    {"symbol": "a" * 97}, {"symbol": "../checkpoint.c"},
                    dict(QUERY, state="obj->pending_rows"), dict(QUERY, source_id=excluded)]:
            call(TOOL, bad, ("invalid_arguments",))
        call(TOOL, dict(QUERY, workspace_id="another"), denied)
    print("PASS full view sees both definitions, read-only schema and invalid inputs", flush=True)

    blocked = {base.name, "PrivateFlush", "HIDDEN_V1", "private_worker.cpp",
               excluded, private["file_id"], private["object_id"]}
    for settings in [dict(restricted, allow_excerpts=False), common]:
        with session(bridge, profile, settings, blocked | {"VISIBLE_V1"}) as (tools, call):
            assert TOOL not in tools
            call(TOOL, QUERY, denied)
    print("PASS no excerpt grant or no native source hides and denies the tool", flush=True)

    def verify(call, report, marker):
        assert report["basis"] == "static_candidates_only" and not report["truncated"]
        assert all(s["source_id"] == selected for s in report["evidence"]), report
        assert report["expanded_callers"] == ["PublicFlush"], report
        assert marker in json.dumps(report) and report["stale_files"] == 0, report
        definition = find(report, selected, "definition", QUERY["symbol"])
        caller = find(report, selected, "possible_call", QUERY["symbol"])
        writer = find(report, selected, "possible_write", QUERY["state"])
        assert caller["owner"] == "PublicFlush" and writer["line"] == 5, report
        for row in (definition, caller, writer):
            assert row["start_line"] <= row["line"] <= row["end_line"]
            evidence = call("get_evidence", ref(row))
            for field in ("source_id", "file_id", "object_id", "file_version", "start_line", "end_line"):
                assert evidence[field] == row[field], (field, row, evidence)
            assert evidence["generation"] == report["generation"]
            chunk = evidence["excerpt"].encode()
            assert chunk[row["excerpt_start_byte"]:row["excerpt_end_byte"]] == row["excerpt"].encode()
        return definition

    with session(bridge, profile, restricted, blocked) as (tools, call):
        assert TOOL in tools
        initial = call(TOOL, QUERY)
        old = verify(call, initial, "VISIBLE_V1")
        assert ref(old) == ref(original)
        call("get_evidence", ref(private), absent)
        call("get_evidence", dict(ref(old), file_version=old["file_version"] + 1), absent)
        assert not call(TOOL, {"symbol": "AbsentSymbol"})["evidence"]
        print("PASS scoped definition, call, write, byte range and versioned readback", flush=True)

        # Replace the only granted file without indexing. A projected view may
        # discard stale files before impact collection, so stale_files may be 0.
        path.write_text(source("PublicFlush", "VISIBLE_REVISION_TWO"), encoding="utf8")
        blocked.update(["VISIBLE_V1", "VISIBLE_REVISION_TWO", "PublicFlush"])
        stale = call(TOOL, QUERY)
        assert not stale["evidence"] and not stale["expanded_callers"], stale
        call("get_evidence", ref(old), absent)
        # The unprojected path must verify its own source rather than relying
        # on the restricted view having discarded stale files for it.
        stale_tokens = {base.name, "VISIBLE_V1", "VISIBLE_REVISION_TWO", "PublicFlush",
                        selected, old["object_id"], old["file_id"]}
        with session(bridge, base / "full.json", dict(common, whole_workspace=True),
                     stale_tokens) as (_, full_call):
            full = full_call(TOOL, QUERY)
            assert full["stale_files"] == 1 and full["expanded_callers"] == ["PrivateFlush"], full
            assert find(full, excluded, "definition", QUERY["symbol"]) == private
            full_call("get_evidence", ref(old), ("stale_evidence",))
        assert ingest(visible) == selected
        call("get_evidence", ref(old), absent)
        blocked.difference_update(["VISIBLE_REVISION_TWO", "PublicFlush"])
        fresh = call(TOOL, QUERY)
        new = verify(call, fresh, "VISIBLE_REVISION_TWO")
        assert fresh["generation"] != initial["generation"]
        assert new["file_version"] > old["file_version"]
        profile.write_text(json.dumps(dict(restricted, allow_excerpts=False)), encoding="utf8")
        blocked.update(["VISIBLE_REVISION_TWO", "PublicFlush"])
        call(TOOL, QUERY, denied)
        call("get_evidence", ref(new), denied)
    print("PASS stale and replaced originals, no fallback, current revision and live revocation")


def history(kb):
    docs = Path(__file__).resolve().parents[1] / "docs"
    keys = json.loads((docs / "measurements/kernel-impact.json").read_text("utf8"))
    with TemporaryDirectory(prefix="kb-lessons-") as folder:
        def run(*args):
            return json.loads(subprocess.check_output(
                [kb, *args, "--data-dir", Path(folder) / "db"], timeout=60))

        run("ingest", "--embedding", "test", "--root", docs / "kernel-lessons")
        for case, report in keys.items():
            for name in ("symbol", "state"):
                symbol = report["regular"][name]
                hits = run("impact", "--symbol", symbol)["evidence"]
                hit = next((r for r in hits if r["role"] == "document_or_history"
                            and r["file_name"].startswith(case + "-")), None)
                assert hit, (case, symbol)
                proof = run("evidence", "--object-id", hit["object_id"],
                            "--file-version", str(hit["file_version"]))
                assert proof["status"] == "current" and symbol in proof["text"]
    print("PASS separate history library by symbol and state for", len(keys), "cases")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", type=Path, default=BIN / ("kb" + EXT))
    parser.add_argument("--bridge", type=Path, default=BIN / ("kb-agent-bridge" + EXT))
    parser.add_argument("--history", action="store_true", help="Also check the published lessons in isolation")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="kb-impact-") as folder:
        check(Path(folder), args.kb.resolve(), args.bridge.resolve())
    if args.history:
        history(args.kb.resolve())
