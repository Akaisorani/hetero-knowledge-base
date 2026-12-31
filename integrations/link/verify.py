"""End-to-end smoke test, with synthetic data only. No LLM or real workspace."""
import argparse
from contextlib import ExitStack
from http.client import HTTPConnection
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

from setup_link import create

HERE = Path(__file__).resolve().parent


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def verify(args, tmp, stack):
    def spawn(*cmd, log=False):
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE if log else None,
                             text=True, encoding="utf8")
        stack.callback(p.wait)
        stack.callback(p.kill)
        return p

    state = tmp / "state"

    def run(cmd, *opts):
        return json.loads(subprocess.check_output([args.bridge, cmd, "--state", state, *opts], timeout=20))

    for name in ("shared", "archive"):
        source = tmp / ("src-" + name)
        source.mkdir()
        (source / "manual.md").write_text("PROJECT505 version two " + name + " KBX-921", encoding="utf8")
        subprocess.run([args.kb, "ingest", "--root", source, "--data-dir", tmp / name,
                        "--embedding", "test"], check=True, stdout=subprocess.DEVNULL, timeout=30)
        run("share", "--workspace-id", name, "--data-dir", tmp / name, "--name", name,
            "--write", "yes" if name == "shared" else "no")
    join = run("join-code")
    host = spawn(args.bridge, "serve", "--state", state, "--listen", "127.0.0.1:0", "--kb",
                 args.kb.resolve(), log=True)
    port = int(host.stderr.readline().strip().split(":")[-1])
    if not args.no_link:
        route = args.route or tmp / "route"
        if not args.route:
            gateway = free_port()
            create(route, "127.0.0.1", gateway,4 if args.multi else 1)
            g = spawn(sys.executable, HERE / "gateway.py", route / "routes.json", "--port", str(gateway))
            assert "ready" in g.stdout.readline()
        opts = ["--relay-only"] if args.relay else ["--ice-timeout", args.ice_timeout]
        def launch(folder,*params):
            if args.hub and args.hub.suffix==".exe":
                return spawn(args.hub,"tunnel","--directory",folder,*params)
            return spawn(sys.executable,HERE/"link.py",folder,*params)
        a = launch(route / "host", "--port", str(port), *opts)
        port = free_port()
        b = launch(route / "client", "--port", str(port), *opts)
        for p in (a, b):
            status = p.stdout.readline().strip()
            print(status, flush=True)
            assert args.expect in status and "ready" in status
        if args.multi:
            from concurrent.futures import ThreadPoolExecutor
            from join import request
            ports = [free_port() for _ in range(3)]
            clients = [launch(route / f"client-{i}",
                      "--port", str(n), "--relay-only") for i,n in enumerate(ports,2)]
            for proc in clients:
                assert "Relay ready" in proc.stdout.readline()
            def read(n):
                return len(request(f"http://127.0.0.1:{n}", join["host_id"], join["join_code"])["workspaces"])
            with ThreadPoolExecutor(4) as pool:
                assert list(pool.map(read, ([port]+ports)*3)) == [2]*12
            clients[0].kill()
            assert read(port) == read(ports[-1]) == 2
            print("PASS 4 simultaneous clients, 12 requests, independent disconnect",flush=True)
        if args.drop_gateway:
            g.kill()
            g.wait()
            if args.restart:
                # Direct traffic survives a loss of coordination, then a fresh
                # connection must be possible without restarting the KB host.
                from join import request as check_link
                assert check_link(f"http://127.0.0.1:{port}",join["host_id"],join["join_code"])["workspaces"]
                restarted=spawn(sys.executable,HERE/"gateway.py",route/"routes.json","--port",str(gateway))
                assert "ready" in restarted.stdout.readline()
                deadline=time.monotonic()+55
                while time.monotonic()<deadline:
                    try:
                        if read(ports[-1])==2:
                            break
                    except (OSError, SystemExit, ValueError):
                        pass
                    time.sleep(1)
                else:
                    raise AssertionError("relay did not recover")
                print("PASS gateway restart and relay recovery without restarting host",flush=True)

    def http(path, token, data=None, status=200):
        conn = HTTPConnection("127.0.0.1", port, timeout=35)
        headers = {"X-Heterokb-Version": "1", "X-Heterokb-Host": join["host_id"], "Accept": "application/json",
                   "Authorization": "Bearer " + token, "Content-Type": "application/json"}
        conn.request("POST" if data is not None else "GET", path, json.dumps(data) if data else None, headers)
        response = conn.getresponse()
        result = json.loads(response.read() or b"{}")
        conn.close()
        assert response.status == status, (path, response.status, status, result.get("error"))
        return result

    def enroll(user, key=None, status=200, workspace="shared"):
        return http("/v1/enroll", join["join_code"], dict(
            username=user, workspace_id=workspace, recovery_key=key), status)

    def call(user, name, data, denied=False, status=200):
        response = http("/mcp", user["token"], dict(jsonrpc="2.0", id=1, method="tools/call",
            params=dict(name=name, arguments=data)), status)
        if status == 200:
            result = response["result"]
            assert bool(result.get("isError")) == denied, result.get("content", [])[:1]
            return result.get("structuredContent")

    start = time.perf_counter()
    http("/v1/workspaces", "0" * 64, status=403)
    listing = http("/v1/workspaces", join["join_code"])
    assert [i["workspace_id"] for i in listing["workspaces"]] == ["archive", "shared"]
    assert str(tmp) not in json.dumps(listing)
    if args.no_link:
        origin = f"http://127.0.0.1:{port}"
        opts = ["--url", origin, "--host-id", join["host_id"]]
        def client(cmd, *extra, data=""):
            return json.loads(subprocess.check_output([args.kb, "remote", cmd, *extra],
                              input=data.encode(), timeout=30))
        assert client("workspaces", *opts, data=join["join_code"]) == listing
        credential = tmp / "client.device"
        auth = ["--credential", credential]
        assert enroll("invalid/name", status=400)["error"] == "invalid_username"
        metadata = client("enroll", *opts, "--workspace-id", "archive", "--username", "Wu Jie",
                          *auth, data=json.dumps(join))
        enroll("wu jie", status=409, workspace="archive")
        assert metadata["recovery_key"] and client("info", *auth)["workspace_id"] == "archive"
        from join import request
        assert request(origin, join["host_id"], join["join_code"]) == listing
        print("PASS CLI enrollment, saved credential, standalone discovery")
    alice = enroll("Alice")
    enroll("alice", status=409)
    enroll("ALICE", "1" * 64, 403)
    enroll("Alice", alice["recovery_key"], 403, "unknown")
    mobile = enroll("alice", alice["recovery_key"])
    bob = enroll("Bob")
    reader = enroll("Bob", bob["recovery_key"], workspace="archive")
    assert mobile["token"] != alice["token"] and mobile["recovery_key"] is None
    transfer=http("/v1/transfer",alice["token"],{})
    auth=dict(username="alice",workspace_id="shared",transfer_code=transfer["transfer_code"])
    http("/v1/enroll",join["join_code"],dict(auth,username="bob"),403)
    http("/v1/enroll",join["join_code"],dict(auth,workspace_id="archive"),403)
    extra=http("/v1/enroll",join["join_code"],auth)
    http("/v1/enroll",join["join_code"],auth,403)
    assert len(run("devices")["devices"])==2*(5+int(args.no_link))
    http("/v1/workspaces",join["join_code"],dict(name="Demo",write=True),405)
    print("PASS remote creation disabled, device handoff replay rejected",flush=True)
    print("PASS catalog, conflict, forged identity, second device", flush=True)
    search = dict(query="PROJECT505", retrieval_mode="lexical", graph=False)
    hit = call(alice, "search_knowledge", search)["citations"][0]
    ref = {k: hit[k] for k in ("object_id", "file_version")}
    assert "shared" in call(bob, "get_evidence", ref)["excerpt"]
    assert "archive" in call(reader, "search_knowledge", search)["citations"][0]["excerpt"]
    change = dict(kind="memory.put", record_id="mine", expected_revision=0, idempotency_key="private1",
                  title="Preferences", text="ORCHID971", memory_kind="verification", visibility="private", evidence=[])
    call(reader, "apply_knowledge_change", change, denied=True)
    call(alice, "apply_knowledge_change", dict(kind="record.put",record_id="bad",text="no public evidence",
         expected_revision=0,idempotency_key="bad"), denied=True)
    saved = call(alice, "apply_knowledge_change", change)
    personal = dict(object_id=saved["object_id"], file_version=1)
    assert call(mobile, "get_evidence", personal)["text"] == "ORCHID971"
    assert call(extra,"get_evidence",personal)["text"]=="ORCHID971"
    transfer=http("/v1/transfer",extra["token"],{})
    run("revoke","--device",extra["device_id"])
    http("/v1/enroll",join["join_code"],dict(auth,transfer_code=transfer["transfer_code"]),403)
    call(bob, "get_evidence", personal, denied=True)
    assert not call(bob, "recall_memories", {"query": "ORCHID971"})["citations"]
    public = dict(change, visibility="project", record_id="news", text="JASMINE197", idempotency_key="public1")
    call(alice, "apply_knowledge_change", public, denied=True)
    public.update(evidence=[ref], idempotency_key="public2")
    shared = call(alice, "apply_knowledge_change", public)
    assert call(bob, "get_evidence", dict(object_id=shared["object_id"], file_version=1))["evidence"] == [ref]
    call(bob, "apply_knowledge_change", dict(public, expected_revision=1, idempotency_key="tamper"), denied=True)
    print("PASS search, citation, read-only, cross-device private and evidence-backed shared memory", flush=True)
    if args.hub:
        from verify_hub import verify_hub
        verify_hub(tmp, args, port, join, ref, call, bob)
    if args.ssh:
        # Remote loopback only. No file or executable is installed on the guest.
        remote_port = free_port()
        source = (HERE / "linux_probe.py").read_text(encoding="utf8")
        probe = dict(port=remote_port, token=mobile["token"], ref=ref, search=search)
        command = ["ssh", "-o", "BatchMode=yes", "-o", "ExitOnForwardFailure=yes",
                   "-R", f"127.0.0.1:{remote_port}:127.0.0.1:{port}", args.ssh, "/usr/bin/python3", "-B", "-"]
        subprocess.run(command, input=("config="+repr(probe)+"\n"+source).encode(), timeout=50, check=True)
    if (args.dsh or args.codex) and not args.hub_agents:
        sys.path.insert(0, str(HERE.parents[1] / "crates/agent-bridge/tests"))
        import model_hosts
        import codex_model
        remote = dict(url=f"http://127.0.0.1:{port}/mcp", token=mobile["token"], allow_write=True,
                      calls=[["search_knowledge", search], ["get_evidence", ref]],
                      expected=[["PROJECT505", ref["object_id"]], ["PROJECT505", "file_version"]])
        if args.dsh:
            opts = argparse.Namespace(dsh=args.dsh, bundle=args.bundle or HERE.parent / "dsh", bridge=None,
                                      capture=False, automatic=False, capture_task=False,
                                      windows_default=False, kb=None, claude=None)
            model_hosts.verify(opts, remote)
        if args.codex:
            remote["codex_version"] = subprocess.check_output([args.codex, "--version"], text=True).strip()
            codex_model.verify(None, args.codex, remote=remote)
    run("join-code")
    http("/v1/workspaces", join["join_code"], status=403)
    run("revoke", "--device", alice["device_id"])
    call(alice, "get_catalog", {}, status=401)
    assert call(mobile, "get_catalog", {})["scope_id"] == "shared"
    assert run("unshare", "--workspace-id", "shared")["revoked"] == 2
    call(mobile, "get_catalog", {}, status=401)
    call(bob, "get_catalog", {}, status=401)
    call(reader, "get_catalog", {})
    print("PASS rotation, revocation, selective unshare, total seconds", round(time.perf_counter()-start, 2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", type=Path, required=True)
    parser.add_argument("--bridge", type=Path, required=True)
    parser.add_argument("--ssh")
    parser.add_argument("--dsh", type=Path)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--codex", type=Path)
    parser.add_argument("--claude", type=Path)
    parser.add_argument("--no-link", action="store_true")
    parser.add_argument("--route", type=Path)
    parser.add_argument("--relay", action="store_true")
    parser.add_argument("--ice-timeout", default="5")
    parser.add_argument("--expect", default="Direct")
    parser.add_argument("--evaluate",action="store_true")
    parser.add_argument("--hub-agents",action="store_true")
    parser.add_argument("--hub", type=Path)
    parser.add_argument("--restart",action="store_true")
    parser.add_argument("--multi", action="store_true")
    parser.add_argument("--drop-gateway", action="store_true")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
        verify(options, Path(temp), stack)
