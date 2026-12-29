"""Persistent HTTP IM v1 sender. Enqueue before acknowledging an upstream callback."""

import argparse
from contextlib import closing
from http.client import HTTPConnection, HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import sqlite3
import time
from urllib.parse import urlsplit

if __package__:
    from .stream import inbox
else:
    from stream import inbox


def _open(state_dir):
    path = Path(state_dir)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(path / "outbox.sqlite3")
    db.execute("PRAGMA synchronous=FULL")
    db.execute("""CREATE TABLE IF NOT EXISTS delivery (
        id INTEGER PRIMARY KEY AUTOINCREMENT, event BLOB UNIQUE NOT NULL,
        blocked INTEGER
    )""")
    return db


def enqueue(state_dir, event):
    """Validate locally, then persist the original wire event for exact replay."""
    raw = inbox.encode(event)
    if len(raw) > inbox.MAX_REQUEST:
        raise ValueError("IM request too large")
    grant = inbox.source_key(event["source"]), {inbox.room_key(event["conversation"])}
    inbox.read_event(event, grant)
    with closing(_open(state_dir)) as db, db:
        db.execute("INSERT OR IGNORE INTO delivery(event) VALUES (?)", (raw,))


def _post(url, token, payload):
    # Never follow redirects or forward a sender token to an HTTP proxy.
    endpoint = urlsplit(url)
    local = endpoint.scheme == "http" and endpoint.hostname in ("127.0.0.1", "::1", "localhost")
    if (not token or not endpoint.hostname or (not local and endpoint.scheme != "https")
            or endpoint.username is not None or endpoint.password is not None
            or endpoint.query or endpoint.fragment or not endpoint.path.endswith(inbox.ENDPOINT)):
        raise ValueError("expected a token and a loopback or HTTPS IM v1 endpoint")
    transport = HTTPConnection if local else HTTPSConnection
    with closing(transport(endpoint.hostname, endpoint.port, timeout=10)) as connection:
        connection.request("POST", endpoint.path, payload, {
            "Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        with connection.getresponse() as response:
            if response.status == 200:
                data = json.loads(response.read(4096))
                if isinstance(data, dict) and data.get("status") in ("stored", "duplicate", "stale"):
                    return 200
                raise ValueError("unexpected IM acknowledgement")
            return response.status


def flush(state_dir, url, token, *, limit=256, retry_blocked=False):
    """Drain a bounded batch. Network failures leave all unacknowledged rows intact."""
    sent = 0
    error = None
    with closing(_open(state_dir)) as db:
        if retry_blocked:
            with db:
                db.execute("UPDATE delivery SET blocked=NULL")
        for _ in range(limit):
            row = db.execute("SELECT id,event FROM delivery WHERE blocked IS NULL ORDER BY id LIMIT 1").fetchone()
            if row is None:
                break
            seq, payload = row
            try:
                code = _post(url, token, payload)
            except (HTTPException, OSError, json.JSONDecodeError):
                error = "connection"
                break
            with db:
                if code == 200:
                    db.execute("DELETE FROM delivery WHERE id=?", (seq,))
                    sent += 1
                elif code in (400, 409, 413, 415):
                    db.execute("UPDATE delivery SET blocked=? WHERE id=?", (code, seq))
                else:
                    error = code
                    break
        total, blocked = db.execute("SELECT COUNT(*), COUNT(blocked) FROM delivery").fetchone()
        return dict(sent=sent, pending=total - blocked, blocked=blocked, error=error)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("enqueue").add_argument("event", type=Path)
    send = commands.add_parser("send")
    send.add_argument("--endpoint", default="http://127.0.0.1:8181/v1/im/events")
    send.add_argument("--token-env", default="HETEROKB_IM_TOKEN")
    send.add_argument("--watch", action="store_true")
    send.add_argument("--retry-blocked", action="store_true")
    args = parser.parse_args()
    if args.command == "enqueue":
        enqueue(args.state, json.loads(args.event.read_bytes()))
        return 0
    delay = 1
    retry = args.retry_blocked
    while True:
        report = flush(args.state, args.endpoint, os.environ.get(args.token_env), retry_blocked=retry)
        retry = False
        if report["error"] or report["sent"] or report["blocked"] or not args.watch:
            print(json.dumps(report), flush=True)
        if not args.watch:
            return int(bool(report["error"] or report["blocked"] or report["pending"]))
        if report["error"]:
            time.sleep(delay)
            delay = min(delay * 2, 60)
        else:
            delay = 1
            if not report["pending"]:
                time.sleep(1)


if __name__ == "__main__":
    raise SystemExit(main())
