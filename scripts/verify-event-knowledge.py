"""Replay bounded append-only JSONL event batches into a local SQL time series.
Join the leading service in a window to a captured bulletin and a runbook.
Supply the kb CLI, the compiled SQLite process plugin and optionally an E5 model.
"""
import argparse
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile


class Bulletin(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.ignored = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "nav", "template", "noscript"}:
            self.ignored.append(tag)

    def handle_endtag(self, tag):
        if self.ignored and self.ignored[-1] == tag:
            self.ignored.pop()

    def handle_data(self, data):
        if not self.ignored and data.strip():
            self.parts.append(data.strip())


def collect(db, journal, limit=4096):
    """One writer, one append-only file per database. Offset and deltas commit together."""
    with db, journal.open("rb") as stream:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS checkpoint(pos INTEGER, high INTEGER)")
        db.execute("CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, service INTEGER, ts INTEGER, failed INTEGER)")
        db.execute("""CREATE TABLE IF NOT EXISTS windows(service INTEGER, hour INTEGER,
                      failures INTEGER, samples INTEGER, PRIMARY KEY(service,hour))""")
        pos, high = db.execute("SELECT pos,high FROM checkpoint").fetchone() or (0, -1)
        if stream.seek(0, 2) < pos:
            raise ValueError("Journal truncated. Rebuild from the complete log.")
        stream.seek(pos)
        late = inserted = 0
        for _ in range(limit):
            line = stream.readline(65537)
            if len(line) > 65536:
                raise ValueError("Oversized event")
            if not line.endswith(b"\n"):
                break
            obj = json.loads(line)
            event = (obj["id"], obj["service"], obj["ts"], obj["metrics"]["failed"])
            if any(type(x) is not int or not 0 <= x < 2**63 for x in event) or event[-1] > 1:
                raise ValueError("Invalid event")
            seq, service, ts, failed = event
            pos = stream.tell()
            if not db.execute("INSERT OR IGNORE INTO events VALUES(?,?,?,?)", event).rowcount:
                if db.execute("SELECT * FROM events WHERE id=?", (seq,)).fetchone() != event:
                    raise ValueError("Conflicting event ID")
                continue
            inserted += 1
            late += int(ts < high)
            high = max(ts, high)
            db.execute("""INSERT INTO windows VALUES(?,?,?,1) ON CONFLICT(service,hour)
                       DO UPDATE SET failures=failures+excluded.failures,samples=samples+1""",
                       (service, ts//3600, failed))
        db.execute("DELETE FROM checkpoint")
        db.execute("INSERT INTO checkpoint VALUES(?,?)", (pos, high))
        return inserted, late


SQL = """WITH leader AS (
  SELECT service,failures FROM telemetry.windows WHERE hour=$1
  ORDER BY failures DESC,service LIMIT 1
), evidence AS (
  SELECT o.filename,o.object_id,o.file_version,v.rank FROM
  VECTOR_TABLE(knowledge.chunks QUERY TEXT ($2) TOP 8) AS v
  JOIN knowledge.current_objects o ON o.object_id=v.object_id
)
SELECT l.service,l.failures,e.object_id AS bulletin,e.file_version AS revision,
       r.object_id AS runbook,r.file_version AS runbook_version
FROM leader l LEFT JOIN evidence e ON e.filename=concat('notice-',CAST(l.service AS VARCHAR),'.md')
LEFT JOIN knowledge.current_objects r ON r.filename=concat('guide-',CAST(l.service AS VARCHAR),'.md')
ORDER BY e.rank,r.start_line LIMIT 1"""


def verify(root, args):
    adapter = root / args.plugin.name
    shutil.copy2(args.plugin, adapter)
    config = {"version": 1, "connections": [{"name": "telemetry", "driver": "process",
        "plugin": {"protocol": 1, "executable": adapter.name,
                   "sha256": hashlib.sha256(adapter.read_bytes()).hexdigest(),
                   "dialect": "sqlite", "args": ["events.db"],
                   "capabilities": ["projection", "integer_filter", "ordered_limit"]},
        "tables": [{"schema": "main", "table": "windows", "name": "windows",
                    "columns": ["service","hour","failures","samples"]}]}]}
    manifest = root/"manifest.json"
    manifest.write_text(json.dumps(config), encoding="utf8")
    docs = root/"docs"
    docs.mkdir()
    journal = root/"events.jsonl"

    def call(command, *opts):
        return json.loads(subprocess.check_output([args.kb, command, "--data-dir", str(root/"library"), *opts],
            env=dict(os.environ, KB_ENGINE_MANIFEST=str(manifest)), timeout=120))

    def index():
        model = ["--model-dir", str(args.model)] if args.model else ["--embedding", "test"]
        return call("ingest", "--root", str(docs), "--extensions", "md", *model)["scan"]

    def check(service, failures, expect=True):
        result = call("sql", "--query", SQL, "--params", json.dumps([2, "payment outage incident bulletin"]))
        row, = result["rows"]
        assert (row["service"], row["failures"]) == (service, failures), row
        if not expect:
            assert row["bulletin"] is None, row
            return
        for key, version in [("runbook", "runbook_version"), ("bulletin", "revision")]:
            item = call("evidence", "--object-id", row[key], "--file-version", str(row[version]))
            assert item["status"] == "current" and f"service {service}" in item["text"]
        print(service, failures, "verified notice revision", row["revision"])

    def notice(service, update=""):
        page = Bulletin()
        page.feed(f"<nav>unrelated</nav><article>Payment outage incident bulletin for service {service}. {update}</article><script>ignored</script>")
        page.close()
        assert len(page.parts) == 1
        (docs/f"notice-{service}.md").write_text(f"https://status.example.invalid/{service}\n\n"+page.parts[0], encoding="utf8")

    def event(seq, service, ts=7201):
        return json.dumps({"id": seq,"service": service,"ts": ts,"metrics":{"failed":1}}).encode()+b"\n"

    for i in (1, 2):
        notice(i)
        (docs/f"guide-{i}.md").write_text(f"Recovery plan for service {i}: inspect the queue.",encoding="utf8")
    for i in range(12):
        (docs/f"other-{i}.md").write_text(f"Office relocation and lunch schedule {i}.", encoding="utf8")
    assert index()["added"] == 16
    db = sqlite3.connect(root/"events.db")
    try:
        journal.write_bytes(event(1,1)+event(2,2)+event(3,1)+event(4,2,10800)+event(3,1)+event(5,2)[:9])
        assert collect(db,journal)==(4,0)
        assert collect(db,journal)==(0,0)
        check(1,2)
        with journal.open("ab") as f:
            f.write(event(5,2)[9:]+event(6,2))
        assert collect(db,journal)==(2,2)
        check(2,3)
        notice(2,"Restored.")
        check(2,3,False)
        assert index()["updated"] == 1
        check(2,3)
        with journal.open("ab") as f:
            f.write(event(7,1)+event(6,1))
        try:
            collect(db,journal)
        except ValueError as error:
            assert "Conflicting" in str(error)
        else:
            raise AssertionError("Conflicting duplicate accepted")
        assert db.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 6
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("kb",type=Path)
    parser.add_argument("plugin",type=Path)
    parser.add_argument("--model",type=Path)
    with tempfile.TemporaryDirectory() as temp:
        verify(Path(temp),parser.parse_args())
