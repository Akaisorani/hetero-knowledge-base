"""Use only an isolated lab prepared by bench-modal-public.py graph and hybrid."""

import json
import os
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

kb = Path(sys.argv[1]).resolve()
lab = Path(sys.argv[2]).resolve()
sql = """WITH seeds AS (SELECT DISTINCT user_id FROM fraud.user_behavior WHERE user_id BETWEEN 1 AND 50)
 SELECT s.user_id, COUNT(DISTINCT g.dst) AS n,SUM(g.hops) AS total
 FROM seeds s CROSS JOIN LATERAL GRAPH_TABLE (fraud.social MATCH p = ANY SHORTEST
 (a:Person)-[:Knows]->{1,3}(n:Person) WHERE a.id=s.user_id COLUMNS (n.id AS dst,PATH_LENGTH(p) AS hops)) AS g
 WHERE s.user_id<>g.dst GROUP BY s.user_id ORDER BY s.user_id LIMIT 50"""
env = dict(os.environ, KB_ENGINE_MANIFESTS="[]")
env.pop("KB_SQL_LEARNING", None)
with tempfile.TemporaryDirectory(dir=lab) as tmp:
    data = Path(tmp) / "workspace"
    shutil.copytree(
        lab / "pages-index", data, ignore=shutil.ignore_patterns("plan-feedback*")
    )
    db = data / "plan-feedback.sqlite3"

    def report(q=sql, mode="costed", off=False):
        return json.loads(
            subprocess.check_output(
                [
                    kb,
                    "sql",
                    "--query",
                    q,
                    "--data-dir",
                    data,
                    "--fraud-dir",
                    lab / "snb",
                    "--mode",
                    mode,
                ],
                env=dict(env, KB_SQL_LEARNING="off") if off else env,
                timeout=60,
            )
        )

    report(mode="plan")
    base = report(off=True)
    assert len(base["rows"]) == 50 and not db.exists()
    for i in range(12):
        reply = report()
        assert reply["rows"] == base["rows"]
        opts = reply["optimization"]
        plan = opts[opts["selected"]]
        history = plan["feedback"]["history"]
        assert history["samples"] < 3 or history["median_rows"] == 50
        print(
            i,
            opts["selected"],
            plan["estimated_us"],
            plan["feedback"]["predicted_us"],
            history["samples"],
            round(reply["elapsed_ms"], 2),
            flush=True,
        )
    assert (
        report(sql.replace("AND 50", "AND 49"))["optimization"]["global"]["feedback"][
            "history"
        ]["samples"]
        == 0
    )
    with closing(sqlite3.connect(db)) as c:
        rows = c.execute(
            "select plan,elapsed,output,boundary from observations where output=50"
        ).fetchall()
        assert len(rows) == 12 and all(len(r[0]) == 64 for r in rows)
        print("median execution us", statistics.median(r[1] for r in rows))
    assert b"fraud.user_behavior" not in db.read_bytes()
