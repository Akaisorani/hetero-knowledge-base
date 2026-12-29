"""Offline acceptance of real adapter packages with a real HKB engine."""

import argparse
import base64
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from urllib.parse import urlsplit
from zipfile import ZipFile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from integrations.connectors.host import Host  # noqa: E402
from integrations.connectors.publication import Engine  # noqa: E402


class ILink(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.path == "/ilink/bot/getupdates"
        assert self.headers["Authorization"] == "Bearer " + self.server.token
        assert self.headers["AuthorizationType"] == "ilink_bot_token"
        assert self.headers["iLink-App-Id"] == "bot"
        assert int(base64.b64decode(self.headers["X-WECHAT-UIN"])) < 2**32
        assert req["base_info"]["channel_version"]
        cursor = req["get_updates_buf"]
        self.server.requests.append(cursor)
        page = self.server.responses.get(
            cursor, dict(ret=0, msgs=[], get_updates_buf=cursor)
        )
        data = json.dumps(page).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@contextmanager
def running(engine):
    host = Host(engine)
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(host.serve)

        def wait(name, count):
            end = time.monotonic() + 110
            while time.monotonic() < end:
                if job.done():
                    job.result()
                    raise AssertionError("scheduler exited")
                row = host.summary(name)
                assert not row.get("listen_error"), row
                if (
                    row.get("url")
                    and row.get("published") == count
                    and (not count or row.get("generation"))
                ):
                    return row
                time.sleep(0.1)
            raise AssertionError(row)

        try:
            yield host, wait
        finally:
            host.stopping = True
            host.wake.set()
            job.result(timeout=120)


def callback(url, key, event, expected=200, bad=False):
    endpoint = urlsplit(url)
    stamp = str(int(time.time()))
    raw = json.dumps(event, ensure_ascii=False).encode()
    headers = {"Content-Type": "application/json"}
    if event["op"] != 13:
        headers["X-Signature-Timestamp"] = stamp
        headers["X-Signature-Ed25519"] = key.sign(stamp.encode() + raw).hex()
    conn = HTTPConnection(endpoint.hostname, endpoint.port, timeout=8)
    try:
        conn.request("POST", endpoint.path, raw + (b" " if bad else b""), headers)
        response = conn.getresponse()
        data = json.loads(response.read())
        assert response.status == expected, (response.status, data)
        if expected == 200 and event["op"] == 0:
            assert data == {"op": 12, "d": 0}
        return data
    finally:
        conn.close()


def verify(root, args, server):
    engine = Engine(args.kb, root / "workspace", root / "home", test=True)

    def cli(*cmd):
        return engine.call(*cmd, "--data-dir", engine.workspace)

    def rows():
        return cli("sql", "--query", "SELECT * FROM knowledge.messages")["rows"]

    def check(term):
        hit = next(
            r
            for r in cli("search", term, "--baseline")["evidence"]
            if term in r["excerpt"]
        )
        assert term in cli("evidence", "--object-id", hit["object_id"])["text"]
        return hit["object_id"]

    host = Host(engine)
    for name in ("qq", "wechat"):
        goal = "自动开发 " + name + " 实时聊天采集连接器"
        plan = host.dispatch(dict(op="plan", description=goal, local=True))["config"]
        assert plan["provider"] == name and plan["capability"] == "push"
        task = host.dispatch(
            dict(
                op="export",
                description=goal,
                destination=args.develop / name if args.develop else None,
                capability=plan["capability"],
            )
        )
        assert name + ".zip" in Path(task["task"]).read_text(encoding="utf8")
        package = getattr(args, name)
        if args.develop:
            delivery = host.dispatch(
                dict(op="develop", agent="codex", destination=task["directory"])
            )
            assert (
                delivery["status"] == "review_required" and delivery["provider"] == name
            )
            (artifact,) = delivery["packages"]
            package = Path(task["directory"]) / artifact["name"]
            assert artifact["sha256"] == sha256(package.read_bytes()).hexdigest()
        sha = sha256(package.read_bytes()).hexdigest()
        try:
            host.dispatch(dict(op="install-im", package=package, sha256="0" * 64))
            raise AssertionError("unverified package")
        except ValueError:
            pass
        result = host.dispatch(dict(op="install-im", package=package, sha256=sha))
        assert result["provider"] == name
        cfg = result["config"]
        sender = cfg["senders"][0]
        sender["source"]["account_id"] = name + "-bot"
        sender["conversations"] = [dict(kind="direct", id="peer")]
        if name == "qq":
            cfg["port"] = 0
            sender["conversations"].append(dict(kind="group", id="group"))
        host.dispatch(dict(op="preview", config=cfg))
        host.dispatch(dict(op="add", config=cfg, name=name))
        print(
            "PASS",
            name,
            "plan, task, SHA pinning, install, preview, register",
            sha,
            flush=True,
        )
    invalid = root / "invalid.zip"
    with ZipFile(invalid, "w") as z:
        z.writestr("im.json", "{}")
        z.writestr("payload.py", "raise AssertionError()")
    try:
        host.dispatch(dict(op="install-im", package=invalid))
        raise AssertionError("executable package accepted")
    except ValueError:
        pass
    key = Ed25519PrivateKey.from_private_bytes(os.environ["HKB_IM_QQ_SECRET"].encode())
    group = dict(
        op=0,
        t="GROUP_AT_MESSAGE_CREATE",
        d=dict(
            id="100",
            group_openid="group",
            author=dict(member_openid="member"),
            timestamp="2026-01-01T15:01:00+08:00",
            content="QQLotus 文本",
        ),
    )
    direct = dict(
        op=0,
        t="C2C_MESSAGE_CREATE",
        d=dict(
            id="101",
            author=dict(user_openid="peer"),
            timestamp="2026-01-01T15:02:00+08:00",
            content="QQFirefly 新增",
        ),
    )
    user = dict(
        message_id=100,
        from_user_id="peer",
        message_type=1,
        create_time_ms=1767250800123,
        item_list=[dict(type=2), dict(type=1, text_item=dict(text="WXOrchid 文本"))],
    )
    server.responses[""] = dict(
        ret=0,
        get_updates_buf="c1",
        msgs=[
            user,
            user,
            dict(user, from_user_id="other"),
            dict(user, message_type=2, message_id=105),
            dict(user, group_id="not-allowed", message_id=106),
        ],
    )
    with running(engine) as (host, wait):
        url = wait("qq", 0)["url"]
        challenge = dict(plain_token="synthetic", event_ts=str(int(time.time())))
        reply = callback(url, key, dict(op=13, d=challenge))
        key.public_key().verify(
            bytes.fromhex(reply["signature"]),
            (challenge["event_ts"] + reply["plain_token"]).encode(),
        )
        callback(url, key, group, 401, bad=True)
        callback(url, key, dict(group, d=dict(group["d"], group_openid="other")))
        callback(url, key, group)
        callback(url, key, group)
        first = {name: wait(name, 1) for name in ("qq", "wechat")}
        assert len(rows()) == 2, rows()
        old = check("QQLotus")
        check("WXOrchid")
        callback(url, key, dict(group, d=dict(group["d"], content="conflict")), 409)
        print(
            "PASS real HKB first publication, QQ signed callbacks, iLink HTTP poll, duplicate, scope, SQL, search and evidence",
            flush=True,
        )
        host.dispatch(dict(op="pause", name="wechat"))
        assert "url" not in host.summary("wechat")
    assert server.requests[0] == ""
    server.requests.clear()
    server.responses["c1"] = dict(
        ret=0,
        get_updates_buf="c2",
        msgs=[
            user,
            dict(
                user,
                message_id=102,
                item_list=[
                    dict(type=1, text_item=dict(text="WXMarigold")),
                    dict(type=1, text_item=dict(text="新增")),
                ],
            ),
        ],
    )
    with running(engine) as (host, wait):
        host.dispatch(dict(op="resume", name="wechat"))
        url = wait("qq", 1)["url"]
        callback(url, key, group)
        callback(url, key, direct)
        for name in ("qq", "wechat"):
            row = wait(name, 2)
            assert (
                row["generation"] > first[name]["generation"]
                and row["source_id"] == first[name]["source_id"]
            )
        assert server.requests[0] == "c1"
        assert len(rows()) == 4, rows()
        assert check("QQLotus") == old
        check("QQFirefly")
        check("WXMarigold")
        assert len(cli("sources")["sources"]) == 2
        print(
            "PASS stop/start, resume cursor, replay, second incremental batch, stable sources and original citation",
            flush=True,
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument(
        "--develop",
        type=Path,
        help="explicitly invoke Codex for both adapters and retain the new task directories here",
    )
    p.add_argument("--kb", type=Path, default=ROOT / "target/release/kb.exe")
    for name in ("qq", "wechat"):
        p.add_argument(
            "--" + name,
            type=Path,
            default=ROOT / "integrations/connectors/packages" / (name + ".zip"),
        )
    args = p.parse_args()
    with (
        tempfile.TemporaryDirectory() as tmp,
        ThreadingHTTPServer(("127.0.0.1", 0), ILink) as server,
    ):
        server.requests = []
        server.responses = {}
        server.token = secrets.token_hex(24)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def loopback(host, timeout):
            assert host == "ilinkai.weixin.qq.com"
            return HTTPConnection(*server.server_address, timeout=timeout)

        try:
            with (
                patch.dict(
                    os.environ,
                    HKB_IM_QQ_SECRET=secrets.token_hex(16),
                    HKB_IM_WECHAT_TOKEN=server.token,
                ),
                patch(
                    "integrations.connectors.im_adapters.http.client.HTTPSConnection",
                    loopback,
                ),
            ):
                verify(Path(tmp), args, server)
        finally:
            server.shutdown()
            thread.join()
