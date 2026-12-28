"""Run only reviewed C edits, in a disposable unprivileged Linux environment."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import time

from freeze import ARMS, HERE, digest, read, verify
from probe import probe


def apply_edits(tree, edits):
    sources = {}
    for edit in edits:
        name = edit['path']
        if not re.fullmatch(r'src/(backend/[\w/]+\.c|include/[\w/]+\.h)', name):
            raise ValueError('outside scope')
        path = tree/name
        if not path.is_file() or path.resolve() != path.absolute():
            raise ValueError('not a regular source')
        text = sources.get(path)
        if text is None:
            text = path.read_text(encoding='utf8')
        old = edit['old']
        if not old or text.count(old) != 1 or old == edit['new']:
            raise ValueError('invalid replacement '+name)
        sources[path] = text.replace(old, edit['new'])
    for path, text in sources.items():
        path.write_text(text, encoding='utf8')
    return any(p.suffix == '.h' for p in sources)


def candidate(tree, install, edits, sql):
    if not edits:
        return dict(status='abstain')
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
        copy = Path(tmp)/'source'
        shutil.copytree(tree, copy, symlinks=True)
        try:
            rebuild = apply_edits(copy, edits)
        except ValueError as error:
            return dict(status='rejected', error=str(error))
        # Always start with pristine objects. Invalidate all backend objects for
        # header changes even when the original build didn't use --enable-depend.
        backend = copy/'src/backend'
        if rebuild:
            for obj in backend.rglob('*.o'):
                if obj.is_file() and not obj.is_symlink():
                    obj.unlink()
        started = time.monotonic()
        build = subprocess.run(['make', '-s', '-j2', '-C', backend],
                               capture_output=True, text=True, timeout=600)
        seconds = round(time.monotonic()-started, 3)
        if build.returncode:
            return dict(status='build_failed', seconds=seconds,
                        error=build.stderr.replace(str(copy), '<tree>')[:1200])
        pg = Path(tmp)/'pg'
        shutil.copytree(install, pg, symlinks=True)
        shutil.copy2(backend/'postgres', pg/'bin/postgres')
        observed = probe(pg/'bin', sql)
        return dict(status='built', seconds=seconds, binary=digest(pg/'bin/postgres'),
                    rows=observed['results'])


def replay(folder, tree, install, reference, *, prober=probe, worker=candidate):
    frozen = verify(folder)
    cases = read(HERE/'public.json')
    sql = {**cases, **read(HERE/'holdout.json')}
    baseline = prober(install/'bin', sql)
    target = prober(reference/'bin', sql)
    report = dict(frozen=digest(folder/'frozen.json'), baseline=baseline, target=target, arms={})
    for arm in ARMS:
        submitted = read(folder/f'{arm}-answer.json')['cases']
        runs = {}
        for key in sorted(cases):
            relevant = {k: s for k, s in sql.items() if k.split('.')[0] == key}
            runs[key] = worker(tree, install, submitted[key]['edits'], relevant)
            print(arm, key, runs[key]['status'], flush=True)
        report['arms'][arm] = dict(sha256=frozen['arms'][arm]['sha256'], runs=runs)
        (folder/f'{arm}-run.json').write_text(json.dumps(report['arms'][arm], indent=2)+'\n',
                                             encoding='utf8', newline='\n')
    (folder/'replay.json').write_text(json.dumps(report, indent=2)+'\n',
                                      encoding='utf8', newline='\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ('folder', 'tree', 'install', 'reference'):
        parser.add_argument(field, type=Path)
    parser.add_argument('--reviewed', action='store_true')
    args = parser.parse_args()
    if not args.reviewed or not os.geteuid() or [n for _, n in socket.if_nameindex()] != ['lo']:
        parser.error('requires reviewed edits, non-root and loopback-only network')
    replay(args.folder, args.tree, args.install, args.reference)
