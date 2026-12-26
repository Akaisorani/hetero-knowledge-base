"""Build disjoint lexical indexes from every C/C++ input in a clean upstream archive."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tarfile

EXT = ('.c', '.cpp', '.h')


def build(kb, archive, output, expected):
    if sha256(archive.read_bytes()).hexdigest() != expected:
        raise ValueError('unexpected upstream archive')
    output.mkdir(parents=True, exist_ok=False)
    # Only regular source members. No checkout, git history, symlink, or answer mounts.
    files = {}
    part, size = 0, 0
    with tarfile.open(archive, 'r|*') as tar:
        for member in tar:
            if not member.isfile() or not member.name.lower().endswith(EXT):
                continue
            path = Path(member.name)
            if path.anchor or '..' in path.parts or ':' in member.name or len(path.parts) < 2:
                raise ValueError(member.name)
            if size and size + member.size > 20_000_000:
                part, size = part + 1, 0
            size += member.size
            rel = Path(*path.parts[1:])
            dest = output / str(part) / 'src' / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            data = tar.extractfile(member).read()
            with dest.open('xb') as f:
                f.write(data)
            files[rel.as_posix()] = [part, sha256(data).hexdigest()]
    if not files:
        raise ValueError('empty source')
    def index(i):
        base = output / str(i)
        raw = subprocess.check_output([kb, 'ingest', '--root', base/'src', '--data-dir', base/'db',
                                       '--embedding', 'test', '--extensions', 'c,cpp,h', '--max-files', '50000'])
        stats = json.loads(raw)
        count = sum(n == i for n, _ in files.values())
        print(i, count, stats['scan']['indexed'], stats['objects'], flush=True)
        if stats['scan']['indexed'] != count or stats['scan']['failed_paths']:
            raise RuntimeError(stats['scan'])
        return stats['objects']
    with ThreadPoolExecutor(max_workers=3) as pool:
        objects = list(pool.map(index, range(part+1)))
    manifest = dict(archive=expected, files=files, objects=objects)
    (output/'manifest.json').write_text(json.dumps(manifest), encoding='utf8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ['kb', 'archive', 'output']:
        parser.add_argument(name, type=Path)
    parser.add_argument('sha256')
    args = parser.parse_args()
    build(args.kb.resolve(), args.archive, args.output.resolve(), args.sha256)
