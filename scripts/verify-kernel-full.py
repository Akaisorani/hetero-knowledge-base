"""Use independent processes for input capture, retrieval and only then scoring."""
import argparse
from hashlib import sha256
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent


def run(script, *args):
    subprocess.run([sys.executable, '-B', HERE/script, *args], check=True)


def evaluate(index, kb, pg_bin, output):
    output.mkdir(parents=True, exist_ok=False)
    jobs = []
    for suite in ['hold', 'pg12', 'og']:
        root = index / ('og' if suite == 'og' else 'pg12')
        paths = [output / f'{suite}-{arm}.json' for arm in ['source', 'plain', 'kb']]
        inputs = HERE/'og-incidents.json'
        extra = []
        if suite != 'og':
            inputs = output / f'{suite}-input.json'
            oracle = output / f'{suite}-oracle.json'
            run('pg_incidents.py', pg_bin, inputs, '--oracle', oracle,
                *(['--holdout'] if suite == 'hold' else []))
            extra = ['--pg-oracle', oracle]
        for result, flags in zip(paths, [[], ['--kb', kb, '--plain'], ['--kb', kb]], strict=True):
            run('kernel_locate.py', root, inputs, result, *flags)
        frozen = [sha256(p.read_bytes()).hexdigest() for p in paths]
        jobs.append((suite, root, inputs, paths, frozen, extra))
    for suite, root, inputs, paths, frozen, extra in jobs:
        if frozen != [sha256(p.read_bytes()).hexdigest() for p in paths]:
            raise RuntimeError('changed answers')
        print(suite, flush=True)
        run('kernel_grade.py', root, inputs, *paths, output/f'kernel-full-{suite}.json', *extra)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ['index', 'kb', 'pg_bin', 'output']:
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    evaluate(args.index, args.kb.resolve(), args.pg_bin.resolve(), args.output)
