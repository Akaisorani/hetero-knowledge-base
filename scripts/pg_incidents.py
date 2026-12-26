"""Capture field observations, keeping SQL, controls and assertions out of retrieval."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import argparse
import json
import time

import psycopg
from pg_blind_replay import cluster


def capture(conn, holdout=False):
    rows = {}
    proof = {}
    with psycopg.connect(**conn, autocommit=True) as a, psycopg.connect(**conn, autocommit=True) as b:
        for session in a, b:
            session.execute("set statement_timeout = '10s'")
        version = a.execute('show server_version').fetchone()[0]
        a.execute('create table items(k int primary key, n int check(n>=0))')
        a.execute('insert into items values(1, 1),(2, 2)')

        def record(key, state, sql, control, config='', metrics=''):
            try:
                a.execute(sql)
            except psycopg.Error as exc:
                if exc.sqlstate != state:
                    raise
                rows[key] = dict(log=exc.diag.message_primary, sqlstate=exc.sqlstate,
                                 config=config, metrics=metrics)
                proof[key] = [exc.diag.source_file, int(exc.diag.source_line), exc.diag.source_function]
            else:
                raise AssertionError(key)
            finally:
                a.execute('rollback')
                b.execute('rollback')
            with a.transaction(force_rollback=True):
                a.execute(control)

        if holdout:
            a.execute('create table part(k int) partition by range(k)')
            a.execute('create table sub partition of part for values from (0) to (10)')
            record('p11', '23514', 'insert into part values (10)', 'insert into part values (9)')
            a.execute('create table child(k int references items)')
            a.execute('insert into child values (1)')
            record('p12', '23503', 'delete from items where k=1', 'delete from items where k=2')
            record('p13', '0A000', 'truncate items', 'truncate items, child')
            a.execute('prepare cached as select * from items')
            a.execute('execute cached')
            a.execute('alter table items add column flag boolean')
            record('p14', '0A000', 'execute cached', 'deallocate cached; prepare fresh as select * from items; execute fresh')
            a.execute('begin')
            a.execute('select * from items')
            record('p15', '25001', 'set transaction isolation level serializable',
                   'set transaction isolation level serializable')
            record('p16', '55000', "select pg_create_logical_replication_slot('probe','test_decoding',true)",
                   "select pg_create_physical_replication_slot('probe',false,true)",
                   'wal_level=' + a.execute('show wal_level').fetchone()[0])
            record('p17', '55000', "begin; insert into items values(5,1); prepare transaction 'probe'",
                   'insert into items values(5,1)',
                   'max_prepared_transactions=' + a.execute('show max_prepared_transactions').fetchone()[0])
            b.execute('begin')
            b.execute('lock table items in access exclusive mode')
            record('p18', '55P03', 'begin; lock table items in access share mode nowait',
                   'lock table items in access share mode nowait', metrics='blockers=1')
            return dict(version=version, incidents=rows), proof

        write = 'update items set n=n+1 where k=1'
        b.execute('begin')
        b.execute(write)
        a.execute("begin; set local lock_timeout='100ms'")
        record('p01', '55P03', write, write, 'lock_timeout=100ms', 'writers=2')
        a.execute("begin; set local statement_timeout='100ms'")
        record('p02', '57014', 'select pg_sleep(1)', 'select pg_sleep(0.01)',
               'statement_timeout=100ms', 'blockers=0')
        a.execute('begin isolation level repeatable read')
        a.execute('select * from items')
        b.execute(write)
        record('p03', '40001', write, write, 'repeatable read', 'writers=2')
        for session in a, b:
            session.execute('begin isolation level serializable')
            session.execute('select sum(n) from items')
        b.execute('update items set n=n+1 where k=2')
        b.execute('commit')
        record('p04', '40001', write, write, 'serializable', 'writers=2')
        a.execute('begin read only')
        record('p05', '25006', write, write, 'transaction_read_only=on', 'pg_is_in_recovery=f')
        record('p06', '23505', 'insert into items values(1,5)', 'insert into items values(3,5)')
        dup = 'insert into items values(3,1),(3,2) on conflict(k) do update set n=excluded.n'
        record('p07', '21000', dup, dup.replace('(3,2)', '(4,2)'))
        record('p08', '23514', 'insert into items values(3,-1)', 'insert into items values(3,1)')
        b.execute('begin')
        b.execute(write)
        a.execute("begin; set local deadlock_timeout='100ms'")
        a.execute('update items set n=n+1 where k=2')
        with ThreadPoolExecutor(max_workers=1) as pool:
            blocked = pool.submit(b.execute, 'update items set n=n+1 where k=2')
            for _ in range(100):
                if a.execute('select pg_blocking_pids(%s)', (b.info.backend_pid,)).fetchone()[0]:
                    break
                time.sleep(.005)
            else:
                a.execute('rollback')
                raise RuntimeError('missing wait edge')
            record('p09', '40P01', write, write, 'deadlock_timeout=100ms', 'writers=2,wait_edges_before=1')
            blocked.result()
        record('p10', '55006', 'begin; declare q cursor for select * from items; drop table items',
               'drop table items', metrics='open_cursors=1')
        return dict(version=version, incidents=rows), proof


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bindir', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--oracle', type=Path)
    parser.add_argument('--holdout', action='store_true')
    args = parser.parse_args()
    with TemporaryDirectory() as tmp, cluster(args.bindir.resolve(), Path(tmp), connection=True) as conn:
        report, oracle = capture(conn, args.holdout)
    if args.oracle:
        if args.oracle.resolve() == args.output.resolve():
            parser.error('separate input and oracle paths required')
        args.oracle.write_text(json.dumps(oracle, indent=2) + '\n', encoding='utf8')
    args.output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf8')
