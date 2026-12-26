"""Grade frozen source, ordinary lexical, and log-aware runs. Never imported by retrieval."""
from hashlib import sha256
import argparse
import json
from pathlib import Path

# Cross-version openGauss mappings are manual checks on the pinned source tree.
OG = {
    'o01': ['storage/access/transam/xlog.cpp', 10686],
    'o02': ['storage/replication/walsender.cpp', 3290],
    'o03': ['storage/replication/walsender.cpp', 4265],
    'o04': ['storage/replication/walreceiverfuncs.cpp', 738],
    'o05': ['process/tcop/postgres.cpp', 11776],
    'o06': ['optimizer/commands/user.cpp', 4361],
    'o07': None,
}
OG_ARCHIVE = '7414b336cab9d2d91baee6d1bbdf1825911496e4ec176606e34c13ffc1416263'
PG_ARCHIVE = '9cf136a703d8ee2f83465c43be4e9e8e7930c82b0bfba13be7e2537be769ac55'


def targets(manifest, oracle):
    if oracle is None:
        if manifest['archive'] != OG_ARCHIVE:
            raise ValueError('unexpected openGauss archive')
        return {key: ['src/gausskernel/' + row[0], row[1]] if row else None
                for key, row in OG.items()}
    if manifest['archive'] != PG_ARCHIVE:
        raise ValueError('expected PostgreSQL 17.12')
    result = {}
    for key, (name, line, function) in json.loads(oracle.read_bytes()).items():
        matches = [p for p in manifest['files'] if p.startswith('src/backend/') and Path(p).name == name]
        if len(matches) != 1:
            raise ValueError((key, name, matches))
        result[key] = [matches[0], line, function]
    return result


def grade(results, truth, files):
    summary = dict(top1=0, top5=0, near=0, total=0, abstained=0, insufficient=0)
    if set(results) != set(truth):
        raise ValueError('missing or extra cases')
    for key, target in truth.items():
        rows = results[key]
        if (len(rows) > 5 or len(set(r[0] for r in rows)) != len(rows)
                or any(path not in files or lo != hi or lo < 1 for path, lo, hi in rows)):
            raise ValueError(key)
        if not target:
            summary['insufficient'] += 1
            summary['abstained'] += not rows
            continue
        summary['total'] += 1
        for rank, (path, line, _) in enumerate(rows, 1):
            if path == target[0]:
                summary['top1'] += rank == 1
                summary['top5'] += 1
                summary['near'] += abs(line - target[1]) <= 5
    return summary


def compare(root, inputs, runs, oracle):
    manifest = json.loads((root/'manifest.json').read_bytes())
    truth = targets(manifest, oracle)
    if set(truth) != set(json.loads(inputs.read_bytes())['incidents']):
        raise ValueError('oracle mismatch')
    report = dict(archive=manifest['archive'], files=len(manifest['files']),
                  input=sha256(inputs.read_bytes()).hexdigest(), objects=sum(manifest['objects']),
                  targets=truth, arms={})
    for arm, path in zip(('source', 'plain', 'kb'), runs, strict=True):
        run = json.loads(path.read_bytes())
        if (run['arm'] != arm or any(report[k] != run[k] for k in ('archive', 'files', 'input'))
                or run['objects'] != (None if arm == 'source' else report['objects'])):
            raise ValueError('incomparable run ' + str(path))
        scores = grade(run['results'], truth, manifest['files'])
        print(arm, scores)
        report['arms'][arm] = dict(scores=scores, sha256=sha256(path.read_bytes()).hexdigest(),
                                   hits={key: [[p, line] for p, line, _ in rows]
                                         for key, rows in run['results'].items()})
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('input', type=Path)
    parser.add_argument('runs', type=Path, nargs=3, help='source plain kb')
    parser.add_argument('output', type=Path)
    parser.add_argument('--pg-oracle', type=Path)
    args = parser.parse_args()
    report = compare(args.root, args.input, args.runs, args.pg_oracle)
    args.output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf8')
