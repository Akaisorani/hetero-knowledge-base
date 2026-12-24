"""Package already-built, tested federation helpers. Keep the installed kb and local models separate."""

from hashlib import sha256
from pathlib import Path
import tarfile
import zipfile

root = Path(__file__).resolve().parents[1]
target = root / "target"
output = target / "federation"
output.mkdir(exist_ok=True)
common = {
    "federation.md": root / "docs/federation.md",
    "remote-link.md": root / "docs/remote-link.md",
    "requirements-federation.txt": root / "integrations/link/requirements-federation.txt",
}
linux = output / "heterokb-federation-linux.tar.gz"
windows = output / "heterokb-federation-windows-x64.zip"
desktop = target / "desktop/release/kb-desktop.exe"
if not desktop.is_file():
    raise SystemExit("Build the release desktop with the federation UI first")
win = target / "link-engines/kb-link"
if not (win / "kb-link.exe").is_file():
    raise SystemExit("Build scripts/pack-link-helper.py --engines first")
with tarfile.open(linux, "w:gz") as dest:
    for name, path in {
        **common,
        **{f: target / "link-linux" / f for f in ("kb-link", "dsh-heterokb.tgz")},
    }.items():
        info = dest.gettarinfo(str(path), arcname=name)
        info.mode = 0o755 if name == "kb-link" else 0o644
        with path.open("rb") as stream:
            dest.addfile(info, stream)
with zipfile.ZipFile(windows, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as dest:
    for name, path in common.items():
        dest.write(path, name)
    dest.write(desktop, desktop.name)
    for path in sorted(win.rglob("*")):
        if path.is_file():
            dest.write(path, Path("runtime/link") / path.relative_to(win))
with zipfile.ZipFile(windows) as archive:
    assert archive.testzip() is None
with tarfile.open(linux) as archive:
    assert archive.getmember("kb-link").mode == 0o755
    assert archive.extractfile("kb-link").read() == (target / "link-linux/kb-link").read_bytes()
with (output / "SHA256SUMS").open("w", encoding="ascii", newline="\n") as manifest:
    for path in (windows, linux):
        h = sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1 << 20), b""):
                h.update(block)
        print(h.hexdigest(), path.name, sep="  ", file=manifest)
        print(path, path.stat().st_size)
