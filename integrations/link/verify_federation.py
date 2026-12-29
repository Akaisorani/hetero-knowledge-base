"""Real CLI engines, TLS rendezvous and MCP with isolated app homes, no public traffic."""

from contextlib import ExitStack
import base64
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import uuid

from hub import Hub, Problem, center_call
import network
from test_federated_index import RUNTIME, ingest

HERE = Path(__file__).resolve().parent
CLIENT = [sys.executable, "-B", HERE / "client.py"]
if os.getenv("HKB_LINK"):
    CLIENT = [Path(os.environ["HKB_LINK"]).resolve()]
    if os.name == "nt" and CLIENT[0].suffix != ".exe":
        CLIENT = [sys.executable, "-I", *CLIENT]


def wait(fn, timeout=35):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        result = fn()
        if result:
            return result
        time.sleep(0.3)
    raise AssertionError("timed out: " + fn.__name__)


def denied(fn):
    try:
        fn()
    except Problem:
        return
    raise AssertionError("unauthorized operation succeeded")


def verify(tmp, stack):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    gateway = f"127.0.0.1:{port}"
    gw = subprocess.Popen(
        [sys.executable, "-B", HERE / "gateway.py", "--port", str(port)], stdout=subprocess.PIPE
    )
    stack.callback(gw.wait)
    stack.callback(gw.terminate)
    assert gw.stdout.readline().strip() == b"gateway ready"

    def node(name):
        return Hub(tmp / name, RUNTIME)

    def serve(name):
        log = stack.enter_context((tmp / (name + ".log")).open("ab"))
        child = subprocess.Popen(
            [
                *CLIENT,
                "serve",
                "--managed",
                "--no-lan",
                "--runtime",
                RUNTIME,
                "--home",
                tmp / name,
                "--gateway",
                gateway,
            ],
            stdin=subprocess.PIPE,
            stdout=log,
        )

        def stop():
            child.stdin.close()
            try:
                child.wait(12)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
                raise

        stack.callback(stop)
        wait(lambda: network.service_state(tmp / name).get("online"))
        return stop

    def library(name, body):
        src = tmp / (name + "-inputs")
        src.mkdir()
        (src / "design.md").write_text(body, encoding="utf8")
        dest = tmp / (name + "-workspace")
        ingest(src, dest)
        h = node(name)
        lib = h.register(dict(action="register", path=str(dest), name=name))
        return h.admin("share", dict(library=lib["id"], write=name == "A"))["workspace_id"]

    team = json.loads(
        subprocess.check_output(
            [*CLIENT, "center", "--runtime", RUNTIME, "--home", tmp / "A", "--name", "Team"], timeout=30
        )
    )["workspace_id"]
    upstream = library("B", "NEBULA203 timeout 30 seconds\n" + "channel " * 56000)
    stop_a = serve("A")
    inv = node("A").admin("join-code", {})

    identities = {}

    def join(name, account=None):
        username = account or name
        result = node(name).dispatch(
            dict(
                action="enroll",
                username=username + "User",
                proof=identities.get(username),
                gateway=gateway,
                provide=name in ("B", "E", "F", "G"),
                server_id=inv["alias"],
                code=inv["join_code"],
                ids=[team],
            ),
            True,
        )
        if result.get("recovery_key"):
            identities[username] = result["recovery_key"]
        return result["id"]

    device = join("B")
    local = join("Carol")
    join("David")
    # Keep the one-shot CLI compatible. More calls than the 16 host slots
    # must work even when the idle timeout has not elapsed yet.
    desktop = [*CLIENT, "desktop", "--home", tmp / "Carol", "--runtime", RUNTIME]
    probe = b'{"action":"versions"}'
    start = time.monotonic()
    for _ in range(18):
        result = subprocess.check_output(desktop, input=probe, timeout=15)
        assert json.loads(result)["versions"][local]["state"] == "compatible"
    print("PASS 18 one-shot sessions", round(time.monotonic()-start, 2), "s", flush=True)

    def sessions():
        return (tmp / "A.log").read_bytes().count(b"INFO host ")

    before = sessions()
    start = time.monotonic()
    requests = [probe]*9 + [b'{"action":"invalid"}'] + [probe]*9
    raw = subprocess.check_output([*desktop, "--persistent"], input=b"\n".join(requests)+b"\n", timeout=45)
    replies = [json.loads(line) for line in raw.splitlines()]
    assert len(replies) == 19 and "error" in replies.pop(9)
    assert all(r["result"]["versions"][local]["state"] == "compatible" for r in replies)
    assert sessions() == before + 1
    print("PASS 18 probes, one connection, isolated request error", round(time.monotonic()-start, 2), "s", flush=True)
    if sys.platform.startswith("linux"):
        pool = subprocess.Popen([*CLIENT, "pool", "--home", tmp / "Carol"], stdout=subprocess.PIPE)
        try:
            import select
            assert select.select([pool.stdout], [], [], 10)[0]
            assert pool.stdout.readline().strip() == b"HKB session pool ready"
            before = sessions()
            for _ in range(3):
                result = subprocess.check_output(desktop, input=probe, timeout=15)
                assert json.loads(result)["versions"][local]["state"] == "compatible"
            assert sessions() == before + 1
            print("PASS three Linux CLI processes, one pooled session", flush=True)
        finally:
            pool.terminate()
            pool.wait(timeout=10)
            pool.stdout.close()
    stop_b = serve("B")
    stack.callback(network.shutdown)

    def catalog():
        return node("Carol").dispatch(dict(action="libraries"))["libraries"]

    def status(label):
        return next((lib for lib in catalog() if lib.get("status") == label), None)

    lib = wait(lambda: status("synced"))
    key = lib["id"]
    assert not lib["write"] and lib["sync"] == "on"
    publisher = {r["id"]: r for r in node("B").dispatch(dict(action="libraries"), True)["libraries"]}
    assert publisher[key]["same_workspace_as"] == upstream and not publisher[key]["enabled"]
    assert publisher[upstream]["enabled"] and lib["enabled"] and "same_workspace_as" not in lib
    print("PASS publisher prefers its registered local library, other members use its replica", flush=True)

    def search(query, user="Carol"):
        return node(user).dispatch(dict(action="search", query=query, mode="lexical", limit=10))[
            "citations"
        ]

    def rpc(tool, **args):
        message = dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(name=tool, arguments=args))
        data = subprocess.check_output(
            [*CLIENT, "mcp", "--agent", "codex", "--home", tmp / "Carol", "--runtime", RUNTIME],
            input=json.dumps(message).encode() + b"\n",
            timeout=50,
        )
        return json.loads(data)["result"]["structuredContent"]

    hit = next(
        h
        for h in rpc("search_knowledge", query="NEBULA203", mode="lexical")["citations"]
        if h["library"] == key
    )
    ref = {k: hit[k] for k in ("object_id", "file_version")}
    assert "30 seconds" in rpc("get_evidence", library=key, **ref)["excerpt"]
    from center_storage import authorize
    admin = node("Carol").sources[local]
    if sys.platform.startswith("linux") and (CLIENT[0].parent / "bin/kb").exists():
        assert center_call(admin, "peer_update", dict(step="status")) == {"mode":"off"}
        subprocess.check_output([*CLIENT, "update", "--peers", "check", "--home", tmp / "A"], timeout=15)
        assert center_call(admin, "peer_update", dict(step="status"))["mode"] == "check"
        subprocess.check_output([*CLIENT, "update", "--peers", "off", "--home", tmp / "A"], timeout=15)
        print("PASS Linux center update policy over member connection", flush=True)
    authorize(tmp / "A", "CarolUser")
    denied(lambda: authorize(tmp / "A", "unknown"))
    info = center_call(admin, "manage", dict(action="status"))
    assert not info["connected"] and len(info["devices"]) == 6
    assert info["admin_user"] == "caroluser"
    assert [r["workspace_id"] for r in info["replicas"]] == [key]
    progress = center_call(admin, "manage", dict(action="progress"))["replicas"][0]["progress"]
    assert progress["done"] == progress["total"] == 1 and progress["received"] > 0
    assert "progress" not in center_call(admin, "list")[0]
    denied(lambda: center_call(node("B").sources[device], "manage", dict(action="progress")))
    replicas = tmp / "all-replicas"
    move = [*CLIENT, "storage", "--home", tmp / "A", "--replica-dir", replicas]
    assert subprocess.run(move, capture_output=True, timeout=15).returncode != 0
    assert not replicas.exists()
    pause = dict(action="pause-replica", workspace_id=key, paused=True)
    denied(lambda: center_call(node("B").sources[device], "manage", pause))
    paused = center_call(admin, "manage", pause)["replicas"][0]
    assert paused["center_paused"] and paused["sync"] == "on" and paused["status"] == "paused"
    assert search("NEBULA203")
    resumed = center_call(admin, "manage", dict(pause, paused=False))["replicas"][0]
    assert not resumed["center_paused"] and resumed["status"] == "synced"
    other = join("Laptop", "Carol")
    second = node("Laptop").sources[other]
    info = center_call(second, "manage", dict(action="status"))
    assert {d["device_id"] for d in info["devices"] if d["admin"]} == {local, other}
    private = next(s for s in node("Laptop").sources.values() if s["personal"])
    denied(lambda: center_call(private, "manage", dict(action="status")))
    center_call(admin, "manage", dict(action="revoke", device_id=other))
    denied(lambda: center_call(second, "manage", dict(action="status")))
    assert center_call(admin, "manage", dict(action="status"))["admin_user"] == "caroluser"
    authorize(tmp / "A", None)
    denied(lambda: center_call(admin, "manage", dict(action="status")))
    authorize(tmp / "A", "caroluser")
    denied(lambda: center_call(node("B").sources[device], "manage", dict(action="status")))
    denied(lambda: node("Carol").dispatch(dict(action="center-management",library=local,request={"action":"status"})))
    first = rpc("read_original_block", library=key, offset=0, **ref)
    raw = base64.b64decode(first["data"])
    last = rpc("read_original_block", library=key, offset=len(raw), **ref)
    assert last["end"] and raw + base64.b64decode(last["data"]) == (tmp / "B-inputs/design.md").read_bytes()
    print("PASS account-bound management across devices, revocation and versioned original blocks", flush=True)
    print("PASS one enrollment, dynamic discovery, MCP search and versioned evidence", flush=True)
    args = dict(
        target=key,
        **ref,
        title="review",
        relation="correct",
        request_id=str(uuid.uuid4()),
        text="PRIVATE789",
    )
    denied(lambda: center_call(node("Carol").enabled()[key], "contribute", args))
    denied(lambda: node("Carol").dispatch(dict(args, action="contribute", library=key, shared=True)))
    mine = rpc("add_contribution", **args)
    assert rpc("add_contribution", **args) == mine
    assert not search("PRIVATE789", "David")
    share = dict(
        args,
        library=local,
        shared=True,
        text="UPDATED901 timeout is 60 seconds",
        request_id=str(uuid.uuid4()),
    )
    receipt = rpc("add_contribution", **share)
    assert (
        rpc("get_evidence", library=local, object_id=receipt["object_id"], file_version=1)["reference"][
            "workspace_id"
        ]
        == key
    )
    assert {h.get("visibility") for h in search("NEBULA203") if h.get("relation")} == {
        "private",
        "project",
    }
    visible = search("NEBULA203", "David")
    assert any("UPDATED901" in h["excerpt"] for h in visible)
    assert not any("PRIVATE789" in h["excerpt"] for h in visible)
    assert not (tmp / "B/federation/contributions.sqlite").exists()

    def policy(mode, write=False):
        node("B").dispatch(dict(action="publication", library=upstream, sync=mode, write=write), True)

    policy("on", True)
    wait(lambda: status("synced") and status("synced")["write"])
    upstream_note = dict(args, request_id=str(uuid.uuid4()), text="MANUAL501", shared=True, library=key)
    rpc("add_contribution", **upstream_note)
    assert any("MANUAL501" in r["excerpt"] for r in search("NEBULA203", "David"))
    policy("on")
    denied(lambda: center_call(node("Carol").enabled()[key], "contribute", args))
    assert (tmp / "B-inputs/design.md").read_text().startswith("NEBULA203 timeout 30 seconds")
    print(
        "PASS denied direct and forged upstream writes, personal isolation, shared correction across members",
        flush=True,
    )
    stop_b()
    wait(lambda: status("offline"))
    assert "30 seconds" in node("Carol").dispatch(dict(action="evidence", library=key, **ref))["excerpt"]
    stop_a()
    network.shutdown()
    moved = json.loads(subprocess.check_output(move, timeout=60))
    assert moved["migration"]["moved"] == 1 and not moved["migration"]["cleanup_pending"]
    assert not (tmp / "A/federation" / (key + ".sqlite")).exists()
    assert (replicas / (key + ".sqlite")).is_file()
    serve("A")
    assert status("offline") and search("NEBULA203")
    assert "30 seconds" in node("Carol").dispatch(dict(action="evidence", library=key, **ref))["excerpt"]
    print("PASS guarded migration and offline retrieval with original versioned evidence", flush=True)
    src = tmp / "B-inputs"
    (src / "design.md").write_text("VIOLET402 revised design ORCHID902 OPS-741")
    ingest(src, tmp / "B-workspace")
    policy("paused")
    serve("B")
    wait(lambda: status("paused"))
    assert search("VIOLET402")
    assert not search("NEBULA203")
    denied(lambda: node("Carol").dispatch(dict(action="evidence", library=key, **ref)))
    policy("on")
    wait(lambda: status("synced"))
    assert search("VIOLET402") and not search("NEBULA203")
    print(
        "PASS offline after center restart, live unsynced version, stale evidence rejected, resume",
        flush=True,
    )
    policy("off")
    wait(lambda: status("live"))
    assert not (replicas / (key + ".sqlite")).exists()
    assert search("VIOLET402")
    node("B").dispatch(dict(action="provide", library=device, enabled=False), True)
    wait(lambda: not any(lib.get("federated") for lib in catalog()))
    node("B").dispatch(dict(action="provide", library=device, enabled=True), True)
    assert wait(lambda: status("live"))["id"] == key
    policy("on")
    wait(lambda: status("synced"))
    # Three more computers join after the consuming agents. Nothing changes
    # in Carol's configuration. One source then withdraws independently.
    for name in ("E", "F", "G"):
        link = {"E": " OPS-741 refers to DEV-914", "F": " DEV-914 value=42", "G": ""}
        library(name, "VIOLET402 shared code " + name + link[name])
        join(name)
        serve(name)
    wait(lambda: len([lib for lib in catalog() if lib.get("status") == "synced"]) == 4)
    assert len({hit["library"] for hit in search("VIOLET402")}) == 4
    if os.environ.get("HKB_E5_MODEL"):
        docs = rpc("search_knowledge", query="ORCHID902", mode="hybrid", scope="documents", limit=12)
        hits = docs["citations"]
        assert any("e5" in h.get("retrieval", {}).get("channels", []) for h in hits), docs
        path = next(h["retrieval"]["path"] for h in hits if "value=42" in h["excerpt"])
        assert [edge["method"] for edge in path] == ["OPS-741", "DEV-914"], path
        assert path[0]["from_library"] == key
        seed = [key, path[0]["from_id"], path[0]["from_version"]]
        end = path[-1]["to_library"]
        source = node("Carol").enabled()[key]
        assert not center_call(source, "traverse", dict(libraries=[key, end], seeds=[seed]))
        private = next(s for s in node("Carol").enabled().values() if s.get("personal"))
        denied(
            lambda: center_call(
                dict(private, federated=key), "traverse", dict(libraries=[key, end], seeds=[seed])
            )
        )
        assert (replicas / (key + ".engines")).exists()
        print(
            "PASS packaged center E5 and two-hop LadybugDB path across three source computers", flush=True
        )
    node("B").admin("unshare", dict(workspace_id=upstream))
    wait(lambda: not any(lib["id"] == key for lib in catalog()))
    assert not (replicas / (key + ".sqlite")).exists()
    assert not (replicas / (key + ".engines")).exists()
    remaining = {hit["library"] for hit in search("VIOLET402")}
    assert len(remaining) == 3 and key not in remaining
    print("PASS four source nodes, one center, two members, selective withdrawal", flush=True)
    node("A").admin("revoke", dict(device_id=device))
    denied(lambda: center_call(node("B").sources[device], "list"))
    print("PASS sync disabled purge, live-only access, unshare and revocation", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as path, ExitStack() as stack:
        verify(Path(path).resolve(), stack)
