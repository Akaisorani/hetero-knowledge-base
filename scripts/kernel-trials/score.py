"""Audit frozen inputs, human cause review, approved SQL and Linux observations."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

NO_ACTION = {'C4', 'D4'}


def read(folder, name, expected=None):
    data = (folder/name).read_bytes()
    if expected and sha256(data).hexdigest() != expected:
        raise ValueError(f'changed artifact: {name}')
    return json.loads(data)


def score(folder):
    pin = read(folder, 'frozen.json')
    fields = read(folder, 'blind.json', pin['input_sha256'])
    evidence = read(folder, 'context.json', pin['context_sha256'])
    if evidence['input_sha256'] != pin['input_sha256'] or evidence['seconds'] != pin['retrieval_seconds']:
        raise ValueError('evidence mismatch')
    review = read(folder, 'review.json')
    result = {}
    for arm in ('direct', 'kb'):
        meta = pin['arms'][arm]
        response = read(folder, arm+'-answer.json', meta['sha256'])['cases']
        patches = read(folder, arm+'.json')
        runs = [read(folder, f'{arm}-{v}.json') for v in [0, 1]]
        keys = set(fields)
        actionable = keys - NO_ACTION
        missing = keys & NO_ACTION
        if (set(response) != keys or set(patches) != keys or set(review[arm]) != keys
                or any(set(data) != actionable for data in runs)):
            raise ValueError('incomplete or unexpected records')
        if any(patches[k] != response[k]['sql'] for k in fields):
            raise ValueError('SQL differs from submission')
        if any(type(review[arm][k]) is not bool for k in keys):
            raise ValueError('human review must be a boolean per case')
        passed = {k for k in actionable if patches[k].strip() and all(data[k]['ok'] is True for data in runs)}
        cause = {k for k in actionable if review[arm][k]}
        result[arm] = dict(total=len(actionable), cause=len(cause), repair=len(passed),
                           both=len(passed & cause), controls=len(missing),
                           abstained=sum(not patches[k].strip() and review[arm][k] for k in missing),
                           failed=sorted(actionable - (passed & cause)),
                           seconds=meta['seconds'], total_seconds=meta['total_seconds'])
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path, nargs='+')
    for item in parser.parse_args().folder:
        print(item, json.dumps(score(item), indent=2))
