"""Data-only IM packages. Credentials, hosts and allowed rooms belong to HKB."""

import base64
from contextlib import closing, ExitStack
from datetime import datetime, timezone
import http.client
from http.server import HTTPServer
import io
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
from threading import Event, Thread
from zipfile import ZipFile, BadZipFile

from . import stream
from .publication import digest, write, save, load
from .stream import inbox


# Each provider has a closed set of supported wire fields. In particular a
# package cannot map a credential, arbitrary JSON, or another room to text.
SCHEMAS = {
    "qq": {
        "GROUP_AT_MESSAGE_CREATE": ("group", "group_openid", "author.member_openid"),
        "C2C_MESSAGE_CREATE": ("direct", "author.user_openid", "author.user_openid"),
    },
    "wechat": {"USER_TEXT": ("direct", "from_user_id", "from_user_id")},
}
FIELDS = {
    "qq": ("id", "timestamp", "content"),
    "wechat": ("message_id", "create_time_ms", "item_list[].text_item.text"),
}
CREDENTIAL = {"qq": "HKB_IM_QQ_SECRET", "wechat": "HKB_IM_WECHAT_TOKEN"}


def _unpack(data):
    try:
        if len(data) > 65536:
            raise ValueError("oversized IM package")
        with ZipFile(io.BytesIO(data)) as z:
            if z.namelist() != ["im.json"] or z.getinfo("im.json").file_size > 8192:
                raise ValueError("only im.json is permitted in an IM package")
            manifest = json.loads(z.read("im.json"))
        provider = manifest["provider"]
        if (
            set(manifest) != {"version", "provider", "routes"}
            or type(manifest["version"]) is not int
            or manifest["version"] != 1
        ):
            raise ValueError("unknown IM package version")
        routes = manifest["routes"]
        if not routes or len(routes) > len(SCHEMAS[provider]):
            raise ValueError("invalid IM routes")
        seen = set()
        for route in routes:
            event = route["event"]
            expected = (*SCHEMAS[provider][event], *FIELDS[provider])
            if (
                route
                != dict(
                    zip(("kind", "room", "sender", "id", "time", "text"), expected),
                    event=event,
                )
                or event in seen
            ):
                raise ValueError("unrecognized IM field mapping")
            seen.add(event)
        return manifest
    except (KeyError, TypeError, BadZipFile, NotImplementedError, RuntimeError) as exc:
        raise ValueError("invalid IM adapter package") from exc


def install(base, path, expected=None):
    with Path(path).open("rb") as f:
        data = f.read(65537)
    sha = digest(data)
    if expected and sha != expected:
        raise ValueError("IM package digest mismatch")
    manifest = _unpack(data)
    provider = manifest["provider"]
    write(base / ".adapters" / (sha + ".zip"), data)
    sender = dict(
        id=provider,
        token_env=CREDENTIAL[provider],
        source=dict(platform=provider, tenant_id="personal", account_id="CHANGE_ME"),
        conversations=[dict(kind=manifest["routes"][0]["kind"], id="CHANGE_ME")],
    )
    cfg = dict(template="im.push", adapter=sha, senders=[sender])
    if provider == "qq":
        cfg["port"] = 8182
    return dict(provider=provider, sha256=sha, config=cfg)


def resolve(base, cfg):
    ref = cfg["adapter"]
    if not isinstance(ref, str) or not re.fullmatch("[a-f0-9]{64}", ref):
        raise ValueError("invalid IM adapter reference")
    path = base / ".adapters" / (ref + ".zip")
    if not path.is_file() or path.stat().st_size > 65536:
        raise ValueError("install the IM package in this workspace first")
    data = path.read_bytes()
    if digest(data) != ref:
        raise ValueError("installed IM package changed")
    manifest = _unpack(data)
    provider = manifest["provider"]
    if len(cfg["senders"]) != 1:
        raise ValueError("bind one bot per adapter instance")
    sender = cfg["senders"][0]
    if sender["source"]["platform"] != provider or not re.fullmatch(
        CREDENTIAL[provider] + r"(?:_[A-Z0-9_]+)?", sender["token_env"]
    ):
        raise ValueError(
            "expected matching platform and dedicated "
            + CREDENTIAL[provider]
            + " reference"
        )
    kinds = {r["kind"] for r in manifest["routes"]}
    if sender["source"]["account_id"] == "CHANGE_ME" or any(
        room["kind"] not in kinds or room["id"] == "CHANGE_ME"
        for room in sender["conversations"]
    ):
        raise ValueError("supply the bot account and permitted native conversation IDs")
    return manifest


