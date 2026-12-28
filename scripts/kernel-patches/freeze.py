"""Bind two submissions to a fixed challenge before any Linux evaluation."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path


HERE = Path(__file__).resolve().parent
ARMS = ('direct', 'kb')
FIXTURES = ('public.json', 'holdout.json', 'rubric.json')


def read(path):
    return json.loads(path.read_bytes())


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def inputs(folder):
    return {p.name: digest(p) for p in [folder/'blind.json', *(HERE/x for x in FIXTURES)]}


def verify(folder):
    manifest = read(folder/'frozen.json')
    if inputs(folder) != manifest['inputs']:
        raise ValueError('changed challenge')
    for arm in ARMS:
        if digest(folder/f'{arm}-answer.json') != manifest['arms'][arm]['sha256']:
            raise ValueError('changed answer '+arm)
    return manifest


def freeze(folder, hashes):
    visible = read(HERE/'public.json')
    blind = read(folder/'blind.json')
    rubric = read(HERE/'rubric.json')
    if set(visible) != set(blind) or set(visible) != set(rubric['causes']):
        raise ValueError('case mismatch')
    record = dict(inputs=inputs(folder), arms={})
    for arm, expected in zip(ARMS, hashes, strict=True):
        path = folder/f'{arm}-answer.json'
        if digest(path) != expected.lower():
            raise ValueError('wrong digest '+arm)
        answer = read(path)
        started = datetime.fromisoformat(answer['started_utc'].replace(' UTC', '+00:00'))
        finished = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        seconds = (finished-started).total_seconds()
        if not 0 < seconds <= rubric['budget_seconds']:
            raise ValueError((arm, seconds))
        if set(answer['cases']) != set(visible):
            raise ValueError('missing cases')
        for case in answer['cases'].values():
            if not isinstance(case['edits'], list) or not case['test'] or not case['cause']:
                raise ValueError('invalid answer')
            if arm == 'kb' and not case.get('kb'):
                raise ValueError('missing retrieval trace')
        record['arms'][arm] = dict(sha256=expected.lower(), started=started.isoformat(),
                                  finished=finished.isoformat(), seconds=round(seconds, 3))
    with (folder/'frozen.json').open('x', encoding='utf8', newline='\n') as f:
        json.dump(record, f, indent=2)
        f.write('\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('digests', nargs=2)
    args = parser.parse_args()
    freeze(args.folder, args.digests)
