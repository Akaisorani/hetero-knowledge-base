"""Locate diagnostic evidence from fields only. This process has no scoring input."""
from collections import Counter
from hashlib import sha256
import argparse
import json
from pathlib import Path
import re
import subprocess


def tokens(text):
    return re.findall(r'[a-z_][a-z_0-9]{2,}', text.lower())


def query(row):
    if set(row) - {'log', 'stack', 'metrics', 'config', 'sqlstate'}:
        raise ValueError('unexpected field')
    # Strip quoted instance names, PID values and SQLSTATE. Never supply paths.
    line = re.sub(r'"[^"]*"|\b\d+\b', ' ', row.get('log', ''))
    stack = row.get('stack', [])
    if len(tokens(line)) < 2 and not stack:
        return ''
    return ' '.join(tokens(' '.join([line, *stack]))[:64])


def call(kb, db, *args):
    return json.loads(subprocess.check_output([kb, *args, '--data-dir', db], timeout=90))


def indexed(kb, root, manifest, q, phrases):
    for n in range(len(manifest['objects'])):
        base = root / str(n)
        response = call(kb, base/'db', 'search', ('log: ' if phrases else '') + q, '--retrieval-mode', 'lexical',
                        '--top-k', '20', '--limit', '20', '--hops', '0')
        if response['stale_sources'] or response['missing_objects']:
            raise RuntimeError('stale index')
        for hit in response['evidence']:
            src = hit['source']
            path = Path(src['path']).relative_to(base/'src').as_posix()
            if manifest['files'][path] != [n, src['file_hash']]:
                raise ValueError('untracked result')
            yield path, src['start_line'], src['end_line'], hit['excerpt'], hit


def sources(root, manifest):
    for path, (part, expected) in manifest['files'].items():
        data = (root/str(part)/'src'/path).read_bytes()
        if sha256(data).hexdigest() != expected:
            raise ValueError('modified source ' + path)
        yield path, data.decode('utf8', errors='replace')


def score(text, words, sequence=None, hits=None):
    sequence = sequence if sequence is not None else tokens(text)
    if hits is None:
        hits = len(set(words).intersection(sequence))
    if not hits:
        return 0
    # Break ties on adjacent pairs (including repeats), then prefer diagnostic
    # string literals over comments repeating the same wording.
    pairs = set(zip(words, words[1:])).intersection(zip(sequence, sequence[1:]))
    literal = '"' in text and not text.lstrip().startswith(('*', '//', '/*'))
    return hits + .6 * len(pairs) / len(words) + .2 * literal + .1 * hits / len(sequence)


def direct(root, manifest, queries):
    # A single streaming pass over the entire tree for all source-only queries.
    # Keep the best line per file for each question. No HKB, database, or indexes.
    wanted = {}
    for k, q in queries.items():
        for word in q.split():
            wanted.setdefault(word, set()).add(k)
    best = {k: {} for k in queries}
    terms = {k: q.split() for k, q in queries.items()}
    for path, body in sources(root, manifest):
        for i, line in enumerate(body.splitlines(), 1):
            count = Counter()
            words = tokens(line)
            for term in set(words):
                count.update(wanted.get(term, ()))
            for key, hits in count.items():
                previous = best[key].get(path, (0,))[0]
                if hits + 1 < previous:
                    continue
                value = score(line, terms[key], words, hits)
                if value > previous:
                    best[key][path] = (value, i, i, None)
    return best


def locate(root, manifest, queries, kb, phrases=True):
    if kb is None:
        candidates = direct(root, manifest, queries)
    else:
        candidates = {k: {} for k in queries}
        for k, q in queries.items():
            if not q:
                continue
            for path, lo, hi, body, hit in indexed(kb, root, manifest, q, phrases):
                words = q.split()
                value = max((score(line, words) for line in body.splitlines()), default=0)
                if value > candidates[k].get(path, (0,))[0]:
                    candidates[k][path] = (value, lo, hi, hit)
    result = {}
    for key, files in candidates.items():
        chosen = sorted(files, key=lambda p: (-files[p][0], p))[:5]
        rows = []
        for path in chosen:
            _, lo, hi, hit = files[path]
            if hit:
                db = root / str(manifest['files'][path][0]) / 'db'
                proof = call(kb, db, 'evidence', '--object-id', hit['object_id'],
                             '--file-version', str(hit['root_version']))
                if (proof['status'] != 'current' or proof['source'] != hit['source']
                        or proof['file_version'] != hit['root_version']
                        or proof['object_id'] != hit['object_id'] or hit['excerpt'] not in proof['text']):
                    raise ValueError('evidence mismatch')
                offset = proof['text'].index(hit['excerpt'])
                if 'excerpt_start_byte' in hit:
                    offset = len(proof['text'].encode()[:hit['excerpt_start_byte']].decode())
                    if not proof['text'].startswith(hit['excerpt'], offset):
                        raise ValueError('invalid excerpt offsets')
                lines = hit['excerpt'].splitlines()
                words = queries[key].split()
                lo += proof['text'].count('\n', 0, offset) + max(
                    range(len(lines)), key=lambda i: score(lines[i], words))
                hi = lo
            rows.append([path, lo, hi])
        result[key] = rows
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('root', 'input', 'output'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--kb', type=Path, help='omit for the source-only control')
    parser.add_argument('--plain', action='store_true', help='disable ordered log phrase boosts')
    args = parser.parse_args()
    root = args.root.resolve()
    manifest = json.loads((root/'manifest.json').read_bytes())
    data = args.input.read_bytes()
    queries = {key: query(row) for key, row in json.loads(data)['incidents'].items()}
    results = locate(root, manifest, queries, args.kb, not args.plain)
    with args.output.open('x', encoding='utf8') as f:
        json.dump(dict(arm=('plain' if args.plain else 'kb') if args.kb else 'source', archive=manifest['archive'],
                       input=sha256(data).hexdigest(), files=len(manifest['files']),
                       objects=sum(manifest['objects']) if args.kb else None,
                       results=results), f, indent=2)
        f.write('\n')


if __name__ == '__main__':
    main()
