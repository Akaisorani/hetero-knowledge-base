"""Check authenticated HTTP MCP on a native workspace, optionally from Linux Codex over SSH."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, urlopen


QUOTE = "MCPSEAL473 confirms the approved spindle tolerance is three millimeters."
REPORT = "MCPHTTP826 recorded the Linux integration test."


def verify(opts):
    kb = str(opts.kb.resolve(strict=True))

    def cli(*args, data=None):
        return subprocess.run([kb, *map(str, args)], input=data, capture_output=True,
                              text=True, encoding="utf8", check=True, timeout=45).stdout

    with TemporaryDirectory(prefix="heterokb-mcp-http-") as directory:
        root = Path(directory)
        state, workspace = root / "devices", root / "knowledge"
        approved, excluded = root / "approved", root / "excluded"
        approved.mkdir()
        excluded.mkdir()
        (approved / "decision.md").write_text(QUOTE, encoding="utf8")
        (excluded / "unrelated.md").write_text("PRIVATE_SENTINEL_471 not in the approved project.", encoding="utf8")
        selected = json.loads(cli("ingest", "--root", approved, "--data-dir", workspace,
                                  "--embedding", "test"))["source_id"]
        cli("ingest", "--root", excluded, "--data-dir", workspace, "--embedding", "test")
        profile = root / "profile.json"
        profile.write_text(json.dumps(dict(version=1, workspace_id="http-test", scope_id="team",
                            principal_id="device", data_dir=str(workspace), kb_path=kb,
                            native_grants=[dict(source_id=selected, whole_source=True)],
                            allow_excerpts=True, allow_write=True)), encoding="utf8")
        service = subprocess.Popen([kb, "remote", "serve", "--state", str(state),
                                    "--listen", "127.0.0.1:0"], stderr=subprocess.PIPE, text=True)
        tunnel = None
        report = {}
        try:
            address = service.stderr.readline().strip().split()[-1]
            assert address.startswith("127.0.0.1:"), address
            url = "http://" + address

            def pair(label, selected_profile=profile):
                invite = json.loads(cli("remote", "invite", "--state", state, "--profile", selected_profile))
                credential = root / (label + ".credential")
                receipt = json.loads(cli("remote", "pair", "--url", url, "--host-id", invite["host_id"],
                                         "--credential", credential, data=invite["code"] + "\n"))
                token = cli("remote", "mcp-token", "--credential", credential).strip()
                assert len(token) == 64
                return receipt["device_id"], token

            reader, read_token = pair("reader")
            writer, write_token = pair("writer")
            cli("remote", "grant-write", "--state", state, "--device", writer)
            assert reader != writer and read_token != write_token

            def http(body=None, token=None, method="POST", extra=None, status=200):
                headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
                if token:
                    headers["Authorization"] = "Bearer " + token
                headers.update(extra or {})
                request = Request(url + "/mcp", data=json.dumps(body).encode() if body is not None else None,
                                  headers=headers, method=method)
                try:
                    result = urlopen(request, timeout=40)
                except HTTPError as error:
                    result = error
                with result:
                    assert result.status == status, (result.status, status)
                    raw = result.read()
                    if status == 401:
                        assert result.headers["WWW-Authenticate"].startswith("Bearer")
                    if not raw:
                        return None
                    return json.loads(raw)

            def rpc(method, args, token=read_token, **extras):
                return http(dict(jsonrpc="2.0", id="proof", method=method, params=args), token, **extras)

            def call(name, args, token=read_token):
                return rpc("tools/call", {"name": name, "arguments": args}, token)["result"]

            init = {"protocolVersion": "2025-11-25", "capabilities": {"sampling": {}},
                    "clientInfo": {"name": "fixture", "version": "1"}}
            assert rpc("initialize", init, token=None, status=401)["error"] == "invalid_device"
            rpc("initialize", init, token="0" * 64, status=401)
            rpc("initialize", init, extra={"Origin": "https://example.invalid"}, status=403)
            rpc("ping", {}, extra={"MCP-Protocol-Version": "invalid"}, status=400)
            assert rpc("initialize", init)["result"]["protocolVersion"] == "2025-11-25"
            assert rpc("initialize", dict(init, protocolVersion="2099-01-01"))["result"]["protocolVersion"] == "2025-11-25"
            assert rpc("ping", {}, extra={"MCP-Protocol-Version": "2025-11-25"})["result"] == {}
            http({"jsonrpc": "2.0", "method": "notifications/initialized"}, read_token, status=202)
            http(token=read_token, method="GET", status=405)
            http(token=read_token, method="DELETE", status=405)
            assert rpc("missing", {})["error"]["code"] == -32601
            assert rpc("tools/call", {"arguments":[]})["error"]["code"] == -32602
            assert {t["name"] for t in rpc("tools/list", {})["result"]["tools"]}.isdisjoint(
                {"apply_knowledge_change", "get_job", "run_host_agent", "report_retrieval_feedback"})
            assert "apply_knowledge_change" in {t["name"] for t in rpc("tools/list", {}, write_token)["result"]["tools"]}

            search = {"query": "MCPSEAL473", "retrieval_mode": "lexical", "graph": False}
            citation = call("search_knowledge", search)["structuredContent"]["citations"][0]
            ref = {key: citation[key] for key in ("object_id", "file_version")}
            assert citation["excerpt"].startswith("MCPSEAL473")
            assert QUOTE in call("get_evidence", ref)["structuredContent"]["excerpt"]
            signal = dict(query="lostterm",task_id="demo",outcome="missed",**ref)
            assert call("report_retrieval_feedback", signal)["isError"]
            assert call("report_retrieval_feedback", signal, write_token)["structuredContent"]["changed"]
            assert not call("report_retrieval_feedback", signal, write_token)["structuredContent"]["changed"]
            foreign = json.loads(cli("search","PRIVATE_SENTINEL_471","--data-dir",workspace,
                                     "--retrieval-mode","lexical"))["evidence"][0]
            assert call("report_retrieval_feedback", dict(signal, object_id=foreign["object_id"],
                        file_version=foreign["source"]["version"]),write_token)["isError"]
            report["feedback_scope"]="PASS"
            hidden = call("search_knowledge", dict(search, query="PRIVATE_SENTINEL_471"))
            assert not hidden["structuredContent"]["citations"], hidden
            assert call("search_knowledge", dict(search, workspace_id="foreign"))["isError"]
            change = dict(kind="record.put", record_id="http-proof", expected_revision=0,
                          idempotency_key="http-first", text=REPORT, evidence=[ref])
            assert call("apply_knowledge_change", change)["isError"]
            read_profile = root / "read-profile.json"
            read_profile.write_text(json.dumps(dict(json.loads(profile.read_text(encoding="utf8")),
                                                     allow_write=False)), encoding="utf8")
            limited, limited_token = pair("limited", read_profile)
            cli("remote", "grant-write", "--state", state, "--device", limited)
            assert "apply_knowledge_change" not in {
                t["name"] for t in rpc("tools/list", {}, limited_token)["result"]["tools"]}
            assert call("apply_knowledge_change", change, limited_token)["isError"]

            if opts.ssh_config:
                ssh = ["ssh", "-F", str(opts.ssh_config), "-o", "BatchMode=yes"]
                tunnel = subprocess.Popen(ssh + ["-o", "ExitOnForwardFailure=yes", "-N", "-R",
                    f"127.0.0.1:{opts.guest_port}:{address}", opts.ssh_host], stderr=subprocess.PIPE)
                guest_url = f"http://127.0.0.1:{opts.guest_port}/mcp"
                wait = ("import socket,time\nfor attempt in range(50):\n"
                        f" try: socket.create_connection(('127.0.0.1',{opts.guest_port}),.5).close();break\n"
                        " except OSError: time.sleep(.2)\nelse: raise SystemExit(1)\n")
                subprocess.run(ssh + [opts.ssh_host, "python3 -"], input=wait, text=True,
                               check=True, timeout=16)
                turns = {}
                for label, token in (("read_only", read_token), ("writer", write_token)):
                    calls = [["search_knowledge", search], ["get_evidence", ref]]
                    expected = [[ref["object_id"], "MCPSEAL473"], [QUOTE, "file_version"]]
                    if label == "writer":
                        calls += [["apply_knowledge_change", change], ["get_evidence",
                                   {"object_id":"record:http-proof","file_version":1}]]
                        expected += [["job_id", "revision"], [REPORT, "file_version"]]
                    payload = dict(url=guest_url, token=token, calls=calls,
                                   expected=expected, allow_write=label == "writer")
                    run = subprocess.run(ssh + [opts.ssh_host, opts.guest_command],
                        input=json.dumps(payload), text=True, capture_output=True, encoding="utf8", timeout=100)
                    if run.returncode:
                        raise RuntimeError((run.stderr + run.stdout).replace(token, "[redacted]"))
                    turns[label] = json.loads(run.stdout)
                report["linux_codex"] = turns

            # Also prove an exact retry gets the original receipt, including for the guest write.
            saved = call("apply_knowledge_change", change, write_token)["structuredContent"]
            assert saved["revision"] == 1 and saved["job_id"]
            assert call("apply_knowledge_change", change, write_token)["structuredContent"]["job_id"] == saved["job_id"]
            assert call("get_job", {"job_id":saved["job_id"]})["isError"]
            assert call("get_job", {"job_id":saved["job_id"]}, write_token)["structuredContent"]["revision"] == 1
            with closing(sqlite3.connect(workspace / "agent-records.sqlite3")) as db:
                assert db.execute("SELECT body,revision FROM records").fetchall() == [(REPORT, 1)]
            cli("remote", "revoke", "--state", state, "--device", writer)
            rpc("tools/list", {}, write_token, status=401)
            assert call("search_knowledge", search)["structuredContent"]["citations"]
            report.update(status="PASS", native_search=True, native_original_readback=True,
                          source_grant_enforced=True, wrong_workspace_denied=True,
                          readonly_write_denied=True, write_requires_profile_and_device=True,
                          authorized_revision=saved["revision"],
                          idempotent_write=True, device_revocation=True, origin_rejected=True)
        finally:
            if tunnel is not None:
                tunnel.terminate()
                tunnel.wait(timeout=10)
            service.terminate()
            service.wait(timeout=10)
        if opts.report:
            opts.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
        print(json.dumps(report))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--kb", required=True, type=Path)
    p.add_argument("--ssh-config", type=Path)
    p.add_argument("--ssh-host")
    p.add_argument("--guest-port", type=int, default=28782)
    p.add_argument("--guest-command", help="Linux command that runs codex_model.py --http-fixture-stdin")
    p.add_argument("--report", type=Path)
    args = p.parse_args()
    if args.ssh_config and (not args.ssh_host or not args.guest_command):
        p.error("the guest check requires --ssh-host and --guest-command")
    verify(args)
