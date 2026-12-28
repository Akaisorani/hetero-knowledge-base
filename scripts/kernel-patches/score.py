"""Validate the blinded experiment and score independent kernel patches."""
import argparse
import json
from pathlib import Path

from freeze import ARMS, HERE, digest, read, verify


def classify(visible, holdout, baseline, target):
    keys = set(visible) | set(holdout)
    if keys != set(baseline) or keys != set(target) or set(visible) & set(holdout):
        raise ValueError('incomplete probes')
    if any(r['rc'] or r['log'] for r in target.values()):
        raise ValueError('reference must succeed')
    variants = {k: [] for k in visible}
    controls = {k: [] for k in visible}
    for key in holdout:
        case, sep, suffix = key.partition('.')
        if not sep or not suffix or case not in visible:
            raise ValueError('unknown variant '+key)
        group = controls if baseline[key] == target[key] else variants
        group[case].append(key)
    for k in visible:
        if baseline[k] == target[k] or not variants[k] or not controls[k]:
            raise ValueError('non-discriminating probes '+k)
    return variants, controls


def grade(run, decision, key, variants, controls, target):
    if not all(type(decision[k]) is bool for k in ('cause', 'compliant')) or not decision['reason']:
        raise ValueError('missing review')
    built = run['status'] == 'built'
    required = [key, *variants, *controls]
    if built and set(run['rows']) != set(required):
        raise ValueError('missing run '+key)
    passed = {k: built and run['rows'][k] == target[k] for k in required}
    return dict(cause=decision['cause'], built=built, visible=passed[key],
                variants=sum(passed[k] for k in variants), controls=sum(passed[k] for k in controls),
                repair=decision['compliant'] and all(passed.values()),
                missed=[k for k in required if not passed[k]])


def score(folder):
    frozen = verify(folder)
    replay = read(folder/'replay.json')
    review = read(folder/'review.json')
    if replay['frozen'] != digest(folder/'frozen.json') or review['replay'] != digest(folder/'replay.json'):
        raise ValueError('changed evaluation')
    if replay['baseline']['version'].split()[-1] != '17.2' or replay['target']['version'].split()[-1] != '17.12':
        raise ValueError('unexpected version')
    baseline, target = (replay[k]['results'] for k in ('baseline', 'target'))
    blind = read(folder/'blind.json')
    visible, holdout = read(HERE/'public.json'), read(HERE/'holdout.json')
    variants, controls = classify(visible, holdout, baseline, target)
    for k, sql in visible.items():
        row = baseline[k]
        if (blind[k]['log'] != sql+'\n'+row['log'] or
                blind[k]['metrics'] != dict(rows=row['rows'], client_rc=row['rc'])):
            raise ValueError('failed reproduction '+k)
    results = {}
    for arm in ARMS:
        info = frozen['arms'][arm]
        evidence = replay['arms'][arm]
        if info['sha256'] != evidence['sha256']:
            raise ValueError('patch mismatch')
        rows = {k: grade(evidence['runs'][k], review[arm][k], k, variants[k], controls[k], target)
                for k in sorted(visible)}
        counts = {name: sum(r[name] for r in rows.values())
                  for name in ('cause', 'built', 'visible', 'variants', 'controls', 'repair')}
        results[arm] = dict(seconds=info['seconds'], counts=counts, cases=rows)
    paired = {k: [q for q in sorted(visible) if results['direct']['cases'][q][k] !=
                  results['kb']['cases'][q][k]] for k in ('cause', 'repair')}
    return dict(cases=len(visible), variants=sum(map(len, variants.values())),
                controls=sum(map(len, controls.values())), arms=results, discordant=paired,
                saturated=all(results[a]['counts']['repair'] == len(visible) for a in ARMS))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    args = parser.parse_args()
    print(json.dumps(score(args.folder), indent=2))
