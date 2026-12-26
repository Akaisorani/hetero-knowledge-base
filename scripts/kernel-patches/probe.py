"""Run independent SQL probes on a disposable, socket-only PostgreSQL cluster."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile


def probe(bindir, cases):
    binary = bindir.resolve()
    version = subprocess.check_output([binary/'postgres', '-V'], text=True).strip()
    results = {}
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
        path = Path(tmp)
        subprocess.run([binary/'initdb', '-D', path/'data', '-A', 'trust', '--locale=C',
                        '-E', 'UTF8', '--no-sync'], check=True, stdout=subprocess.DEVNULL)
        ctl = [binary/'pg_ctl', '-D', path/'data', '-w', '-s']
        subprocess.run([*ctl, '-l', path/'server.log', '-o',
                        f"-h '' -k {tmp} -c statement_timeout=5000 -c jit=off", 'start'], check=True)
        try:
            for key, sql in cases.items():
                cmd = [binary/'psql', '-XqAt', '-h', tmp, '-d', 'postgres', '-v',
                       'ON_ERROR_STOP=1', '-v', 'VERBOSITY=terse', '-P', 'null=<NULL>']
                p = subprocess.run(cmd, text=True, input='BEGIN;\n'+sql+'\nROLLBACK;\n',
                                   capture_output=True, timeout=15)
                results[key] = dict(rc=p.returncode, rows=p.stdout.splitlines(),
                                    log=p.stderr.strip())
        finally:
            subprocess.run([*ctl, '-m', 'immediate', 'stop'], check=True)
    return dict(version=version, results=results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('bin', 'sql', 'output'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--blind', type=Path)
    args = parser.parse_args()
    cases = json.loads(args.sql.read_bytes())
    observed = probe(args.bin, cases)
    args.output.write_text(json.dumps(observed, indent=2)+'\n')
    if args.blind:
        fields = {key: dict(engine='PostgreSQL '+observed['version'].split()[-1],
                            log=sql+'\n'+r['log'], stack=[], config=dict(jit='off', locale='C'),
                            metrics=dict(rows=r['rows'], client_rc=r['rc']))
                  for key, sql in cases.items() for r in [observed['results'][key]]}
        args.blind.write_text(json.dumps(fields, indent=2)+'\n')


if __name__ == '__main__':
    main()
