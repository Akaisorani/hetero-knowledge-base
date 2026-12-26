"""Compare static hints with real preprocessing and a two-thread execution."""
from pathlib import Path
from tempfile import TemporaryDirectory
import argparse
import json
import os
import subprocess

HEADER = """#pragma once
#include <atomic>
extern std::atomic<int> ready;
void Publish(int value);
extern void (*dispatch)(int);
#define SEND(value) Publish(value)
"""
IMPL = """#include "wire.h"
std::atomic<int> ready(0);
void (*dispatch)(int);
void Publish(int value) { ready = value; }
void Other(int value) { ready = 2 * value; }
void Configure() {
#if ENABLE_FAST
    dispatch = &Publish;
#else
    dispatch = &Other;
#endif
}
"""
CLIENT = """#include "wire.h"
#include <thread>
void Configure();
int observed;
void Producer() {
    int payload = 7;
#if USE_MACRO
    SEND(payload);
#else
    dispatch(payload);
#endif
}
void Consumer() {
    while (!(observed = ready.load())) std::this_thread::yield();
}
int main() {
    Configure();
    std::thread reader(Consumer);
    std::thread writer(Producer);
    writer.join();
    reader.join();
    return observed;
}
"""


def verify(kb, work):
    src = work/'src'
    src.mkdir()
    for path, data in [('wire.h', HEADER), ('impl.cpp', IMPL), ('client.cpp', CLIENT)]:
        (src/path).write_text(data, encoding='ascii')

    def run(*args):
        return json.loads(subprocess.check_output([kb, *args, '--data-dir', work/'db'], timeout=60))

    run('ingest', '--root', src, '--embedding', 'test')
    result = run('impact', '--symbol', 'Publish', '--state', 'ready')
    rows = result['evidence']
    calls = {rows[i]['binding']['name']: edge for edge in result['indirect_candidates']
             for i, j in [edge['evidence']] if rows[j]['owner'] == 'Producer'}
    if not {'dispatch', 'SEND'} <= calls.keys() or calls['SEND'].get('possible_expansion') != 'Publish(payload)':
        raise AssertionError((calls, [(r['owner'], r['symbol'], r.get('binding')) for r in rows]))
    if not any(rows[i]['owner'] == 'Publish' and rows[j]['owner'] == 'Consumer'
               for pair in result['state_candidates'] for i, j in [pair['evidence']]):
        raise AssertionError(result['state_candidates'])
    if not any('#if ENABLE_FAST' in r.get('local_directives', []) for r in rows):
        raise AssertionError('missing branch')
    for fast, macro, expected in [(0, 0, 14), (1, 0, 7), (0, 1, 7)]:
        windows = os.name == 'nt'
        exe = work/('probe.exe' if windows else 'probe')
        opts = [f'-DENABLE_FAST={fast}', f'-DUSE_MACRO={macro}']
        compiler = ['cl', '/nologo', '/EHsc', '/std:c++17'] if windows else ['c++', '-std=c++17', '-pthread']
        build = compiler + opts + [src/'impl.cpp', src/'client.cpp']
        build += ['/Fe:' + str(exe)] if windows else ['-o', exe]
        subprocess.run(build, cwd=work, check=True, timeout=90)
        rc = subprocess.run([exe], cwd=work, timeout=10).returncode
        if rc != expected:
            raise AssertionError((fast, macro, expected, rc))
        print(f'ENABLE_FAST={fast} USE_MACRO={macro} observed={rc}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kb', type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        verify(args.kb.resolve(), Path(tmp))
