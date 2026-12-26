"""Differential execution in disposable PostgreSQL instances. See docs/pg-blind-evaluation.md."""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import argparse
import json
import os
import secrets
import shutil
import socket
import subprocess

FILES = {
    'utils/adt/formatting.c': ('c58006beb2b1a2dd896dd6d562f68d48a28edbbad4b0118e98897cffdd58395b',
                               '9a689d565b61ec17d7a49db6de1dcced2600ce927ac40b6ac78a4d73969d6cb1'),
    'utils/adt/ruleutils.c': ('370743b205376aa03ccdab70e7665a5211fcafa91ff2aa58f1f6318790d64f1d',
                              '612fbe993fa1360480956c487d77296ac473578b4b096b832c14bd3147b3b28e'),
    'executor/nodeWindowAgg.c': ('7ae768dce1a0e4012babbc1483c2a19003c40de264d67c1334aa6bcafdb44bb4',
                                 'ce9c05cf89d8e2e5192e0568421b57d1f680f76100139cd4017e0242435ad81b'),
}

PROBE = b"""if (winstate->status == WINDOWAGG_PASSTHROUGH_STRICT)
        {
            int stale = 0;
            for (int j = 0; j < winstate->numfuncs; ++j)
                if (!econtext->ecxt_aggnulls[j] || econtext->ecxt_aggvalues[j] != (Datum) 0)
                    ++stale;
            if (stale)
                elog(ERROR, "KB_STALE %d of %d slots before projection", stale, winstate->numfuncs);
            elog(NOTICE, "KB_CLEAN before projection");
        }
        """


def tests():
    # Expected SQLSTATE for negative controls, exact rows otherwise.
    for n in range(1, 7):
        part = '123456'[:n]
        for token in ['FF', 'ff']:
            yield f'pg1/{token}{n}', (
                f"SELECT to_char(to_timestamp('20241023071549{part}','YYYYMMDDHH24MISS{token}{n}'),"
                "'YYYY-MM-DD HH24:MI:SS.US')"), '2024-10-23 07:15:49.' + part.ljust(6, '0')
    for value, fmt in [('49.123', 'SS.FF3'), ('49123', 'SSMS'), ('49123000', 'SSUS')]:
        yield f'pg1/control_{fmt}', f"SELECT to_char(to_timestamp('{value}','{fmt}'),'SS.US')", '49.123000'
    yield 'pg1/range', "SELECT to_timestamp('65.123','SS.FF3')", 'ERROR 22008'
    yield 'pg1/silent', ("SELECT to_char(to_timestamp('202410230715012','YYYYMMDDHH24MISSFF1'),"
                         "'SS.US')"), '01.200000'
    domain = "CREATE DOMAIN ticket_id AS integer; ALTER DOMAIN ticket_id ADD CONSTRAINT ticket_required NOT NULL; "
    catalog = " FROM pg_constraint WHERE contypid='ticket_id'::regtype"
    yield 'pg2/catalog', domain + 'SELECT conname,contype,conrelid=0' + catalog, 'ticket_required|n|t'
    for label, ddl in [('named', domain), ('inline', 'CREATE DOMAIN ticket_id AS integer NOT NULL; '),
                       ('alter', 'CREATE DOMAIN ticket_id AS integer; ALTER DOMAIN ticket_id SET NOT NULL; ')]:
        yield 'pg2/' + label, ddl + "SELECT pg_get_constraintdef(oid),pg_get_constraintdef(oid,true)" + catalog, 'NOT NULL|NOT NULL'
    yield 'pg2/check', "CREATE DOMAIN ticket_id AS integer CHECK(VALUE>0); SELECT pg_get_constraintdef(oid)" + catalog, 'CHECK ((VALUE > 0))'
    yield 'pg2/drop', domain + 'ALTER DOMAIN ticket_id DROP NOT NULL; SELECT count(*)' + catalog, '0'
    yield 'pg2/drop_named', domain + 'ALTER DOMAIN ticket_id DROP CONSTRAINT ticket_required; SELECT count(*)' + catalog, '0'
    yield 'pg2/enforced', domain + 'SELECT NULL::ticket_id', 'ERROR 23502'
    setup = ("CREATE TEMP TABLE payroll AS SELECT dept,id,dept::text||id::text AS memo "
             "FROM generate_series(1,2) dept,generate_series(1,4) id; ")
    query = ("SELECT * FROM (SELECT row_number() OVER w AS n,lead(memo) OVER w||' / next' AS label "
             "FROM payroll WINDOW w AS (PARTITION BY dept ORDER BY id)) s ")
    yield 'pg3/plan', setup + 'EXPLAIN (COSTS OFF) ' + query + 'WHERE n < 1', 'PLAN'
    yield 'pg3/zero', setup + query + 'WHERE n < 1', 'PROBE '
    yield 'pg3/one', setup + query + 'WHERE n <= 1 ORDER BY label', 'PROBE 1|12 / next\n1|22 / next'
    yield 'pg3/done', setup + query.replace('PARTITION BY dept ', '') + 'WHERE n < 1', ''
    yield 'pg3/singletons', setup + query.replace('BY dept ORDER', 'BY dept,id ORDER') + 'WHERE n < 1', ''
    # First exploratory run disproved the assumption that lag avoids strict
    # projection. The row_number slot alone is still non-null on 17.2.
    yield 'pg3/lag', setup + query.replace('lead(memo)', 'lag(memo)') + 'WHERE n < 1', 'PROBE '
    yield 'pg3/stacked', setup + ("SELECT * FROM (SELECT row_number() OVER (PARTITION BY dept ORDER BY id) n,"
        "count(*) OVER () total FROM payroll) s WHERE n <= 1 ORDER BY n"), '1|8\n1|8'
    yield 'pg3/all', setup + query + 'ORDER BY n,label', '1|12 / next\n1|22 / next\n2|13 / next\n2|23 / next\n3|14 / next\n3|24 / next\n4|\n4|'


