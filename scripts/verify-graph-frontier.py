"""Compare native ANY SHORTEST to the shared frontier, preserving the full bag."""
import argparse
import json
import os
import statistics
import subprocess
from pathlib import Path


def compare(sql, label):
    digest = None
    for variant in ("native","auto"):
        result = json.loads(subprocess.check_output([args.kb, "sql","--fraud-dir",args.fraud,
            "--mode","benchmark","--repeats",str(args.repeats),"--query",sql,"--timeout-ms","90000"],
            env=dict(os.environ, KB_SQL_GRAPH=variant),timeout=180))
        expected = result["multiset_sha256"]
        if digest is not None:
            assert digest == expected, (label, digest, expected)
        digest = expected
        times = [t["elapsed_ms"] for t in result["trials"][1:]]
        print(label,variant,round(statistics.median(times),2),digest[:12],flush=True)


parser=argparse.ArgumentParser()
parser.add_argument("kb")
parser.add_argument("fraud", help="Directory from fraud-init --users 8192")
parser.add_argument("--repeats",type=int,default=3)
parser.add_argument("--campaign",action="store_true")
args=parser.parse_args()
for depth in (1,2,3,4):
    for reverse in (False,True):
        edge = "<-[:Knows]-" if reverse else "-[:Knows]->"
        compare(f"""SELECT s.seed,g.dst,g.hops FROM (VALUES (1),(1),(2),(3),(8193),(NULL::BIGINT)) s(seed)
            LEFT JOIN LATERAL GRAPH_TABLE (fraud.social
            MATCH p = ANY SHORTEST (a:Person){edge}{{1,{depth}}}(n:Person)
            WHERE a.id=s.seed COLUMNS (n.id AS dst,PATH_LENGTH(p) AS hops)) AS g ON TRUE""",
            ("reverse" if reverse else "forward")+str(depth))
if args.campaign:
    compare(Path("fixtures/federation/two-hop-shortest.sql").read_text(encoding="utf8"),"campaign")
