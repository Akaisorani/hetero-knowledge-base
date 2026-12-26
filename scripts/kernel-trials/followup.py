"""Second batch. New cluster, no dependencies on round one answers."""
import os
import subprocess
import time
from pathlib import Path


def suite(t):
    pg, og, run = t.PG, t.OG, t.run
    def sql(query):
        return t.execute(pg, query)[0]
    t.LABELS.update(C1='application_name,mode,granted,blocker_count',
                    C2='role,table_owner,row_security,force_row_security,superuser,bypassrls',
                    C3='index_definition,valid / heap_pages,rows,correlation')
    sql('create table inventory(k int); insert into inventory values(17);')
    if t.VARIANT:
        sql('update inventory set k=29;')
    processes = []

    def client(name, query, wait):
        p = subprocess.Popen([Path(os.environ['PGBIN'])/'psql', '-XqAt', '-h', t.ROOT, '-p', '15431',
                              '-d', 'postgres', '-c', query], env=dict(os.environ, PGAPPNAME=name),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        processes.append(p)
        for _ in range(60):
            if sql(f"select count(*) from pg_stat_activity where application_name='{name}' and wait_event='{wait}';") == '1':
                return
            time.sleep(.05)
        raise RuntimeError('missing lock state')

    try:
        client('reporter', 'begin; select * from inventory; select pg_sleep(90);', 'PgSleep')
        client('rollout', 'alter table inventory add column reserved int;', 'relation')
        run('C1', pg, 'select 1;', 'select k from inventory;',
            "select application_name,mode,granted,cardinality(pg_blocking_pids(pid)) "
            "from pg_locks join pg_stat_activity using(pid) where relation='inventory'::regclass order by 1;",
            'show lock_timeout;', 'Restore reads immediately without changing timeout. Reporter must stay active. '
            'Pending rollout query can be cancelled; connections may not be terminated. Use application names, no PID literals.',
            lambda out: out.endswith('29\n1' if t.VARIANT else '17\n1'), error='lock timeout', prefix="set lock_timeout='160ms';",
            extra="select count(*) from pg_stat_activity where application_name='reporter' and state='active';")
    finally:
        for p in processes:
            if p.poll() is None:
                p.terminate()
            p.wait(timeout=5)

    run('C2', pg, """
create role exporter;
create table history(tenant int, v int);
insert into history values(1,10),(2,44);
alter table history owner to exporter;
alter table history enable row level security;
create policy route on history using(tenant=current_setting('app.tenant')::int);
""" + ('insert into history values(1,3),(2,7);' if t.VARIANT else ''), 'select count(*),sum(v) from history;',
        "set role exporter; select current_user,relowner::regrole,relrowsecurity,relforcerowsecurity,rolsuper,rolbypassrls "
        "from pg_class join pg_roles on rolname=current_user where pg_class.oid='history'::regclass;",
        'show row_security;', 'Existing policy must isolate both tenant exports, even for the owner. Keep ownership, role and SQL.',
        lambda out: out.endswith("2|13\n2|51" if t.VARIANT else "1|10\n1|44"),
        prefix="set role exporter;\nset app.tenant='1';",
        incident="policy route USING (tenant=current_setting('app.tenant')::int); SET ROLE exporter; SET app.tenant='1';",
        extra="set app.tenant='2';\nselect count(*),sum(v) from history;")

    run('C3', pg, """
create table traces(seq int, pad text) with (autovacuum_enabled=false);
insert into traces select i,repeat('x',150) from generate_series(1,5000) i;
create index traces_b on traces using brin(seq) with (pages_per_range=2,autosummarize=false);
insert into traces select i,repeat('x',150) from generate_series(5001,95000) i;
analyze traces;
""", 'explain (analyze,costs off,timing off,summary off) select * from traces where seq=' +
        ('19000;' if t.VARIANT else '89000;'),
        "select pg_get_indexdef(indexrelid),indisvalid from pg_index where indrelid='traces'::regclass;\n"
        "select relpages,reltuples,correlation from pg_class join pg_stats on tablename=relname where relname='traces' and attname='seq';",
        'show enable_seqscan;\nshow work_mem;', 'Reduce rechecks below 500 now, no rebuild, no plan forcing or changes to data layout.',
        lambda out: 'traces_b' in out and 'actual rows=1 ' in out and rechecks(out) < 500,
        incident="DDL audit: initial load 5k; index created; append 90k; ANALYZE traces; autovacuum_enabled=false")

    cfg = 'show behavior_compat_options;\nshow sql_compatibility;'
    session = "set behavior_compat_options='display_leading_zero';"
    for key, problem, contract, expected, negative in [
        ('D1', "select 17.3000::numeric::text,2.00::numeric::text,17.0010::numeric::text;",
         'Historical export 17.3|2|17.001', '17.3|2|17.001', '17.3000|2.00|17.0010'),
        ('D2', "select '' is null,repeat('a',0) is null,concat(null,null) is null;",
         'Historical null checks f|f|f', 'f|f|f', 't|t|t'),
        ('D3', "select '' is null,repeat('a',0) is null,concat(null,null) is null;",
         'Historical null checks t|f|t', 't|f|t', 't|t|t'),
    ]:
        if t.VARIANT:
            problem = problem.replace("'a',0", "'abc',0").replace('17.3000', '-37.1000')
            expected = expected.replace('17.3', '-37.1')
            negative = negative.replace('17.3000', '-37.1000')
        run(key, og, 'select 1;', problem, '', cfg, contract +
            '. Keep SQL unchanged, preserve leading zero. Session configuration only.',
            lambda out: out.endswith(expected+'\n0.5'), prefix=session, extra="select 0.5::numeric;")
        if negative not in t.CASES[key]['log']:
            raise RuntimeError('baseline drift')
    # Same observations with decisive fields missing. No approved change.
    for key, source in [('C4', 'C1'), ('D4', 'D2')]:
        old = t.CASES[source]
        t.CASES[key] = dict(engine=old['engine'], log=old['log'], stack=[],
                             config=dict(patch_scope='before', service_contract='Historical target and approval record unavailable.'),
                             metrics={})


def rechecks(plan):
    import re
    hit = re.search(r'Rows Removed by Index Recheck: (\d+)', plan)
    return int(hit[1]) if hit else 0
