"""Receive HeteroKB IM v1 events and atomically publish indexable chat sources."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import tempfile

MAX_REQUEST = 128 * 1024
MAX_EXPORT = 2 * 1024 * 1024
MAX_EVENTS = 10_000
ENDPOINT = "/v1/im/events"
RFC3339 = re.compile(
    r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:[0-5]\d)", re.ASCII,
)
KINDS = {"group", "direct", "channel"}


class Rejected(Exception):
    def __init__(self, status, code):
        super().__init__(code)
        self.status = status
        self.code = code


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def identifier(value):
    if (not isinstance(value, str) or not 1 <= len(value.encode("utf-8")) <= 200
            or not value.strip() or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)):
        raise ValueError("expected a nonempty identifier of at most 200 UTF-8 bytes")
    return value


def timestamp(value):
    match = RFC3339.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise ValueError("expected RFC3339 timestamp with a timezone")
    # Validate dates and normalize timezones while preserving nanosecond precision.
    whole, fraction, offset = match.groups()
    date = datetime.fromisoformat(whole + offset.replace("Z", "+00:00")).astimezone(timezone.utc)
    utc = date.isoformat(timespec="seconds").removesuffix("+00:00")
    fraction = (fraction or "").rstrip("0")
    return utc + (f".{fraction}" if fraction else "") + "Z"


def source_key(source):
    platform = source["platform"]
    if not isinstance(platform, str) or not re.fullmatch("[a-z0-9][a-z0-9_-]{0,63}", platform):
        raise ValueError("invalid platform name")
    return (platform, identifier(source["tenant_id"]), identifier(source["account_id"]))


def room_key(room):
    kind = room["kind"]
    if kind not in KINDS:
        raise ValueError("unknown conversation kind")
    return kind, identifier(room["id"])


def load_grants(path):
    return sender_grants(json.loads(path.read_text(encoding="utf-8"))["senders"])


def sender_grants(senders):
    grants = {}
    assigned = set()
    for entry in senders:
        name = identifier(entry["id"])
        token = os.environ.get(entry["token_env"], "")
        if not re.fullmatch(r"[A-Za-z0-9._~+/-]{32,256}={0,2}", token):
            raise ValueError(f"missing or invalid token for sender {name}")
        digest = hashlib.sha256(token.encode("ascii")).digest()
        source = source_key(entry["source"])
        rooms = {room_key(room) for room in entry["conversations"]}
        scopes = {(source, room) for room in rooms}
        if digest in grants or not scopes or scopes & assigned:
            raise ValueError("use unique tokens and assign each conversation to one sender")
        grants[digest] = source, rooms
        assigned.update(scopes)
    if not grants:
        raise ValueError("configure at least one sender")
    return grants


def read_event(body, grant):
    if type(body["version"]) is not int or body["version"] != 1:
        raise Rejected(400, "unsupported_version")
    source = source_key(body["source"])
    room = room_key(body["conversation"])
    if source != grant[0] or room not in grant[1]:
        raise Rejected(403, "conversation_not_allowed")
    title = identifier(body["conversation"].get("title", room[1]))
    event = body["event"]
    message_id = identifier(event["message_id"])
    revision = event["revision"]
    if type(revision) is not int or not 1 <= revision < (1 << 63):
        raise ValueError("expected positive 64-bit revision")
    op = {"message.upsert": "upsert", "message.withdraw": "withdraw"}[event["type"]]
    change = {
        "event_id": hashlib.sha256(encode((message_id, revision))).hexdigest(),
        "message_id": message_id, "revision": revision, "op": op,
        "event_at": timestamp(event["occurred_at"]),
    }
    if op == "upsert":
        message = event["message"]
        sender = message["sender"]
        content = message["text"]
        if not isinstance(content, str) or not content.strip() or len(content.encode("utf-8")) > 32 * 1024:
            raise ValueError("expected text up to 32 KiB")
        role = sender.get("role", "member")
        if role not in {"member", "bot"}:
            raise ValueError("unknown sender role")
        change.update(content=content, created_at=timestamp(message["sent_at"]),
                      author_id=identifier(sender["id"]), role=role)
        if sender.get("name") is not None:
            change["display_name"] = identifier(sender["name"])
        if message.get("reply_to_id") is not None:
            change["reply_to_id"] = identifier(message["reply_to_id"])
    return source, room, title, change


def publish(path, data):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".im-tmp-", suffix=".tmp", delete=False) as outfile:
            temporary = Path(outfile.name)
            outfile.write(data)
            outfile.flush()
            os.fsync(outfile.fileno())
        temporary.replace(path)
        if os.name != "nt":
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def update_export(directory, source, room, title, change):
    platform, tenant, account = source
    kind, conversation_id = room
    # Prefix the realtime namespace to keep existing exports independent.
    filename = hashlib.sha256(encode((source, room))).hexdigest()
    path = directory / f"im-{filename}.json"
    if path.exists():
        if path.stat().st_size > MAX_EXPORT:
            raise Rejected(507, "conversation_capacity")
        export = json.loads(path.read_bytes())
    else:
        export = {
            "provider": platform, "tenant_id": f"im-inbox-v1:{tenant}", "account_id": account,
            "conversations": [{
                "conv_id": f"{kind}-{conversation_id}", "kind": kind, "title": title,
                "messages": [], "events": [],
            }],
        }
    conversation, = export["conversations"]
    events = {row["message_id"]: row for row in conversation["events"]}
    key = change["message_id"]
    previous = events.get(key)
    if previous is not None:
        if change["revision"] < previous["revision"]:
            return "stale"
        if change["revision"] == previous["revision"]:
            if change == previous:
                return "duplicate"
            raise Rejected(409, "revision_conflict")
        if previous["op"] == "withdraw" and change["op"] != "withdraw":
            raise Rejected(409, "message_withdrawn")
    events[key] = change
    conversation["events"] = [events[message_id] for message_id in sorted(events)]
    conversation["title"] = title
    data = encode(export)
    if len(events) > MAX_EVENTS or len(data) > MAX_EXPORT:
        raise Rejected(507, "conversation_capacity")
    publish(path, data)
    return "stored"


@contextmanager
def writer(directory):
    # Keep the lock file in place. The OS releases the lock when the process exits.
    with (directory / ".im-inbox.lock").open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class Inbox(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *_args):
        pass

    def reply(self, status, data):
        body = encode(data)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def grant(self):
        value = self.headers.get("Authorization", "")
        scheme, _, token = value.partition(" ")
        if scheme.lower() == "bearer" and len(token) <= 258:
            digest = hashlib.sha256(token.encode("latin-1")).digest()
            for expected, grant in self.server.grants.items():
                if hmac.compare_digest(digest, expected):
                    return grant
        raise Rejected(401, "unauthorized")

    def body(self):
        return json.loads(self.raw_body().decode("utf-8"))

    def raw_body(self):
        if self.headers.get("Transfer-Encoding") or self.headers.get_content_type() != "application/json":
            raise Rejected(415, "expected_json")
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or not re.fullmatch("[0-9]{1,9}", lengths[0]):
            raise Rejected(400, "invalid_content_length")
        size = int(lengths[0])
        if not 0 < size <= MAX_REQUEST:
            raise Rejected(413, "request_size")
        raw = self.rfile.read(size)
        if len(raw) != size:
            raise Rejected(400, "incomplete_request")
        return raw

    def store(self, *arguments):
        return update_export(self.server.directory, *arguments)

    def do_POST(self):
        try:
            if self.path != ENDPOINT:
                raise Rejected(404, "unknown_endpoint")
            grant = self.grant()
            arguments = read_event(self.body(), grant)
            try:
                status = self.store(*arguments)
            except (OSError, ValueError, TypeError, KeyError, RecursionError):
                raise Rejected(503, "unable_to_publish") from None
            self.reply(200, {"status": status})
        except Rejected as exc:
            self.reply(exc.status, {"error": exc.code})
        except TimeoutError:
            self.reply(408, {"error": "request_timeout"})
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
            self.reply(400, {"error": "invalid_event"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8181)
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    try:
        grants = load_grants(args.config)
        directory = args.directory.resolve()
        if args.config.resolve().is_relative_to(directory):
            raise ValueError("keep the sender configuration outside the indexed directory")
        directory.mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    with writer(directory), HTTPServer(("127.0.0.1", args.port), Inbox) as server:
        server.grants = grants
        server.directory = directory
        print(f"http://127.0.0.1:{server.server_port}{ENDPOINT}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
