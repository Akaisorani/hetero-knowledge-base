"""Pin submissions before opening the evaluation rubric. Never execute model text here."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path


def freeze(folder, digests):
    fields = (folder/'blind.json').read_bytes()
    inputs = json.loads(fields)
    context = json.loads((folder/'context.json').read_bytes())
    digest = sha256(fields).hexdigest()
    if context['input_sha256'] != digest or set(context['results']) != set(inputs):
        raise ValueError('wrong evidence input')
    result = dict(input_sha256=digest, context_sha256=sha256((folder/'context.json').read_bytes()).hexdigest(),
                  retrieval_seconds=context['seconds'], arms={})
    for name, expected in zip(['direct', 'kb'], digests, strict=True):
        path = folder/f'{name}-answer.json'
        data = path.read_bytes()
        if sha256(data).hexdigest() != expected.lower():
            raise ValueError('changed answer ' + name)
        answer = json.loads(data.decode('utf-8-sig'))
        start = datetime.fromisoformat(answer['started_utc'].replace(' UTC', '+00:00'))
        end = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        elapsed = (end-start).total_seconds()
        if not 0 < elapsed <= 300:
            raise ValueError((name, elapsed))
        if set(answer['cases']) != set(inputs):
            raise ValueError('incomplete submission')
        for values in answer['cases'].values():
            if not all(isinstance(values.get(k), str) for k in ('cause', 'sql', 'test')):
                raise ValueError('invalid response')
        result['arms'][name] = dict(sha256=expected.lower(), started=start.isoformat(), finished=end.isoformat(),
                                    seconds=round(elapsed, 3), total_seconds=round(
                                        elapsed + (context['seconds'] if name == 'kb' else 0), 3))
    with (folder/'frozen.json').open('x', encoding='utf8') as out:
        json.dump(result, out, indent=2)
        out.write('\n')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('digests', nargs=2, help='direct and kb SHA-256 reported by the agents')
    args = parser.parse_args()
    print(json.dumps(freeze(args.folder, args.digests), indent=2))
