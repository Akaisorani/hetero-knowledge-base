"""Produce a table.optimizer suggestion using PostgreSQL's own estimated access paths.

psql uses PG* variables or a service file. No EXPLAIN ANALYZE, data sampling, DSN
serialization or change to the manifest. All binding permissions remain off.
"""
import argparse
import json
import math
import re
import subprocess


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("relation", help="schema.table")
    cli.add_argument("keys", nargs="+", help="BIGINT join columns")
    cli.add_argument("--psql", default="psql")
    cli.add_argument("--scan-us", required=True, type=int, help="calibrated server scan time")
    cli.add_argument("--rtt-us", required=True, type=int)
    cli.add_argument("--bandwidth-mib-s", required=True, type=int)
    args = cli.parse_args()
    names = args.relation.split(".")
    if len(names) != 2 or not all(re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", name)
                                  for name in names + args.keys):
        cli.error("use lower-case SQL identifiers")
    if min(args.scan_us, args.bandwidth_mib_s) < 1 or args.rtt_us < 0:
        cli.error("invalid link or calibration parameters")
    schema, table = names

    def query(sql):
        p = subprocess.run([args.psql, "-X", "-A", "-t", "-w", "-v", "ON_ERROR_STOP=1",
                            "-c", sql], check=True, timeout=15, capture_output=True)
        return json.loads(p.stdout)

    def plan(where=""):
        return query(f'EXPLAIN (FORMAT JSON) SELECT * FROM "{schema}"."{table}" {where}')[0]["Plan"]

    base = plan()
    rows = base["Plan Rows"]
    stats = query("SELECT json_object_agg(attname,n_distinct) FROM pg_stats "
                  f"WHERE schemaname='{schema}' AND tablename='{table}' AND NOT inherited")
    keys = {}
    for key in args.keys:
        if not stats or not stats.get(key) or not rows:
            cli.error("statistics unavailable, check column name and ANALYZE")
        ndv = stats[key]
        path = plan(f'WHERE "{key}"=1')
        cost = path["Total Cost"]
        key_info = {"distinct": min(rows, max(1, round(-ndv * rows if ndv < 0 else ndv))),
                    "allow_bind": False}
        if cost < base["Total Cost"] and "Index" in json.dumps(path):
            key_info["lookup_us"] = max(1, math.ceil(args.scan_us * cost / base["Total Cost"]))
        keys[key] = key_info
    print(json.dumps(dict(rows=rows, scan_us=args.scan_us, rtt_us=args.rtt_us,
                          bandwidth_mib_s=args.bandwidth_mib_s, max_bind_keys=2048, keys=keys), indent=2))


if __name__ == "__main__":
    main()
