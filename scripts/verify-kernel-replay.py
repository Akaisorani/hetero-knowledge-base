"""Rebuild isolated source-only regressions. Never ingest a solution or this directory."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import argparse
import json
import subprocess

ROOT = Path(__file__).resolve().parents[1]
CASES = {
    'og1': ('ExecLimit', 'fraction', [('nodeLimit.cpp', 150)], None),
    'og2': ('dw_batch_file_recycle', 'flush_page', [('double_write.cpp', 831)], 'state_after_relock'),
    'og3': ('float8out', 'enable_binary_special_o_format', [('float.cpp', 642)], None),
    'pg1': ('from_char_parse_int_len', 'DCH_FF3', [('formatting.c', 793)], None),
    'pg2': ('pg_get_constraintdef_worker', 'CONSTRAINT_NOTNULL',
            [('pg_constraint.h', 186), ('typecmds.c', 3702)], 'verify_switch_coverage'),
    'pg3': ('ExecWindowAgg', 'ecxt_aggnulls', [('nodeWindowAgg.c', 2329)], 'possible_skipped_write'),
}
INPUTS = {
    'pg1': [f'src/{folder}/{key}.{ext}' for key in ('formatting', 'timestamp', 'datetime')
            for folder, ext in [('backend/utils/adt', 'c'), ('include/utils', 'h')]],
    'pg2': ['src/backend/' + key + '.c' for key in
            ['catalog/pg_constraint', 'commands/typecmds', 'utils/adt/ruleutils', 'tcop/utility']]
           + ['src/include/catalog/pg_constraint.h'],
    'pg3': ['src/backend/' + key + '.c' for key in
            ['executor/nodeWindowAgg', 'executor/execExprInterp', 'optimizer/path/allpaths', 'utils/adt/windowfuncs']]
           + ['src/include/nodes/execnodes.h'],
}


def check(kb, source, db, case, sharded):
    def run(*args):
        p = subprocess.run([kb, *args], capture_output=True, timeout=120)
        if p.returncode:
            raise RuntimeError(p.stderr[-500:])
        return json.loads(p.stdout)

    if sharded:
        sid = run('large-source', 'register', db, source, 'c,cpp,h', 'test', '--files-per-part', '1')['source_id']
        status = run('large-source', 'scan', db, sid, '--steps', '10')
        assert status['remaining'] == 0, status
    else:
        sid = run('ingest', '--root', source, '--data-dir', db, '--embedding', 'test')['source_id']
    symbol, state, targets, probe = CASES[case]
    result = run('impact', '--symbol', symbol, '--state', state, '--data-dir', db)
    rows = result['evidence']
    assert result['stale_files'] == 0
    assert all(row['source_id'] == sid for row in rows)
    assert any(r['symbol'] == symbol and r['role'] == 'definition' for r in rows)
    points = {(r['file_name'], r['line']) for r in rows}
    assert set(targets) <= points, (case, targets, points)
    probes = {p['kind']: [rows[i]['line'] for i in p['evidence']] for p in result['probes']}
    assert probe is None or probe in probes, (case, probes)
    # Verify each quote against its own version, even when several rows
    # refer to the same chunk. Never use the SQL catalog as a citation.
    verified = {}
    for r in rows:
        key = r['object_id'], r['file_version']
        if key not in verified:
            proof = run('evidence', '--data-dir', db, '--object-id', key[0], '--file-version', str(key[1]))
            assert proof['status'] == 'current' and proof['source']['source_id'] == sid
            verified[key] = proof['text'].encode()
        text = verified[key]
        assert r['excerpt'].encode() == text[r['excerpt_start_byte']:r['excerpt_end_byte']]
    return dict(symbol=symbol, state=state, targets=targets, probes=probes,
                callers=result['expanded_callers'], truncated=result['truncated'],
                quotes=len(rows), objects=len(verified))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--kb', type=Path, required=True)
    p.add_argument('--pg-source', type=Path, required=True)
    p.add_argument('--og-input', type=Path, required=True)
    p.add_argument('--report', type=Path, required=True)
    args = p.parse_args()
    frozen = json.loads((ROOT/'docs/measurements/og-blind-frozen.json').read_text('utf8'))
    pg = json.loads((ROOT/'docs/measurements/pg-blind.json').read_text('utf8'))
    results = {}
    for case in CASES:
        with TemporaryDirectory() as tmp:
            source = Path(tmp)/'input'
            if case.startswith('og'):
                files = {name: digest for name, digest in frozen[case]['input_sha256'].items() if name.endswith(('.cpp', '.h'))}
                origin = args.og_input / case
            else:
                files = {name: pg['variants']['before']['sources'].get(name.removeprefix('src/backend/'))
                         for name in INPUTS[case]}
                origin = args.pg_source
            hashes = {}
            for name, pin in files.items():
                source_file = origin/name
                body = source_file.read_bytes()
                hashes[name] = sha256(body).hexdigest()
                if pin and pin != hashes[name]:
                    raise ValueError('expected original ' + name)
                target = source/name
                target.parent.mkdir(exist_ok=True, parents=True)
                target.write_bytes(body)
            entry = results[case] = dict(inputs=hashes)
            for mode in ['regular', 'sharded']:
                entry[mode] = check(args.kb.resolve(), source, Path(tmp)/mode, case, mode == 'sharded')
                print(case, mode, entry[mode]['probes'], flush=True)
    args.report.write_text(json.dumps(results, indent=2) + '\n', encoding='utf8')


if __name__ == '__main__':
    main()
