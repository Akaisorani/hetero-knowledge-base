"""Handwritten PG 17.2 controls. Never load submissions, prompts or grading keys.

From the repo root in PowerShell:
    $env:PYTHONPATH=(Resolve-Path .local/kernel-full/deps).Path
    python -B scripts/kernel-trials/community/controls.py --output .local/first-controls.json
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import argparse
import json
import os
import sys

import psycopg

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
from pg_blind_replay import cluster


def check(condition, observed):
    if not condition:
        raise AssertionError(observed)
    return observed


def rows(db, sql):
    return db.execute(sql).fetchall()


def scalar(db, sql):
    return db.execute(sql).fetchone()[0]


def error(db, sql, state):
    try:
        with db.transaction():
            db.execute(sql)
    except psycopg.Error as exc:
        return check(exc.sqlstate == state, exc.sqlstate)
    raise AssertionError(f"expected SQLSTATE {state}")


def S3(db):
    full = " ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING"

    def ends(asc, desc):
        return rows(db, f"""
            SELECT last_value(q) OVER (ORDER BY pos{asc}),
                   last_value(q) OVER (ORDER BY pos DESC{desc})
            FROM (VALUES (1,11),(2,37),(3,14)) t(pos,q) ORDER BY pos""")

    a, b, c = ends("", ""), ends(full, ""), ends(full, full)
    return check(a == [(11, 11), (37, 37), (14, 14)] and b[1] == (14, 37)
                 and c == [(14, 11)] * 3, dict(default=a, full_asc=b, full_both=c))


def S4(db):
    def series(zone, explicit):
        db.execute(f"SET TIME ZONE '{zone}'")
        fourth = ", 'America/New_York'" if explicit else ""
        return rows(db, f"""
            SELECT (x AT TIME ZONE 'America/New_York')::text,
                   extract(epoch FROM x - lag(x) OVER (ORDER BY x))::int
            FROM generate_series('2024-03-09 00:00 America/New_York'::timestamptz,
                                 '2024-03-11 00:00 America/New_York'::timestamptz,
                                 '1 day'::interval{fourth}) AS s(x) ORDER BY x""")

    a, b, c = series("UTC", False), series("America/New_York", False), series("UTC", True)
    expected = [("2024-03-09 00:00:00", None), ("2024-03-10 00:00:00", 86400),
                ("2024-03-11 00:00:00", 82800)]
    return check(a == expected[:2] and b == c == expected,
                 dict(utc=a, new_york=b, utc_explicit_new_york=c, columns=["local", "step_s"]))


def S5(db):
    result = rows(db, """
        SELECT p.id, count(*), count(c.pid), count(c.note),
               coalesce(json_agg(c.note), '[]'),
               coalesce(json_agg(c.note) FILTER (WHERE c.pid IS NOT NULL), '[]')
        FROM (VALUES (1),(2)) p(id) LEFT JOIN (VALUES (2,NULL::text)) c(pid,note)
        ON p.id=c.pid GROUP BY p.id ORDER BY p.id""")
    return check(result == [(1, 1, 0, 0, [None], []), (2, 1, 1, 0, [None], [None])],
                 dict(columns=["id", "rows", "matches", "notes", "before", "after"], rows=result))


def S6(db):
    values = rows(db, """
        SELECT d::text, extract(year FROM d)::int, extract(isoyear FROM d)::int,
               extract(week FROM d)::int
        FROM (VALUES (date '2024-01-01'),('2024-12-30'),('2025-01-01'),
                     ('2020-12-31'),('2021-01-01'),('2021-01-04')) t(d) ORDER BY d""")
    return check([r[1:] for r in values] == [(2020, 2020, 53), (2021, 2020, 53),
                 (2021, 2021, 1), (2024, 2024, 1), (2024, 2025, 1), (2025, 2025, 1)],
                 dict(columns=["date", "year", "isoyear", "week"], rows=values))


def plan(db, sql):
    return scalar(db, "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql)[0]["Plan"]


def walk(node):
    yield node
    for child in node.get("Plans", []):
        yield from walk(child)


def O3(db):
    db.execute("CREATE TABLE dispatch(id int PRIMARY KEY, parent_id int)")
    db.execute("INSERT INTO dispatch SELECT i,i-1 FROM generate_series(1,20000) i")
    db.execute("ANALYZE dispatch")

    def observe(mode):
        sql = f"""WITH d AS {mode} (SELECT id, parent_id FROM dispatch)
                  SELECT p.id FROM d c JOIN d p ON p.id=c.parent_id WHERE c.id=4709"""
        root = plan(db, sql)
        return dict(rows=rows(db, sql), cte_scans=sum(n["Node Type"] == "CTE Scan" for n in walk(root)),
                    index_conditions=[n["Index Cond"] for n in walk(root) if "Index Cond" in n],
                    filtered=sum(n.get("Rows Removed by Filter", 0) for n in walk(root)),
                    shared_hits_plus_reads=root["Shared Hit Blocks"] + root["Shared Read Blocks"])

    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        before, after = observe(""), observe("NOT MATERIALIZED")
    return check(before["rows"] == after["rows"] == [(4708,)] and before["cte_scans"] == 2
                 and before["filtered"] >= 19999 and after["cte_scans"] == 0
                 and len(after["index_conditions"]) == 2, dict(before=before, after=after))


def O4(db):
    db.execute("CREATE TABLE meter_log(d date, meter int) PARTITION BY RANGE(d)")
    db.execute("""CREATE TABLE jan PARTITION OF meter_log
                  FOR VALUES FROM ('2025-01-01') TO ('2025-02-01')""")
    db.execute("INSERT INTO jan SELECT '2025-01-01', i%2 FROM generate_series(1,1000) i")
    db.execute("CREATE TABLE feb (LIKE meter_log)")
    db.execute("INSERT INTO feb SELECT '2025-02-01', i%100 FROM generate_series(1,9000) i")
    db.execute("ANALYZE jan")
    db.execute("ANALYZE feb")
    db.execute("""ALTER TABLE meter_log ATTACH PARTITION feb
                  FOR VALUES FROM ('2025-02-01') TO ('2025-03-01')""")

    def observe():
        db.execute("SELECT pg_stat_force_next_flush()")
        inherited = scalar(db, """SELECT max(n_distinct) FROM pg_stats
            WHERE tablename='meter_log' AND inherited AND attname='meter'""")
        manual, auto = db.execute("""SELECT last_analyze IS NOT NULL, last_autoanalyze IS NOT NULL
            FROM pg_stat_all_tables WHERE relid='meter_log'::regclass""").fetchone()
        root = plan(db, "SELECT meter, count(*) FROM meter_log GROUP BY meter")
        return dict(inherited_distinct=inherited, has_last_analyze=manual, has_last_autoanalyze=auto,
                    estimated_groups=root["Plan Rows"], actual_groups=root["Actual Rows"])

    leaves = rows(db, """SELECT tablename, n_distinct FROM pg_stats
        WHERE tablename IN ('jan','feb') AND attname='meter' AND NOT inherited ORDER BY 1""")
    before = observe()
    db.execute("ANALYZE meter_log")
    after = observe()
    return check(leaves == [("feb", 100), ("jan", 2)] and before["inherited_distinct"] is None
                 and not before["has_last_analyze"] and after["inherited_distinct"] == 100
                 and after["has_last_analyze"] and not after["has_last_autoanalyze"]
                 and before["estimated_groups"] != 100 and after["estimated_groups"] == 100
                 and before["actual_groups"] == after["actual_groups"] == 100,
                 dict(manually_analyzed_leaves=leaves, before=before, after=after))


def O5(db):
    db.execute("""CREATE TABLE sample_history AS
        SELECT CASE WHEN i>1 THEN date '1950-01-01'+i END AS taken_at
        FROM generate_series(1,20000) i""")
    db.execute("CREATE INDEX sample_recent ON sample_history(taken_at DESC NULLS LAST)")
    db.execute("ANALYZE sample_history")

    def observe(order):
        sql = f"SELECT taken_at FROM sample_history ORDER BY taken_at DESC {order} LIMIT 12"
        root = plan(db, sql)
        return dict(dates=[d.isoformat() if d else None for d, in rows(db, sql)],
                    nodes=[n["Node Type"] for n in walk(root)],
                    indexes=[n["Index Name"] for n in walk(root) if "Index Name" in n])

    before, after = observe(""), observe("NULLS LAST")
    return check(before["dates"] == [None] + after["dates"][:11] and all(after["dates"])
                 and "Sort" in before["nodes"] and "Sort" not in after["nodes"]
                 and after["indexes"] == ["sample_recent"], dict(before=before, after=after))


def O6(db):
    def observe(table, predicate):
        def size():
            return scalar(db, f"SELECT pg_relation_size('{table}')")

        db.execute(f"""CREATE TABLE {table} AS
            SELECT i, repeat('a',100) AS payload FROM generate_series(1,20000) i""")
        # CTAS may leave preallocated empty pages even before any DELETE.
        db.execute(f"VACUUM {table}")
        db.execute(f"DELETE FROM {table} WHERE {predicate}")
        before = size()
        db.execute(f"VACUUM {table}")
        after = size()
        retained = scalar(db, f"SELECT count(*) FROM {table}")
        db.execute(f"INSERT INTO {table} SELECT i,repeat('b',100) FROM generate_series(20001,30000) i")
        return dict(retained=retained, before_bytes=before, vacuum_bytes=after, refill_bytes=size())

    a = observe("scattered", "i%10 BETWEEN 1 AND 7")
    b = observe("tail", "i>6000")
    return check(a["retained"] == b["retained"] == 6000
                 and a["before_bytes"] == a["vacuum_bytes"] == a["refill_bytes"]
                 and b["vacuum_bytes"] < b["refill_bytes"] < b["before_bytes"],
                 dict(scattered=a, tail=b, refill_rows=10000))


def D3(db, connect):
    db.execute("CREATE TABLE parcel(sku text, channel text, qty int)")
    db.execute("CREATE UNIQUE INDEX parcel_web ON parcel(sku) WHERE channel='web'")
    original = """PREPARE put(text,text,int,text) AS INSERT INTO parcel VALUES($1,$2,$3)
        ON CONFLICT(sku) WHERE channel=$4 DO UPDATE SET qty=excluded.qty"""
    db.execute(original)
    for i in range(5):
        db.execute(f"EXECUTE put('s{i}','web',1,'web')")
    custom = scalar(db, "SELECT custom_plans FROM pg_prepared_statements WHERE name='put'")
    sixth = error(db, "EXECUTE put('s5','web',1,'web')", "42P10")
    with connect() as other:
        other.execute("SET plan_cache_mode=force_generic_plan")
        other.execute(original)
        generic = error(other, "EXECUTE put('s5','web',1,'web')", "42P10")
        other.execute("""PREPARE fixed(text,text,int) AS INSERT INTO parcel VALUES($1,$2,$3)
            ON CONFLICT(sku) WHERE channel='web' DO UPDATE SET qty=excluded.qty""")
        for qty in (2, 3):
            other.execute(f"EXECUTE fixed('s0','web',{qty})")
            other.execute(f"EXECUTE fixed('s0','shop',{qty})")
    with connect() as other:
        other.execute("SET plan_cache_mode=force_custom_plan")
        other.execute(original)
        forced = other.execute("EXECUTE put('s5','web',1,'web')").rowcount
    result = rows(db, "SELECT channel,qty FROM parcel WHERE sku='s0' ORDER BY channel,qty")
    return check(custom == 5 and forced == 1 and result == [("shop", 2), ("shop", 3), ("web", 3)],
                 dict(custom_plans=custom, sixth=sixth, generic_first=generic,
                      forced_custom_rows=forced, fixed_generic_s0=result))


def D4(db, connect):
    db.execute("""CREATE TABLE tag_book(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                                        tag text UNIQUE NOT NULL)""")
    put = "INSERT INTO tag_book(tag) VALUES('peach') RETURNING id"
    read = "SELECT id FROM tag_book WHERE tag='peach'"
    get = f"""WITH made AS (INSERT INTO tag_book(tag) VALUES('peach')
                    ON CONFLICT(tag) DO NOTHING RETURNING id)
              SELECT id FROM made UNION ALL {read} LIMIT 1"""
    with connect() as other, ThreadPoolExecutor(max_workers=1) as worker:
        def race(action):
            db.execute("TRUNCATE tag_book")
            db.execute("BEGIN")
            first = scalar(db, put)
            try:
                future = worker.submit(rows, other, get)
                deadline = monotonic() + 5
                while not scalar(db, f"""SELECT pg_backend_pid() =
                                     ANY(pg_blocking_pids({other.info.backend_pid}))"""):
                    if monotonic() > deadline or future.done():
                        raise RuntimeError("second session did not block")
                    sleep(0.01)
                db.execute(action)
            finally:
                db.rollback()
            got = future.result(timeout=5)
            fresh = scalar(other, read)
            ok = (not got and fresh == first) if action == "COMMIT" else (
                got == [(fresh,)] and fresh != first)
            return check(ok, dict(first_id=first, blocked=True, returned=got, new_statement=fresh))

        isolation = scalar(other, "SHOW transaction_isolation")
        existing = scalar(db, put)
        returned = rows(other, get)
        return check(isolation == "read committed" and returned == [(existing,)],
                     dict(isolation=isolation, committed_before=returned,
                          commit_while_waiting=race("COMMIT"), rollback_while_waiting=race("ROLLBACK")))


def D5(db):
    db.execute("CREATE TABLE depot(id int PRIMARY KEY)")
    db.execute("INSERT INTO depot VALUES(7)")
    db.execute("""CREATE TABLE bin(depot_id int REFERENCES depot(id)
                  DEFERRABLE INITIALLY DEFERRED, mark text)""")
    add = "INSERT INTO bin VALUES(7,'ok')"
    alter = "ALTER TABLE bin ALTER COLUMN mark SET NOT NULL"
    flush = "SET CONSTRAINTS ALL IMMEDIATE"
    pending = error(db, add + "; " + alter, "55006")
    with db.transaction():
        db.execute(add)
        db.execute(flush)
        db.execute(alter)
    persisted = rows(db, "SELECT * FROM bin")
    with db.transaction(force_rollback=True):
        db.execute("INSERT INTO bin VALUES(8,'ok')")
        invalid = error(db, flush, "23503")
    null_mark = error(db, "INSERT INTO bin VALUES(7,NULL)", "23502")
    return check(persisted == [(7, "ok")], dict(pending=pending, committed=persisted,
                 missing_parent=invalid, null_mark=null_mark))


def D6(db):
    db.execute("CREATE TABLE team(id int PRIMARY KEY)")
    db.execute("CREATE TABLE task(id int PRIMARY KEY, team_id int REFERENCES team(id) ON DELETE SET NULL)")
    db.execute("INSERT INTO team VALUES(1),(2)")
    empty = error(db, "TRUNCATE team", "0A000")
    db.execute("INSERT INTO task VALUES(11,1),(12,2),(13,NULL)")
    populated = error(db, "TRUNCATE team", "0A000")

    def snapshot():
        return dict(teams=scalar(db, "SELECT count(*) FROM team"),
                    tasks=rows(db, "SELECT * FROM task ORDER BY id"))

    before = snapshot()
    with db.transaction(force_rollback=True):
        db.execute("DELETE FROM team")
        after = snapshot()
    restored = snapshot() == before
    return check(before == dict(teams=2, tasks=[(11, 1), (12, 2), (13, None)])
                 and after == dict(teams=0, tasks=[(11, None), (12, None), (13, None)]) and restored,
                 dict(truncate_empty=empty, truncate_populated=populated, before=before,
                      after_delete=after, restored=restored))


def output_path(description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--output", type=Path, required=True, help="New JSON file in an existing directory")
    out = parser.parse_args().output
    if out.exists() or not out.parent.is_dir():
        parser.error("choose a new file in an existing directory")
    return out


def save_report(out, report):
    with out.open("x", encoding="utf8", newline="\n") as dest:
        dest.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def main():
    out = output_path(__doc__)
    for name in list(os.environ):
        if name.upper().startswith("PG"):
            del os.environ[name]
    bindir = ROOT / ".local/hkb-pg184/install/bin"
    cases = {}
    with TemporaryDirectory() as tmp, cluster(bindir, Path(tmp), connection=True) as params:
        def connect():
            return psycopg.connect(**params, autocommit=True, prepare_threshold=None,
                                   options="-c statement_timeout=10000")

        with connect() as db:
            version = scalar(db, "SHOW server_version")
            check(db.info.server_version == 170002, version)
        for case in (S3, S4, S5, S6, O3, O4, O5, O6, D3, D4, D5, D6):
            with connect() as db:
                cases[case.__name__] = case(db, connect) if case in (D3, D4) else case(db)
            print(case.__name__, "passed", flush=True)
    report = dict(postgresql=version, passed=len(cases), cases=cases, scope=[
        "手写留出题的机制及等价处理对照，未读取或执行答卷，不能据此给任一组计分。",
        "独立临时库。O3、O5、O6 各表 2 万行，观察到的计划和文件大小只对应本次样本。",
        "O4 共 1 万行，手动分析叶表模拟已有统计，未测试自动维护调度。O6 只测堆文件。",
        "D4 控制一次并发插入的提交或回滚，未模拟并发删除或服务重试上限。"
    ])
    save_report(out, report)


if __name__ == "__main__":
    main()
