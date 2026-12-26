"""Read-only incident evidence from a kernel_corpus index. No answer or fixture dependency."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import time


def words(text):
    return set(re.findall(r'[a-z][a-z0-9]{2,}', text.lower()))


def terms(field, brief=False):
    log = field['log']
    message = re.search(r'ERROR:\s+([^\n]+)', log)
    if message:
        clean = re.sub(r'''"[^"]*"|'[^']*'|\d+''', ' ', message[1])
        yield 'log: ' + ' '.join(clean.split())[:220]
    for frame in field['stack'][:2]:
        if re.fullmatch(r'[A-Za-z_]\w+', frame):
            yield frame
    if brief:
        meta = ' '.join(str(x) for x in field['metrics'].values())
        yield from re.findall(r'(?i)\busing\s+(\w+)', meta)[:1]
        yield from re.findall(r'\b[A-Z][a-zA-Z]+Lock\b', meta)[:2]
    funcs = re.findall(r'(?i)\b([a-z_]\w*)\s*\(', log)
    if brief:
        funcs = [f for f in funcs if f.lower() not in {'select', 'using', 'explain', 'count', 'where'}]
    yield from list(dict.fromkeys(f for f in funcs if len(f) >= 5))[:2]
    yield from [k for k in field['config'] if '_' in k and k not in
                ('patch_scope', 'service_contract')][:3]


def run(kb, db, *args):
    return json.loads(subprocess.check_output([kb, *args, '--data-dir', db], timeout=60))


class Evidence:
    def __init__(self, kb, root):
        self.kb = kb
        self.root = root.resolve()
        self.index = json.loads((root/'manifest.json').read_bytes())

    @lru_cache(maxsize=96)
    def search(self, part, term):
        base = self.root/str(part)
        data = run(self.kb, base/'db', 'search', term, '--retrieval-mode', 'lexical',
                   '--hops', '0', '--top-k', '12', '--limit', '12')
        if data['missing_objects'] or data['stale_sources']:
            raise ValueError('incomplete search')
        for hit in data['evidence']:
            source = hit['source']
            path = Path(source['path']).relative_to(base/'src').as_posix()
            if self.index['files'][path] != [part, source['file_hash']]:
                raise ValueError('untracked file')
            hit['relative'] = path
        return data['evidence']

    @lru_cache(maxsize=128)
    def original(self, part, path):
        body = (self.root/str(part)/'src'/path).read_bytes()
        if self.index['files'][path] != [part, sha256(body).hexdigest()]:
            raise ValueError('changed file')
        return body.decode('utf8', errors='replace').splitlines()

    def incident(self, row, brief=False):
        # Context lines of a verified hit can name a callback, a flag registry,
        # or an error-producing branch absent from the displayed excerpt.
        queries = list(dict.fromkeys(terms(row, brief)))
        jobs = [(p, t) for t in queries for p in range(len(self.index['objects']))]
        picks = {}
        catalogs = {}
        vocabulary = words(row['log'])
        with ThreadPoolExecutor(max_workers=4) as pool:
            for (part, term), hits in zip(jobs, pool.map(lambda pair: self.search(*pair), jobs)):
                for rank, hit in enumerate(hits):
                    path = hit['relative']
                    src = hit['source']
                    lines = self.original(part, path)
                    low = max(0, src['start_line'] - 25)
                    high = min(len(lines), src['end_line'] + 35)
                    for i in range(low, high):
                        line = lines[i].strip()
                        direct = term.lower() in line.lower()
                        option = re.search(r'\{\s*"(\w+)"\s*,\s*([A-Z_0-9]+)', line)
                        if brief and term in row['config'] and re.search(
                                rf'\b{re.escape(term)}\s*\[\w*\]\s*=\s*\{{', line):
                            for j in range(i+1, min(i+129, len(lines))):
                                if lines[j].strip().startswith('};'):
                                    break
                                entry = re.search(r'\{\s*"(\w+)"\s*,\s*[A-Z_0-9]+', lines[j])
                                if entry:
                                    catalogs.setdefault((term, path), {})[j] = entry[1]
                        common = vocabulary & words(line)
                        if not (direct or option and common or term.startswith('log: ') and len(common) >= 2):
                            continue
                        weight = min(6, len(common)) + 3 * direct + 4 * bool(option and common)
                        weight += int('"' in line or '(' in line) - rank / 15
                        key = (term, path, i)
                        if key not in picks or weight > picks[key][0]:
                            picks[key] = (weight, part, hit)
        rows = []
        seen = set()
        for term in queries:
            count = 0
            for (t, path, i), (_, part, hit) in sorted(picks.items(), key=lambda x: -x[1][0]):
                if t != term or (path, i) in seen:
                    continue
                lines = self.original(part, path)
                seen.add((path, i))
                snippet = ' '.join(line.strip() for line in lines[max(0, i-1):i+2])
                rows.append(dict(term=t, path=path, line=i+1, context=snippet[:350],
                                 object_id=hit['object_id'], version=hit['source']['version'],
                                 anchor=[hit['source']['start_line'], hit['source']['end_line']]))
                count += 1
                if count == 3:
                    break
        if not brief:
            return rows
        # Preserve ambiguous alternatives rather than suggesting a particular SET.
        # Deduplicate registry entries across overlapping source windows.
        notes = []
        for (term, path), opts in catalogs.items():
            if len(opts) >= 3:
                notes.append(f"{path}:{min(opts)+1}-{max(opts)+1} {term} candidates: " +
                             ', '.join(opts[i] for i in sorted(opts)))
        for term in queries:
            if any(t == term for t, _ in catalogs):
                continue
            match = next((r for r in rows if r['term'] == term), None)
            if match:
                notes.append(f"{match['path']}:{match['line']} {match['context'][:210]}")
        return notes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('kb', 'pg', 'og', 'fields', 'output'):
        parser.add_argument(arg, type=Path)
    parser.add_argument('--brief', action='store_true')
    args = parser.parse_args()
    started = time.monotonic()
    sources = {'PostgreSQL': Evidence(args.kb, args.pg), 'openGauss': Evidence(args.kb, args.og)}
    raw = args.fields.read_bytes()
    results = {}
    for key, row in json.loads(raw).items():
        t = time.monotonic()
        engine = row['engine'].split()[0]
        rows = sources[engine].incident(row, args.brief)
        results[key] = dict(seconds=round(time.monotonic()-t, 3), evidence=rows)
        print(key, len(rows), results[key]['seconds'], flush=True)
    total = round(time.monotonic()-started, 3)
    report = dict(seconds=total, input_sha256=sha256(raw).hexdigest(), results=results)
    args.output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf8')


if __name__ == '__main__':
    main()
