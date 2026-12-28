"""Optional same-UID, same-profile Linux transport for short-lived CLI clients.

Uses an abstract Unix socket (no TCP port and no persistent socket pathname).
Only authorized read operations use it; settings and writes stay with the caller.
"""
import hashlib
import json
import os
from pathlib import Path
import socket
import struct

HOME = None


def address(home):
    name = hashlib.sha256(os.fsencode(Path(home).resolve())).hexdigest()[:32]
    return f"\0heterokb-v1-{os.geteuid()}-{name}"


def local(sock):
    _, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    return uid == os.geteuid()


def readable(msg):
    if msg["method"] == "GET":
        return msg["path"] == "/v1/info"
    if msg["method"] != "POST":
        return False
    payload = json.loads(msg["body"])
    if msg["path"] == "/mcp":
        return (payload.get("method") == "tools/call"
                and payload.get("params", {}).get("name") in ("search_knowledge", "get_evidence", "recall_memories"))
    return msg["path"] == "/v1/federation" and payload.get("op") in ("list","query","traverse","notes","original")


def request(url, msg):
    if HOME is None or not readable(msg):
        return None
    from link import Relay, encode
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(1)
        try:
            client.connect(address(HOME))
            if not local(client):
                return None
        except OSError:
            return None
        client.settimeout(52)
        client.sendall(encode({"url":url,"message":msg}))
        return Relay(client).read()


async def serve(home):
    import asyncio
    from hub import Hub, require
    from link import MAX_FRAME, encode
    import network

    async def handle(reader, writer):
        try:
            require(local(writer.get_extra_info("socket")))
            size, = struct.unpack("!I", await asyncio.wait_for(reader.readexactly(4), 5))
            require(0 < size <= MAX_FRAME)
            data = json.loads(await asyncio.wait_for(reader.readexactly(size), 5))
            url, msg = data["url"], data["message"]
            require(readable(msg))
            # No new destinations or grants. Authorization is carried by each
            # request, never inherited from a previous user of the connection.
            valid = any(s.get("url") == url and (msg["path"] == "/v1/info" or (
                msg["headers"].get("authorization") == "Bearer " + s["token"] and
                msg["headers"].get("x-heterokb-host") == s["host_id"]))
                for s in Hub(home,home).sources.values())
            reply = await asyncio.wait_for(network.exchange(url,msg),50) if valid else None
            writer.write(encode(reply))
            await asyncio.wait_for(writer.drain(),5)
        except Exception:
            pass
        finally:
            writer.close()

    try:
        async with await asyncio.start_unix_server(handle, path=address(home)) as server:
            print("HKB session pool ready", flush=True)
            await server.serve_forever()
    finally:
        await asyncio.gather(*(s.close() for s in list(network._sessions.values())),return_exceptions=True)
