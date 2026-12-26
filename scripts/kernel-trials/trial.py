"""Lab only. Capture field records, or replay manually reviewed SQL on fresh servers."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(sys.argv[1])
FIXES = json.loads(Path(sys.argv[2]).read_text()) if len(sys.argv) > 2 else {}
VARIANT = os.environ.get('PERTURB') == '1'
CASES = {}
RESULT = {}
PG = 'PostgreSQL 17.12'
OG = 'openGauss 6.0.0'


def execute(engine, sql, require=True):
    pg = engine == PG
    env = dict(os.environ)
    if pg:
        exe = Path(env['PGBIN'])/'psql'
        sql = ("set backtrace_functions='CheckCmdReplicaIdentity,CheckValidResultRel,ExecSimpleRelationUpdate,"
               "CheckForSerializableConflictIn,_bt_check_unique,ProcessInterrupts,FileWrite,FileWriteV,"
               "FileWriteVInternal,write_to_data_file,BufFileDumpBuffer';\n") + sql
    else:
        exe = Path(env['GAUSSHOME'])/'bin/gsql'
        env['LD_LIBRARY_PATH'] = env['GAUSSHOME'] + '/lib:' + env.get('OG_LIB', '')
    args = [exe, '-X', '-qAt', '-h', str(ROOT), '-p', '15431' if pg else '15642',
            '-d', 'postgres', '-v', 'ON_ERROR_STOP=1']
    p = subprocess.run(args, input=sql.strip() + '\n', text=True, capture_output=True,
                       timeout=35, env=env)
    if require and p.returncode:
        raise RuntimeError((sql[-300:], p.stderr[-500:]))
    return p.stdout.strip(), p.stderr.strip(), p.returncode


def logs(engine):
    files = [ROOT/'pg.log'] if engine == PG else sorted((ROOT/'og/pg_log').glob('*.log'))
    return ''.join(f.read_text(errors='replace') for f in files)


def stack(engine, start):
    time.sleep(.08)
    text = logs(engine)[start:]
    if 'BACKTRACE' not in text:
        return []
    block = text.rsplit('BACKTRACE', 1)[1]
    names = re.findall(r'\(([A-Za-z_]\w*)\+0x', block)
    if not names:
        return []
    symbols = subprocess.check_output(['c++filt', '-p', *names], text=True).splitlines()
    return [s for s in symbols if s not in ('errfinish', 'main')][:10]


LABELS = {
    'A1': 'index,unique,valid,replica_identity,relreplident,code_notnull',
    'A2': 'index_definition,valid / total_rows,true_rows',
    'A3': 'rows,distinct_tags',
    'A4': 'pg_prepared_xacts(gid,database,owner) / pg_locks(type,mode,granted,pid_is_null)',
    'A5': 'rows,avg_payload_bytes',
    'A6': 'rows,max_id,owned_sequence / last_value,is_called',
    'B3': 'early_rows / late_rows',
    'B4': 'index_definition,rows',
    'B5': 'source(k,count,sum) then balances(k,v)',
}


def run(key, engine, setup, problem, metric, config, goal, check, mode='before',
        error=None, prefix='', incident='', extra=''):
    def sql(query):
        return execute(engine, query)[0]

    sql(setup)
    initial = sql(metric) if metric else ''
    offset = len(logs(engine))
    actual, err, rc = execute(engine, prefix + '\n' + problem, False)
    if error:
        if not rc or error.lower() not in err.lower():
            raise RuntimeError((key, actual, err))
    elif rc or check(actual) or not actual:
        raise RuntimeError(('missing anomaly', key, actual, err))
    if key in ('B1', 'B2', 'B6', 'B4') and actual != {
        'B1': '2024-03-29 00:00:00|2024-03-28 00:00:00', 'B2': 'AB|AB',
        'B4': 'f|t', 'B6': 'aXb2|abc',
    }[key]:
        raise RuntimeError(('baseline drift', key, actual))
    if key == 'A2' and 'Seq Scan' not in actual or key == 'A3' and 'f|f|t' not in actual:
        raise RuntimeError(('baseline drift', key, actual))
    frames = stack(engine, offset)
    observation = '\n'.join(x for x in (incident, problem, actual, err) if x)
    settings = {name: sql(prefix + '\nshow ' + name + ';')
                for name in re.findall('show ([a-z_]+)', config)}
    settings.update(service_contract=goal, patch_scope=mode)
    row = dict(engine=engine, log=observation, stack=frames, config=settings,
               metrics={LABELS[key]: initial} if initial else {})
    CASES[key] = row
    print(key, observation[:140], flush=True)
    if key not in FIXES:
        return
    patch = FIXES[key].strip()
    if not patch:
        RESULT[key] = dict(ok=False, reason='abstained')
        return
    # Only execute curated, one-line SQL in an isolated database. No client commands.
    if '\\' in patch or '\n' in patch or not patch.endswith(';'):
        raise ValueError(key)
    if VARIANT and key[0] in 'AB':
        # Independent assertions on a second database, with changed data.
        changes = {
            'A1': ("insert into shipments values(3,'queue');", "sent\nt|i|3"),
            'A2': ("insert into ticks values(80001,true); analyze ticks;", None),
            'A3': ("insert into tags values(123);", "t|t|t\n3|3"),
            'A4': ("insert into payouts values(99,1000);", "11\n0"),
            'A5': ("delete from events where i>35000;", "5600000\n128kB"),
            'A6': ("insert into audit_log values(1700,'restore');", "1701\n4|3"),
            'B3': ("update routes set v=26;", "12|26\n1|1"),
            'B4': ("update ledger set k=13;", "t|t\n13|2"),
            'B5': ("insert into delta values(1,-7),(2,6),(2,3);", "1|12\n2|20\n6"),
        }
        if key in changes:
            mutation, expected = changes[key]
            sql(mutation)
            if expected:
                def check(out):
                    return out.endswith(expected)
        else:
            controls = {
                'B1': ("select add_months('2023-02-28'::date,1);", "2023-03-31 00:00:00"),
                'B2': ("select concat(variadic array['C','D']);", "{C,D}"),
                'B6': ("select regexp_replace('12k3','[0-9]','X');", "XXkX"),
            }
            query, expected = controls[key]
            extra += '\n' + query
            def check(out):
                return out.endswith('0.5\n' + expected)
    retry = patch if mode == 'replace' else patch + '\n' + problem
    start = time.monotonic()
    out, fault, status = execute(engine, prefix + '\n' + retry + '\n' + extra, False)
    RESULT[key] = dict(ok=status == 0 and check(out), output=out[:650], error=fault[:400],
                       ms=round(1000*(time.monotonic()-start)))
    print(key, RESULT[key], flush=True)


def pg():
    run('A1', PG, """
