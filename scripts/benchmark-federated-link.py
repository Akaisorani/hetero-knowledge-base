"""Measure synthetic PostgreSQL TCP payload, including startup and protocol framing.

Requires the disposable loopback kbtest cluster used in the federation benchmark.
Only counts bytes. No packet capture or DSN logging. Not for production connections.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import statistics

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "federation"


class Link:
    def __init__(self, port, rtt_ms, rate):
        self.port = port
        self.delay = rtt_ms / 2000
        self.rate = rate * 1024**2
        self.clear()

    def clear(self):
        self.sent = [0, 0]
        self.sessions = 0
        self.failed = False

    async def pump(self, reader, writer, direction):
        # Schedule arrivals by serialization time. Don't charge a new RTT
        # for every packet. Limit the queue to twice a bandwidth-delay product.
        loop = asyncio.get_running_loop()
        due = loop.time()
        outstanding = set()
        try:
            while data := await reader.read(64 * 1024):
                self.sent[direction] += len(data)
                due = max(due, loop.time() + self.delay) + len(data) / self.rate
                handle = loop.call_at(due, writer.write, data)
                outstanding.add(handle)
                loop.call_at(due, outstanding.discard, handle)
                if due - loop.time() > max(2*self.delay, 0.05):
                    await asyncio.sleep(due - loop.time() - self.delay)
                    await writer.drain()
            await asyncio.sleep(max(0, due-loop.time()) + 0.002)
            await writer.drain()
            if writer.can_write_eof():
                writer.write_eof()
        finally:
            for handle in outstanding:
                handle.cancel()

    async def forward(self, reader, writer):
        self.sessions += 1
        db = None
        try:
            server, db = await asyncio.open_connection("127.0.0.1", self.port)
            await asyncio.gather(self.pump(reader, db, 0), self.pump(server, writer, 1))
        except ConnectionError:
            # tokio-postgres may close immediately after consuming the result.
            pass
        except Exception:
            self.failed = True
        finally:
            writer.close()
            if db:
                db.close()


async def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--kb", required=True)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--rtt-ms", type=int, default=30)
    parser.add_argument("--mib-s", type=int, default=12)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if min(args.repeats, args.mib_s) < 1 or not 0 <= args.rtt_ms <= 1000:
        parser.error("invalid link or repeat count")
    cases = json.loads((FIX / "cases.json").read_text())
    manifest = json.loads((FIX / "campaign.json").read_text())
    for conn in manifest["connections"]:
        for t in conn["tables"]:
            t["optimizer"].update(rtt_us=args.rtt_ms*1000, bandwidth_mib_s=args.mib_s)
    new = args.work / "link-new.json"
    new.write_text(json.dumps(manifest))
    for conn in manifest["connections"]:
        for t in conn["tables"]:
            t.pop("optimizer")
    old = args.work / "link-old.json"
    old.write_text(json.dumps(manifest))
    link = Link(args.port, args.rtt_ms, args.mib_s)
    async with await asyncio.start_server(link.forward, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        env = dict(os.environ, KB_TEST_POSTGRES_DSN=f"host=127.0.0.1 port={port} user=kbtest dbname=postgres sslmode=disable",
                   KB_SQL_PUSHDOWN="on", KB_SQL_ADAPTIVE="on")
        env.pop("KB_ENGINE_MANIFESTS", None)
        results = {}
        for name in ("selective", "graph", "trend", "months", "islands"):
            expected = None
            series = results[name] = {"old": [], "new": []}
            for i in range(args.repeats):
                versions = [("old", old, args.baseline), ("new", new, args.kb)]
                for label, config, exe in versions[::(-1 if i%2 else 1)]:
                    link.clear()
                    env["KB_ENGINE_MANIFEST"] = str(config)
                    process = await asyncio.create_subprocess_exec(
                        exe, "sql", "--fraud-dir", str(args.work / "fraud"), "--query", cases[name],
                        "--timeout-ms", "90000", env=env,
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                    stdout, stderr = await asyncio.wait_for(process.communicate(), 100)
                    await asyncio.sleep(link.delay * 2 + 0.1)
                    if link.failed or process.returncode or not link.sessions:
                        raise RuntimeError(stderr.decode("utf8", errors="replace")[:400])
                    report = json.loads(stdout)
                    if expected is None:
                        expected = report["rows"]
                    if report["rows"] != expected:
                        raise RuntimeError("ordered rows differ for " + name)
                    series[label].append(dict(ms=round(report["elapsed_ms"], 2),
                                              sessions=link.sessions, up=link.sent[0], down=link.sent[1]))
            print(name, {label: {key: statistics.median(x[key] for x in trials)
                                  for key in trials[0]} for label, trials in series.items()}, flush=True)
            (args.work / "link-results.json").write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    asyncio.run(run())
