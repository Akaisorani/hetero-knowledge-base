"""Check query semantics on openGauss without borrowing PostgreSQL patch results."""
import json
from pathlib import Path
import subprocess
import sys


def execute(sql):
    p = subprocess.run(['gsql', '-XqAt', '-h', str(Path.cwd()), '-p', '15642', '-d', 'postgres',
                        '-v', 'ON_ERROR_STOP=1', '-P', 'null=<NULL>'],
                       input='BEGIN;\n'+sql+'\nROLLBACK;\n', text=True,
                       capture_output=True, timeout=15, check=True)
    return p.stdout.splitlines()


def check(root):
    queries = {**json.loads((root/'public.json').read_bytes()),
               **json.loads((root/'holdout.json').read_bytes())}
    result = dict(version=execute('SELECT version();'), runs={})
    for key, sql in queries.items():
        if not key.startswith('Q3'):
            continue
        needle = 2 if key == 'Q3.b' else 0
        expr = f'{needle} IN (SELECT r.zone)'
        # The RHS has exactly one row even for NULL. Scalar equality is equivalent.
        if sql.count(expr) != 1:
            raise ValueError(key)
        rewrite = sql.replace(expr, f'r.zone={needle}')
        result['runs'][key] = dict(before=execute(sql), after=execute(rewrite), sql=rewrite)
    return result


if __name__ == '__main__':
    print(json.dumps(check(Path(sys.argv[1])), indent=2))
