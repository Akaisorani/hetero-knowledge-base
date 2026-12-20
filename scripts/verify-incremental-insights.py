"""Test trigger maintenance inside an isolated PG test schema, never on campaign_sales itself."""

import json
import os
import pathlib
import statistics
import subprocess
import sys
import tempfile
import time
import uuid

import psycopg

with (
    tempfile.TemporaryDirectory() as tmp,
    psycopg.connect(os.environ["KB_TEST_POSTGRES_DSN"], autocommit=True) as db,
):
    assert db.info.host == "127.0.0.1" and db.info.user == "kbtest"
    name = "test_" + uuid.uuid4().hex[:12]
    db.execute("create schema " + name)
    db.execute("set search_path to " + name + ",public")
    try:
        db.execute("create table sales as table public.campaign_sales")
        db.execute("create unique index on sales(sale_id)")
        raw = """select region_id,month_id,count(*),count(amount),min(amount),max(amount),sum(amount)::bigint from sales
               where region_id is not null and month_id is not null group by region_id,month_id order by 1,2"""
        fast = "select * from summary order by 1,2"
        ddl = subprocess.check_output(
            [
                sys.executable,
                str(pathlib.Path(__file__).with_name("postgres-insight-ddl.py")),
                name,
                "sales",
                "summary",
                "region_id",
                "month_id",
                "amount",
            ]
        ).decode()
        db.execute(ddl)
        db.execute("analyze sales")

        def verify():
            rows = db.execute(raw).fetchall()
            assert rows == db.execute(fast).fetchall()
            return rows

        assert len(verify()) == 372

        def runtime(q):
            start = time.perf_counter()
            cur = db.execute(q)
            if cur.description:
                cur.fetchall()
            return round(1000 * (time.perf_counter() - start), 3)

        for q in [raw, fast]:
            print("median ms", statistics.median(runtime(q) for _ in range(7)))
        path = pathlib.Path(tmp)
        config = path / "engine.json"
        fields = ["region_id", "month_id", "amount"]

        def publish():
            config.write_text(
                json.dumps(
                    dict(
                        version=1,
                        connections=[
                            dict(
                                driver="postgresql",
                                name="bench",
                                dsn_env="KB_TEST_POSTGRES_DSN",
                                enabled=True,
                                tables=[
                                    dict(
                                        name="summary",
                                        schema=name,
                                        table="summary",
                                        columns=fields
                                        + [
                                            "kb_samples",
                                            "kb_valid",
                                            "kb_low",
                                            "kb_high",
                                        ],
                                        insight_rollup=True,
                                    )
                                ],
                            )
                        ],
                    )
                )
            )
            r = json.loads(
                subprocess.check_output(
                    [
                        sys.argv[1],
                        "insights",
                        "--managed",
                        "yes",
                        "--table",
                        "bench.summary",
                        "--data-dir",
                        path / "lib",
                        "--dimension",
                        fields[0],
                        "--period",
                        fields[1],
                        "--metric",
                        fields[2],
                        "--label",
                        "Sales in cents",
                    ],
                    env=dict(os.environ, KB_ENGINE_MANIFESTS=json.dumps([str(config)])),
                )
            )
            assert r["incremental_source"] and r["documents"] == 31
            return r["snapshot_sha256"]

        digest = publish()
        for statement in [
            "insert into sales values(1100001,1,7,0,12,10),(1100002,1,77,0,1,null)",
            "update sales set region_id=4,amount=-1,month_id=8 where sale_id=1100001",
            "update sales set region_id=null where sale_id=1100002",
            "delete from sales where sale_id>1000000",
        ]:
            print(statement.split()[0], runtime(statement), "ms")
            verify()
            if statement.startswith("update sales set region_id=null"):
                assert publish() != digest
        assert publish() == digest
        # Overlapping transactions update the same bucket. Release the first lock
        # only after dispatching the second statement.
        import concurrent.futures

        def second():
            with psycopg.connect(os.environ["KB_TEST_POSTGRES_DSN"]) as other:
                other.execute("set lock_timeout='4s'")
                other.execute(f"insert into {name}.sales values(1100002,1,7,0,12,9)")

        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            with db.transaction():
                db.execute("insert into sales values(1100001,1,7,0,12,10)")
                pending = pool.submit(second)
                time.sleep(0.15)
            pending.result(timeout=6)
        verify()
        db.execute("delete from sales where sale_id>1000000")
        assert publish() == digest
        db.execute("truncate sales")
        assert not verify()
        print(
            "PASS insert, moved group, null bucket, deletion, concurrent writers, truncate, digest restore"
        )
    finally:
        db.execute("ROLLBACK")
        db.execute("drop schema " + name + " cascade")