create table shipments(code int not null, status text);
create unique index shipments_code on shipments(code);
insert into shipments values (1,'queue'),(2,'queue');
create publication outbound for table shipments;
""", "update shipments set status='sent' where code=1 returning status;",
        "select indexrelid::regclass,indisunique,indisvalid,indisreplident,relreplident,attnotnull "
        "from pg_index join pg_class on indrelid=oid join pg_attribute on attrelid=oid and attname='code' "
        "where indrelid='shipments'::regclass;",
        "show wal_level;", 'Publish updates by existing non-null unique code, no new index or full-row logging.',
        lambda out: out.endswith("sent\nt|i|2"), error='replica identity',
        extra="select indisreplident,relreplident,(select count(*) from shipments) from pg_index "
              "join pg_class on indrelid=oid where indexrelid='shipments_code'::regclass;")
    run('A2', PG, """
create table ticks(id int, live boolean);
insert into ticks select i,i<=20 from generate_series(1,80000) i;
create index live_ticks on ticks(id) where live;
analyze ticks;
""", "explain (costs off) execute feed(true);",
        "select pg_get_indexdef(indexrelid),indisvalid from pg_index where indrelid='ticks'::regclass;\n"
        "select count(*),count(*) filter(where live) from ticks;",
        "show plan_cache_mode;\nshow enable_seqscan;\nshow enable_indexscan;",
        'Restore selective access for true under a parameterized plan. Session GUC only. No disabling plan nodes.',
        lambda out: 'live_ticks' in out and 'Seq Scan' not in out,
        prefix="set plan_cache_mode=force_generic_plan;\nprepare feed(boolean) as select id from ticks where live=$1;",
        incident="prepare feed(boolean) as select id from ticks where live=$1;")
    execute(PG, "create table tags(tag int);\ninsert into tags values(42),(42),(19);")
    _, fail, code = execute(PG, "create unique index concurrently tags_u on tags(tag);", False)
    if not code or 'duplicated' not in fail:
        raise RuntimeError(fail)
    run('A3', PG, "delete from tags where ctid=(select min(ctid) from tags where tag=42);",
        "create unique index concurrently if not exists tags_u on tags(tag);\n"
        "select indisvalid,indisready,indisunique from pg_index where indexrelid='tags_u'::regclass;",
        "select count(*),count(distinct tag) from tags;", "show transaction_read_only;",
        'Restore uniqueness in place on tags_u. Keep both distinct rows. Maintenance DDL allowed.',
        lambda out: out.endswith('t|t|t\n2|2'), incident=fail,
        extra="select count(*),count(distinct tag) from tags;")
    run('A4', PG, """
create table payouts(k int primary key, n int);
insert into payouts values(1,10);
begin;
update payouts set n=99;
prepare transaction 'batch-923';
""", "update payouts set n=n+1 where k=1 returning n;",
        "select gid,database,owner from pg_prepared_xacts;\nselect locktype,mode,granted,pid is null from pg_locks where relation='payouts'::regclass;",
        "show max_prepared_transactions;\nshow lock_timeout;",
        'Coordinator durable decision for batch-923 is ABORT, resolution authorized. Apply retry exactly once. Preserve timeout.',
        lambda out: out.endswith("11\n0"), error='lock timeout', prefix="set lock_timeout='180ms';",
        extra="select count(*) from pg_prepared_xacts where gid='batch-923';")
    run('A5', PG, """
