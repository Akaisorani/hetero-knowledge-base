"""Rendezvous and opaque byte relay. Python 3.8+, cryptography for automatic server registration."""
import argparse
import base64
import re
import time
import asyncio
import hashlib
import hmac
import json
import os
from pathlib import Path

MAX_CONNECTIONS = 32
MAX_BYTES = 64 * 1024 * 1024


def route_id(public):
    return base64.b32encode(hashlib.sha256(public).digest()[:16]).decode().rstrip("=")


def short_id(route):
    return "%012d" % (int.from_bytes(hashlib.sha256(route.encode("ascii")).digest()[:8],"big")%10**12)


def verify_host(nonce, route, role, mac):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives import hashes
    point, proof = map(bytes.fromhex, mac.split("."))
    if len(point)!=33 or route_id(point)!=route:
        raise ValueError()
    public=ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(),point)
    try:
        public.verify(proof, b"heterokb-link-2"+nonce+role.encode(),ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        raise ValueError() from None


class Gateway:
    def __init__(self, routes, automatic=False):
        self.automatic=automatic
        self.minute=0
        self.traffic=0
        self.attempts={}
        self.routes = routes
        self.pending = {}
        self.active = 0
        self.controls = {}

    async def authenticate(self, reader, writer):
        nonce = os.urandom(32)
        writer.write(nonce)
        line = (await reader.readline()).rstrip(b"\n")
        route, role, mac = line.decode("ascii").split(" ")
        if self.automatic:
            if role=="resolve" and mac=="v1" and re.fullmatch("[0-9]{12}",route):
                matches=[ident for ident in self.controls if short_id(ident)==route]
                writer.write(((matches[0] if len(matches)==1 else "-")+"\n").encode())
                await writer.drain()
                return None,None
            if not re.fullmatch("[A-Z2-7]{26}",route):
                raise ValueError()
            if role=="client" and route in self.controls and mac=="connect":
                return route, role
            if role=="control" or re.fullmatch(r"host\.[0-9a-f]{32}",role):
                verify_host(nonce,route,role,mac)
                return route,role
            raise ValueError()
        client_slot = role.startswith("client-") and role in self.routes.get(route,{})
        if not client_slot and (role not in ("host", "client", "control") and not (role.startswith("host.") and len(role)==37)) or route not in self.routes:
            raise ValueError()
        key = bytes.fromhex(self.routes[route][role if client_slot or role=="client" else "host"])
        expected = hmac.new(key, nonce + (route + "/" + role).encode(), hashlib.sha256)
        if not hmac.compare_digest(expected.hexdigest(), mac):
            raise ValueError()
        return route, "client" if client_slot else role

    async def control(self, route, reader, writer):
        old = self.controls.get(route)
        self.controls[route] = writer
        if old:
            old.close()
        try:
            writer.write(b"OK\n")
            # A client may have arrived before the first control connection.
            if (route, "client") in self.pending:
                writer.write(b"host\n")
            while True:
                if await asyncio.wait_for(reader.readline(), 40) != b"ping\n":
                    break
                writer.write(b"pong\n")
                await writer.drain()
        finally:
            if self.controls.get(route) is writer:
                del self.controls[route]

    async def handle(self, reader, writer):
        addr=writer.get_extra_info("peername")[0]
        minute=int(time.monotonic()/60)
        if minute!=self.minute:
            self.attempts.clear()
            self.minute=minute
            self.traffic=0
        if len(self.attempts)<4096 or addr in self.attempts:
            self.attempts[addr]=self.attempts.get(addr,0)+1
        if self.active >= MAX_CONNECTIONS or self.attempts.get(addr,999)>240:
            writer.close()
            return
        self.active += 1
        try:
            route, role = await asyncio.wait_for(self.authenticate(reader, writer), 6)
            if not route:
                return
            if role == "control":
                return await self.control(route, reader, writer)
            if role.startswith("host."):
                route, role = (route, role), "host"
                if (route, "client") not in self.pending:
                    return
            elif role == "client" and route in self.controls:
                ticket = "host." + os.urandom(16).hex()
                self.controls[route].write((ticket+"\n").encode())
                route = (route, ticket)
            other = "client" if role == "host" else "host"
            peer = self.pending.pop((route, other), None)
            if peer is None:
                key = route, role
                if key in self.pending:
                    return
                matched = asyncio.Event()
                finished = asyncio.Event()
                self.pending[key] = reader, writer, matched, finished
                try:
                    await asyncio.wait_for(matched.wait(), 25)
                    await asyncio.wait_for(finished.wait(), 3605)
                finally:
                    if self.pending.get(key, (None,))[0] is reader:
                        del self.pending[key]
                return

            other_reader, other_writer, matched, finished = peer
            matched.set()
            try:
                writer.write(b"OK\n")
                other_writer.write(b"OK\n")
                tasks = [asyncio.create_task(self.pump(reader, other_writer)),
                         asyncio.create_task(self.pump(other_reader, writer))]
                try:
                    await asyncio.wait(tasks, timeout=3600, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
            finally:
                finished.set()
        except (ValueError, OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
            pass
        finally:
            self.active -= 1
            writer.close()

    async def pump(self,reader, writer):
        remaining = MAX_BYTES
        while remaining:
            data = await asyncio.wait_for(reader.read(min(32768, remaining)), 100)
            if not data:
                return
            minute=int(time.monotonic()/60)
            if minute!=self.minute:
                self.minute=minute
                self.traffic=0
                self.attempts.clear()
            self.traffic+=len(data)
            if self.traffic>16*1024*1024:
                return
            writer.write(data)
            await asyncio.wait_for(writer.drain(), 20)
            remaining -= len(data)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("routes", type=Path,nargs="?")
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=38763)
    args = parser.parse_args()
    routes = json.loads(args.routes.read_text()) if args.routes else {}
    for entry in routes.values():
        if not {"host","client"}.issubset(entry) or any(len(bytes.fromhex(k)) != 32 for k in entry.values()):
            raise ValueError("invalid route keys")
    server = await asyncio.start_server(Gateway(routes,not args.routes).handle, args.bind, args.port, limit=4096)
    print("gateway ready", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