def _field(row, path):
    for part in path.split("."):
        row = row[part]
    return row


class Receiver:
    def __init__(self, cfg, manifest):
        sender = cfg["senders"][0]
        self.source = sender["source"]
        self.rooms = {inbox.room_key(r): r for r in sender["conversations"]}
        self.limit = cfg.get("queue_limit", stream.DEFAULT_QUEUE_LIMIT)
        self.routes = {r["event"]: r for r in manifest["routes"]}

    def receive(self, db, event, row):
        route = self.routes.get(event)
        if not route:
            return "ignored"
        wechat = event == "USER_TEXT"
        if wechat and (row.get("message_type") != 1 or row.get("group_id")):
            return "ignored"
        if not wechat and row.get("author", {}).get("bot"):
            return "ignored"
        room = self.rooms.get((route["kind"], _field(row, route["room"])))
        if room is None:
            return "ignored"
        if wechat:
            items, path = route["text"].split("[].")
            text = "\n".join(
                _field(part, path)
                for part in row.get(items, [])
                if part.get("type") == 1
            )
            if not text.strip():
                return "ignored"
            ms = row[route["time"]]
            if type(ms) is not int or ms <= 0:
                raise ValueError("invalid WeChat timestamp")
            sent = (
                datetime.fromtimestamp(ms // 1000, timezone.utc)
                .replace(microsecond=ms % 1000 * 1000)
                .isoformat()
            )
        else:
            text, sent = row.get(route["text"], ""), row[route["time"]]
        if not text.strip():
            return "ignored"
        mid = row[route["id"]]
        if type(mid) is int:
            mid = str(mid)
        change = dict(
            type="message.upsert",
            message_id=mid,
            revision=1,
            occurred_at=sent,
            message=dict(
                sent_at=sent, sender=dict(id=_field(row, route["sender"])), text=text
            ),
        )
        args = inbox.read_event(
            dict(version=1, source=self.source, conversation=room, event=change),
            (inbox.source_key(self.source), self.rooms),
        )
        return stream._receive(db, self.limit, *args)


class Callback(inbox.Inbox):
    def do_POST(self):
        from cryptography.exceptions import InvalidSignature

        try:
            if self.path != "/qqbot/webhook":
                raise inbox.Rejected(404, "unknown_path")
            body = self.raw_body()
            packet = json.loads(body)
            key = self.server.key
            if packet.get("op") == 13:
                token, ts = packet["d"]["plain_token"], packet["d"]["event_ts"]
                if (
                    not isinstance(token, str)
                    or not 1 <= len(token) <= 512
                    or not re.fullmatch("[0-9]{1,20}", ts)
                ):
                    raise ValueError("invalid challenge")
                self.reply(
                    200,
                    dict(
                        plain_token=token,
                        signature=key.sign((ts + token).encode()).hex(),
                    ),
                )
                return
            timestamp = self.headers.get("X-Signature-Timestamp", "")
            signature = self.headers.get("X-Signature-Ed25519", "")
            if not re.fullmatch("[0-9]{1,20}", timestamp) or not re.fullmatch(
                "[0-9a-fA-F]{128}", signature
            ):
                raise inbox.Rejected(401, "invalid_signature")
            key.public_key().verify(bytes.fromhex(signature), timestamp.encode() + body)
            if packet.get("op") == 0:
                self.server.receiver.receive(self.server.db, packet["t"], packet["d"])
            self.reply(200, dict(op=12, d=0))
        except InvalidSignature:
            self.reply(401, dict(error="invalid_signature"))
        except inbox.Rejected as exc:
            self.reply(exc.status, dict(error=exc.code))
        except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
            self.reply(400, dict(error="invalid_event"))
        except sqlite3.Error:
            self.reply(503, dict(error="queue_unavailable"))


class QQ:
    def __init__(self, directory, cfg, receiver, secret):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        with ExitStack() as stack:
            server = stack.enter_context(
                HTTPServer(("127.0.0.1", cfg.get("port", 8182)), Callback)
            )
            server.key = Ed25519PrivateKey.from_private_bytes(
                (secret.encode("ascii") * 32)[:32]
            )
            server.db = stack.enter_context(
                stream._database(directory, cfg, threaded=True)
            )
            server.receiver = receiver
            self.url = f"http://127.0.0.1:{server.server_port}/qqbot/webhook"
            thread = Thread(target=server.serve_forever, args=(0.1,), daemon=True)
            thread.start()
            stack.callback(thread.join)
            stack.callback(server.shutdown)
            self.resources = stack.pop_all()

    def close(self):
        self.resources.close()


class WeChat:
    url = "https://ilinkai.weixin.qq.com/ilink/bot/getupdates"
    error = None
    connection = None

    def __init__(self, directory, cfg, receiver, token):
        self.stop = Event()
        self.thread = Thread(
            target=self.run, args=(directory, cfg, receiver, token), daemon=True
        )
        self.thread.start()

    def poll(self, token, cursor):
        with closing(
            http.client.HTTPSConnection("ilinkai.weixin.qq.com", timeout=45)
        ) as conn:
            self.connection = conn
            headers = {
                "AuthorizationType": "ilink_bot_token",
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
                "iLink-App-Id": "bot",
                "iLink-App-ClientVersion": str(0x020408),
                "X-WECHAT-UIN": base64.b64encode(
                    str(secrets.randbits(32)).encode()
                ).decode(),
            }
            data = inbox.encode(
                dict(get_updates_buf=cursor, base_info=dict(channel_version="2.4.8"))
            )
            conn.request("POST", "/ilink/bot/getupdates", data, headers)
            response = conn.getresponse()
            if response.status in (401, 403):
                raise PermissionError
            if response.status != 200:
                raise OSError
            raw = response.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise ValueError("oversized iLink response")
            return json.loads(raw)

    def run(self, directory, cfg, receiver, token):
        delay = 1
        while not self.stop.is_set():
            try:
                checkpoint = directory / "ilink.json"
                cursor = load(checkpoint, {}).get("cursor", "")
                page = self.poll(token, cursor)
                if self.stop.is_set():
                    return
                if -14 in (page.get("ret"), page.get("errcode")):
                    raise PermissionError
                if page.get("ret", 0) or page.get("errcode", 0):
                    raise ValueError
                rows = page.get("msgs", [])
                next_cursor = page.get("get_updates_buf", cursor)
                if (
                    not isinstance(rows, list)
                    or not isinstance(next_cursor, str)
                    or (rows and not next_cursor)
                ):
                    raise ValueError
                with stream._database(directory, cfg) as db:
                    for row in rows:
                        if self.stop.is_set():
                            return
                        receiver.receive(db, "USER_TEXT", row)
                # Each row is durable before the cursor moves. Crash replay is idempotent.
                if next_cursor != cursor:
                    save(checkpoint, dict(cursor=next_cursor))
                self.error = None
                delay = 1
                self.stop.wait(0.25 if rows else 1)
            except PermissionError:
                self.error = "WeChat authorization expired; renew token and restart"
                self.stop.wait(3600)
            except Exception as exc:
                self.error = "WeChat poll failed: " + (
                    exc.code if isinstance(exc, inbox.Rejected) else type(exc).__name__
                )
                self.stop.wait(delay)
                delay = min(60, delay * 2)

    def close(self):
        self.stop.set()
        sock = self.connection and self.connection.sock
        if sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.thread.join(2)


def listen(base, directory, cfg):
    manifest = resolve(base, cfg)
    name = cfg["senders"][0]["token_env"]
    value = os.environ.get(name, "").strip()
    if not value or not value.isascii():
        raise ValueError("missing or invalid " + name)
    cls = QQ if manifest["provider"] == "qq" else WeChat
    return cls(directory, cfg, Receiver(cfg, manifest), value)
