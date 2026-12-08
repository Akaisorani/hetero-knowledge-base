"""Development bootstrap: pinned public assets only; never reads source documents."""
import concurrent.futures
import hashlib
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[1]
DEST = ROOT / '.local/models/multilingual-e5-small'
REVISION = '614241f622f53c4eeff9890bdc4f31cfecc418b3'
ASSETS = [
    ('onnx/model.onnx', 'model.onnx', 470268510, 'ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665'),
    ('tokenizer.json', 'tokenizer.json', 17082730, '0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39'),
]

def digest(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()

def download(asset):
    remote, name, size, expected = asset
    target = DEST / name
    if target.exists() and target.stat().st_size == size and digest(target) == expected:
        print(f'Verified cached {name}', flush=True)
        return
    # Range requests keep a slow connection from serializing the initial setup.
    # Use a distinct URL per range to avoid proxies caching a different range.
    parts = DEST / f'.{name}.parts'
    parts.mkdir(parents=True, exist_ok=True)
    width = 8 * 1024 * 1024
    ranges = [(n, start, min(start + width, size) - 1) for n, start in enumerate(range(0, size, width))]
    def fetch(part):
        n, start, end = part
        path = parts / str(n)
        if path.exists() and path.stat().st_size == end - start + 1:
            return path
        url = f'https://huggingface.co/intfloat/multilingual-e5-small/resolve/{REVISION}/{remote}?download=true&part={n}'
        subprocess.run(['curl.exe', '--silent', '--show-error', '--fail', '--location',
                        '--retry', '3', '--connect-timeout', '30', '--max-time', '300',
                        '--range', f'{start}-{end}', '--output', str(path), url], check=True)
        if path.stat().st_size != end - start + 1:
            raise RuntimeError(f'Incorrect byte range {n}')
        print(f'{name}: part {n + 1}/{len(ranges)}', flush=True)
        return path
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        paths = list(pool.map(fetch, ranges))
    temporary = target.with_suffix('.download')
    with temporary.open('wb') as output:
        for path in paths:
            with path.open('rb') as handle:
                while block := handle.read(1024 * 1024):
                    output.write(block)
    if digest(temporary) != expected:
        raise RuntimeError(f'{name} SHA256 verification failed')
    temporary.replace(target)
    for path in paths:
        path.unlink()
    parts.rmdir()
    print(f'Verified {name}: {expected}', flush=True)

if __name__ == '__main__':
    DEST.mkdir(parents=True, exist_ok=True)
    for asset in ASSETS:
        download(asset)