@contextmanager
def cluster(bindir, tmp, *, connection=False):
    # No inherited service, data directory, host or startup settings.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = str(sock.getsockname()[1])
    env.update(PGUSER='replay', PGPASSWORD=secrets.token_hex(24), PGPORT=port,
               PGDATABASE='postgres', PGHOST='127.0.0.1', PGCONNECT_TIMEOUT='4', LC_ALL='C')
    pw = tmp / 'pw'
    pw.write_text(env['PGPASSWORD'] + '\n', encoding='ascii')
    data = ['-D', str(tmp / 'data')]

    def call(cmd, *args, check=True):
        # Windows postgres inherits pg_ctl pipe handles even with a log file.
        dest = subprocess.DEVNULL if cmd == 'pg_ctl' else subprocess.PIPE
        p = subprocess.run([str(bindir / (cmd + '.exe')), *args], stdout=dest, stderr=dest,
                           encoding='utf8', errors='replace', env=env, timeout=90)
        if check and p.returncode:
            raise RuntimeError(((p.stdout or '') + (p.stderr or '') or f'{cmd} failed')[-1500:])
        return p

    call('initdb', *data, '--locale=C', '-E', 'UTF8', '-U', 'replay', '--no-sync',
         '-A', 'scram-sha-256', '--pwfile=' + str(pw))
    pw.unlink()
    ctl = ['pg_ctl', *data, '-w']
    try:
        call(*ctl, '-l', str(tmp / 'server.log'), '-o', f'-p {port} -h 127.0.0.1', 'start')
        if connection:
            yield dict(user='replay', password=env['PGPASSWORD'], host='127.0.0.1',
                       port=int(port), dbname='postgres', connect_timeout=4)
        else:
            yield call
    finally:
        if (tmp / 'data/postmaster.pid').exists():
            call(*ctl, '-m', 'fast', 'stop')


def replay(bindir, tmp):
    rows = {}
    with cluster(bindir, tmp) as call:
        for name, sql, expected in tests():
            p = call('psql', '-XqAt', '-v', 'ON_ERROR_STOP=1', '-v', 'VERBOSITY=verbose',
                     '-c', 'BEGIN; ' + sql + '; ROLLBACK;', check=False)
            out = p.stdout.strip()
            error = p.stderr.strip()
            hits = error.count('KB_CLEAN')
            if p.returncode not in (0, 1):
                raise RuntimeError(error[:300])
            if expected.startswith('ERROR '):
                ok = p.returncode == 1 and 'ERROR:  ' + expected[6:] + ':' in error
            else:
                ok = p.returncode == 0 and (
                    ('Run Condition:' in out and 'WindowAgg' in out) if expected == 'PLAN'
                    else (hits == 2 and out == expected[6:]) if expected.startswith('PROBE ')
                    else (hits == 0 and out == expected))
            rows[name] = dict(pass_test=ok, output=out, clean_projections=hits,
                              error=next((s for s in error.splitlines() if 'ERROR:' in s), ''))
            if not ok:
                print(name, repr(out), error[:180], flush=True)
    return rows