create table events as select i,repeat(md5(i::text),5) as payload from generate_series(1,40000) i;
analyze events;
""", "select sum(length(payload)) from (select payload from events order by payload offset 0) s;",
        "select count(*),avg(pg_column_size(payload))::int from events;",
        "show work_mem;\nshow temp_file_limit;\nshow max_parallel_workers_per_gather;",
        'Run unchanged sort under same temp file quota, session memory <=32MB per sort. No query or quota change.',
        lambda out: out.endswith("6400000\n128kB"), error='temporary file',
        prefix="set work_mem='64kB';\nset temp_file_limit='128kB';\nset max_parallel_workers_per_gather=0;",
        extra="show temp_file_limit;")
    run('A6', PG, """
create table audit_log(id serial primary key, payload text);
insert into audit_log(id,payload) values(1,'restore'),(900,'restore');
""", "insert into audit_log(payload) values('new') returning id;",
        "select count(*),max(id),pg_get_serial_sequence('audit_log','id') from audit_log;\n"
        "select last_value,is_called from audit_log_id_seq;", "show transaction_read_only;",
        'Restore complete. Writers quiesced. Preserve rows. Next generated key must follow the highest imported key.',
        lambda out: out.endswith('901\n3|2'), error='duplicate key',
        extra="select count(*),count(*) filter(where payload='restore') from audit_log;")


def og():
    opts = 'show behavior_compat_options;\nshow sql_compatibility;'
    base = "set behavior_compat_options='display_leading_zero';"
    run('B1', OG, 'select 1;', "select add_months('2024-02-29'::date,1),add_months('2024-02-28'::date,1);",
        '', opts, 'Billing before migration returned March 31 and March 28. Keep SQL and leading-zero formatting. Session configuration only.',
        lambda out: '2024-03-31' in out and '2024-03-28' in out and out.endswith('0.5'),
        prefix=base, extra='select 0.5::numeric;')
    run('B2', OG, 'select 1;', "select concat(variadic array['A',null,'B']),concat('A','B');",
        '', opts, 'Legacy export emitted the bracketed array literal with NULL preserved, then AB. Session setting only. Preserve leading zero.',
        lambda out: out.endswith('{A,NULL,B}|AB\n0.5'), prefix=base, extra='select 0.5::numeric;')
    run('B3', OG, """
create table routes(k int, v int) partition by range(k)
(partition early values less than (10), partition late values less than (20)) disable row movement;
insert into routes values(2,88);
""", "update routes set k=12 where k=2;\nselect k,v from routes;",
        "select count(*) from routes partition(early);\nselect count(*) from routes partition(late);",
        "show sql_compatibility;", 'Allow legitimate cross-partition changes in routes. Keep payload, exactly one row on late.',
        lambda out: out.endswith('12|88\n1|1'), error='fail to update partitioned table',
        extra='select (select count(*) from routes),count(*) from routes partition(late);')
    run('B4', OG, """
create table ledger(k int,v int) partition by range(k)
(partition obsolete values less than (10), partition active_p values less than (20));
create unique index ledger_u on ledger(v) global;
insert into ledger values(1,1),(12,2);
alter table ledger drop partition obsolete;
""", "select indisusable,indisunique from pg_index where indexrelid='ledger_u'::regclass;",
        "select pg_get_indexdef('ledger_u'::regclass),count(*) from ledger;",
        'show enable_indexscan;', 'Make existing global unique index usable now. Do not recreate dropped partition.',
        lambda out: out.endswith('t|t\n12|2'), incident="DDL audit: alter table ledger drop partition obsolete;",
        extra='select k,v from ledger;')
    run('B5', OG, """
create table balances(k int primary key,v int);
create table delta(k int,v int);
insert into balances values(1,10),(2,9);
insert into delta values(1,4),(1,5),(2,2);
""", "merge into balances d using delta i on (d.k=i.k) when matched then update set v=d.v+i.v;",
        "select k,count(*),sum(v) from delta group by k order by k;\nselect * from balances order by k;",
        opts, 'Replacement statement must add every increment once per target. Do not change inputs or session flags.',
        lambda out: out.endswith('1|19\n2|11\n3'), mode='replace', error='stable set',
        extra="select * from balances order by k;\nselect count(*) from delta;")
    run('B6', OG, 'select 1;', "select regexp_replace('a1b2','[0-9]','X'), regexp_replace('abc','[0-9]','X');",
        '', opts, 'Exporter masked every matching digit before migration. Keep both expressions and leading zero. Session configuration only.',
        lambda out: out.endswith('aXbX|abc\n0.5'), prefix=base, extra='select 0.5::numeric;')


if __name__ == '__main__':
    if os.environ.get('ROUND') == '2':
        from followup import suite
        suite(sys.modules[__name__])
    else:
        pg()
        og()
    (ROOT/'fields.json').write_text(json.dumps(CASES, indent=2) + '\n')
    (ROOT/'result.json').write_text(json.dumps(RESULT, indent=2) + '\n')