def digest(data):
    return sha256(data).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    for key in ('source', 'build', 'install', 'upstream', 'cases', 'report'):
        parser.add_argument('--' + key, type=Path, required=True)
    args = parser.parse_args()
    src = args.source.resolve() / 'src/backend'
    original = {name: (src / name).read_bytes() for name in FILES}
    upstream = {name: (args.upstream / Path(name).name).read_bytes() for name in FILES}
    for name, pair in FILES.items():
        if (digest(original[name]), digest(upstream[name])) != pair:
            raise ValueError(f'Expected clean PG 17.2 and REL_17_3 LF files for {name}')
    candidate = {}
    frozen = {}
    for i, name in enumerate(FILES, 1):
        folder = args.cases / f'pg{i}'
        frozen[folder.name] = {n: digest((folder / n).read_bytes()) for n in
                               ('problem.md', 'diagnosis.md', 'candidate.patch')}
        with TemporaryDirectory() as td:
            file = Path(td, 'src/backend', name)
            file.parent.mkdir(parents=True)
            file.write_bytes(original[name])
            subprocess.run(['git', 'apply', '--no-index', str((folder / 'candidate.patch').resolve())],
                           cwd=td, check=True)
            candidate[name] = file.read_bytes()
            if candidate[name] == original[name]:
                raise ValueError(f'patch did not change {name}')
    report = dict(frozen=frozen, matrix_sha256=digest(json.dumps(list(tests())).encode()),
                  probe_sha256=digest(PROBE), variants={})
    target = 'src/backend/postgres.exe'
    build = ['ninja', '-C', str(args.build.resolve()), '-j', '6', target]
    try:
        for variant, files in [('before', original), ('candidate', candidate), ('upstream', upstream)]:
            print(variant, flush=True)
            for name, body in files.items():
                if name.endswith('nodeWindowAgg.c'):
                    marker = b'slot = ExecProject(winstate->ss.ps.ps_ProjInfo);'
                    if body.count(marker) != 1:
                        raise ValueError('projection marker changed')
                    body = body.replace(marker, PROBE + marker)
                (src / name).write_bytes(body)
            subprocess.run(build, check=True)
            with TemporaryDirectory() as td:
                tmp = Path(td)
                binary = tmp / 'pg/bin'
                shutil.copytree(args.install, tmp / 'pg')
                shutil.copyfile(args.build / target, binary / 'postgres.exe')
                results = replay(binary, tmp)
            report['variants'][variant] = dict(sources={n: digest(b) for n, b in files.items()},
                                                tests=results)
            args.report.write_text(json.dumps(report, indent=2) + '\n', encoding='utf8')
    finally:
        for name, body in original.items():
            (src / name).write_bytes(body)
        subprocess.run(build, check=True)
    rows = report['variants']
    for name, _, _ in tests():
        triggered = name.startswith('pg1/FF') or name.startswith('pg1/ff') or name in (
            'pg1/silent', 'pg2/named', 'pg2/inline', 'pg2/alter', 'pg3/zero', 'pg3/one', 'pg3/lag')
        if [rows[v]['tests'][name]['pass_test'] for v in rows] != [not triggered, True, True]:
            raise SystemExit('unexpected result for ' + name)
        if name == 'pg1/silent':
            baseline = rows['before']['tests'][name]
            if baseline['error'] or baseline['output'] != '12.000000':
                raise SystemExit('wrong silent parse on baseline')
        elif triggered:
            signature = {'pg1': '22008: date/time field value out of range',
                         'pg2': 'XX000: invalid constraint type "n"',
                         'pg3': 'KB_STALE %d of 2 slots before projection' % (1 if name == 'pg3/lag' else 2)}[name[:3]]
            if signature not in rows['before']['tests'][name]['error']:
                raise SystemExit('wrong failure mode for ' + name)
    print('Verified', len(list(tests())), 'checks per variant')


if __name__ == '__main__':
    main()
