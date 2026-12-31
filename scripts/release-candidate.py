"""Run release checks early. Only an explicit --draft ID can upload assets.

Never creates a release, replaces an asset or changes a public update channel.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from time import monotonic
import tarfile
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "integrations/link"))
import updates  # noqa: E402

VERSION = updates.VERSION
ENGINE = ROOT / "target/release"
API = "https://api.github.com/repos/Akaisorani/hetero-knowledge-base"
UPLOAD = "https://uploads.github.com/repos/Akaisorani/hetero-knowledge-base"
WIN = f"heterokb-windows-x64-{VERSION}-{{}}-setup.exe"
LINK = ROOT / "target/link-helper/kb-link/kb-link.exe"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def versions():
    for path in ("Cargo.toml", "apps/desktop/Cargo.toml"):
        doc = tomllib.loads((ROOT / path).read_text("utf8"))
        section = doc["package"] if "package" in doc else doc["workspace"]["package"]
        require(section["version"] == VERSION, f"Version mismatch: {path}")
    config = json.loads((ROOT / "apps/desktop/tauri.conf.json").read_bytes())
    require(config["version"] == VERSION, "Desktop version mismatch")


def run(*args, env=None):
    start = monotonic()
    subprocess.run(args, cwd=ROOT, env=env, check=True)
    print(f"PASS {args[-1]} ({monotonic() - start:.1f}s)", flush=True)


def preflight():
    cli = ENGINE / ("kb.exe" if os.name == "nt" else "kb")
    version = subprocess.check_output([cli, "--version"], text=True).strip()
    require(version == f"kb {VERSION}", "Rebuild the release CLI first")
    env = dict(os.environ, HKB_RUNTIME=str(ENGINE), PYTHONUTF8="1")
    env.pop("HKB_LINK", None)  # Exercise current sources before packaging.
    for suite in ("integrations/link", "integrations/s3", "apps/android/updates"):
        run(
            sys.executable,
            "-B",
            "-m",
            "unittest",
            "discover",
            "-f",
            "-s",
            suite,
            env=env,
        )
    run("node", "integrations/link/test_dsh_settings.mjs", env=env)
    run("node", "integrations/link/test_dsh_session.mjs", env=env)
    run("node", "--test", "scripts/test-codeagent-launcher.cjs", env=dict(env, HETEROKB_PYTHON=sys.executable))
    for test in ("updates.mjs", "local-models.mjs", "linked-search.cjs"):
        run("node", f"apps/desktop/tests/{test}", env=env)
    run(sys.executable, "-B", "integrations/link/verify_federation.py", env=env)


def verify_agent_packages(agent, dsh):
    """The portable Agent and the DSH add-on must ship the same connection client."""
    forbidden = {"kb.exe", "kb-center.exe", "kb-storage.exe", "onnxruntime.dll",
                 "lbug_shared.dll", "pyarrow", "lance", "botocore", "numpy", "real_ladybug", "aiortc", "av"}
    with zipfile.ZipFile(agent) as z:
        files = {i.filename.removeprefix("kb-link/"): i.file_size for i in z.infolist() if not i.is_dir()}
        require({"kb-link.exe", "kb-transport.exe", "dsh-heterokb.tgz"} <= files.keys(), "Incomplete portable connection client")
        require(not any(forbidden.intersection(p.split("/")) for p in files),
                "Standalone Agent contains a server component")
        clients = {n: hashlib.sha256(z.read("kb-link/" + n)).digest()
                   for n in ("kb-link.exe", "kb-transport.exe")}
    bundled = {}
    with tarfile.open(dsh, mode="r|gz") as tar:
        for member in tar:
            if not member.isfile() or not member.name.startswith("package/link/"):
                continue
            name = member.name.removeprefix("package/link/")
            require(name not in bundled, "Duplicate connection file")
            bundled[name] = member.size
            if name in clients:
                require(member.size == files[name] and
                        hashlib.file_digest(tar.extractfile(member), "sha256").digest() == clients[name],
                        "DSH connector differs from portable Agent")
    require(files == bundled, "DSH connection runtime is missing or stale")


def verify_codeagent(package, windows, linux):
    """Check the CAC clients against the two independently shipped Agents."""
    with zipfile.ZipFile(package) as cac, zipfile.ZipFile(windows) as win, tarfile.open(linux) as tar:
        require(len(cac.namelist()) == len(set(cac.namelist())), "Duplicate CAC entry")
        for name in ("kb-link.exe", "kb-transport.exe"):
            require(cac.read("windows/" + name) == win.read("kb-link/" + name),
                    f"CAC client differs from Windows Agent: {name}")
        require(cac.read("linux/kb-link") == tar.extractfile("kb-link").read(),
                "CAC client differs from Linux Agent")


def verify_linux_arch(path, kind):
    machine = {"linux": 62, "linux-aarch64": 183}[kind]
    with tarfile.open(path, "r|gz") as tar:
        for entry in tar:
            if entry.name.removeprefix("./") == "bin/kb" and entry.isfile():
                header = tar.extractfile(entry).read(20)
                require(len(header) == 20 and header[:6] == b"\x7fELF\x02\x01"
                        and int.from_bytes(header[18:20], "little") == machine,
                        f"Wrong Linux architecture: {path.name}")
                return
    raise ValueError(f"Missing Linux CLI: {path.name}")


def check_assets(directory):
    """Verify one immutable set against checksums and the signed desktop manifest."""
    plugin = json.loads((ROOT / "integrations/dsh/package.json").read_bytes())
    names = {name.format(VERSION) for name in updates.FILES.values()} | {
        WIN.format("offline"),
        "codeagent-heterokb.zip",
        "heterokb-agent-windows-x64.zip",
        f"dsh-heterokb-{plugin['version']}-windows-x64.tgz",
        "heterokb-android.apk",
        "android.json",
        "updates.json",
    }
    sums = directory / "SHA256SUMS.txt"
    expected = {}
    for line in sums.read_text("utf-8-sig").splitlines():
        sha, name = line.split()
        require(
            name in names and name not in expected,
            f"Unexpected or duplicate asset: {name}",
        )
        expected[name] = sha
    require(names == expected.keys(), f"Missing checksums: {names - expected.keys()}")
    for name, sha in expected.items():
        require(digest(directory / name) == sha, f"Checksum mismatch: {name}")
    verify_agent_packages(directory / "heterokb-agent-windows-x64.zip",
                          directory / f"dsh-heterokb-{plugin['version']}-windows-x64.tgz")
    verify_codeagent(directory / "codeagent-heterokb.zip", directory / "heterokb-agent-windows-x64.zip",
                     directory / "heterokb-agent-linux.tar.gz")
    raw = (directory / "updates.json").read_bytes()
    for kind in updates.FILES:
        item = updates.verify(raw, kind)
        if kind in ("linux", "linux-aarch64"):
            verify_linux_arch(directory / item["file"], kind)
        require(
            item["version"] == VERSION
            and item["sha256"] == expected[item["file"]]
            and item["bytes"] == (directory / item["file"]).stat().st_size,
            f"Signed manifest mismatch: {kind}",
        )
    apk = "heterokb-android.apk"
    android = json.loads((directory / "android.json").read_bytes())
    require(
        android["sha256"] == expected[apk]
        and android["bytes"] == (directory / apk).stat().st_size,
        "Android manifest mismatch",
    )
    expected[sums.name] = digest(sums)
    return expected


def github_session():
    import requests

    session = requests.Session()
    token = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")
    require(token, "Set GH_TOKEN or GITHUB_TOKEN for GitHub releases")
    session.headers["Authorization"] = "Bearer " + token
    return session


class Draft:
    def __init__(self, number):
        self.session = github_session()
        self.route = f"/releases/{number}"
        self.assets()

    def assets(self):
        response = self.session.get(API + self.route, timeout=30, allow_redirects=False)
        require(
            response.status_code == 200,
            f"Cannot read draft: HTTP {response.status_code}",
        )
        release = response.json()
        require(
            release["draft"] and release["tag_name"] == f"v{VERSION}",
            "Wrong tag or not a draft",
        )
        return {asset["name"]: asset for asset in release["assets"]}

    @staticmethod
    def check(asset, path, sha):
        require(
            asset.get("state") == "uploaded"
            and asset.get("name") == path.name
            and asset.get("size") == path.stat().st_size
            and asset.get("digest") == "sha256:" + sha,
            f"Conflicting release asset: {path.name}. Inspect the release, nothing was deleted.",
        )

    def pending(self, directory, files):
        # Fail before starting any large transfer if the draft is inconsistent.
        remote = self.assets()
        require(remote.keys() <= files.keys(), "Unexpected draft file set")
        for name, asset in remote.items():
            self.check(asset, directory / name, files[name])
        return files.keys() - remote.keys()

    def upload(self, path, sha):
        import requests

        current = self.assets()
        if path.name in current:
            self.check(current[path.name], path, sha)
            print(f"Already verified {path.name}", flush=True)
            return
        print(f"Uploading {path.name}", flush=True)
        try:
            with path.open("rb") as stream:
                result = self.session.post(
                    UPLOAD + self.route + "/assets",
                    params={"name": path.name},
                    data=stream,
                    headers={"Content-Type": "application/octet-stream"},
                    timeout=(60, 600),
                    allow_redirects=False,
                )
            require(
                result.status_code == 201,
                f"Upload failed for {path.name}: HTTP {result.status_code}",
            )
            asset = result.json()
        except requests.RequestException:
            # Lost acknowledgement: only accept a confirmed, identical remote object.
            asset = self.assets().get(path.name)
            if not asset:
                raise
        self.check(asset, path, sha)
        print(f"Verified {path.name}", flush=True)


def verify_federation_runtime(packages):
    # Both installers host a center using the same bundled Rust binary.
    for name in ("lance", "pyarrow", "onnxruntime", "numpy", "tokenizers", "real_ladybug", "botocore", "aiortc", "av", "aiohttp"):
        require(not (packages / name).exists(), f"Redundant Python engine: {name}")


def verify_bundle(folder, variant):
    runtime = folder / "runtime"
    verify_federation_runtime(runtime / "link/_internal")
    require(digest(runtime / "link/kb-transport.exe") == digest(ENGINE / "kb-transport.exe"),
            "Rebuild the connection helper with this transport")
    require(not (runtime / "cloud/_internal/botocore").exists(), "Stale storage helper")
    probe = subprocess.run([runtime / "kb-center.exe"], input=b'{"op":"grant"}\n',
                           stdout=subprocess.PIPE, timeout=30, check=True)
    require(json.loads(probe.stdout) == {"error": "rejected"}, "Missing center service")
    probe = subprocess.run([runtime / "kb.exe", "__replica"], input=b'{"op":"close_graphs"}\n',
                           stdout=subprocess.PIPE, timeout=30, check=True)
    require(json.loads(probe.stdout) == {"result": None}, "Missing native replica worker")
    require(
        digest(runtime / "link/kb-link.exe") == digest(LINK),
        "Unexpected connection helper",
    )
    meta = json.loads(
        (ROOT / "resources/models/multilingual-e5-small.json").read_bytes()
    )
    if variant == "online":
        require(
            not (runtime / "model").exists() and not (runtime / "formula").exists(),
            "Online bundle contains offline models",
        )
    else:
        for name, key in (
            ("model.onnx", "model_sha256"),
            ("tokenizer.json", "tokenizer_sha256"),
        ):
            require(digest(runtime / "model" / name) == meta[key], f"Bad model: {name}")
    run(sys.executable, "-B", "scripts/verify-windows-runtime.py", ENGINE, folder)


def windows(directory, seven, submit):
    require(shutil.which(seven), "Supply --seven-zip PATH to 7z.exe")
    directory.mkdir(parents=True, exist_ok=True)
    for variant in ("offline", "online"):
        target = directory / WIN.format(variant)
        folder = directory / f"unpacked-{variant}"
        require(
            not target.exists() and not folder.exists(),
            f"Use a fresh output directory: {directory}",
        )
    for variant in ("offline", "online"):
        run(
            "pwsh",
            "-NoProfile",
            "-File",
            "scripts/build-desktop.ps1",
            "-Release",
            "-SkipEngineBuild",
            "-Bundle",
            *(["-Online"] if variant == "online" else []),
        )
        path = directory / WIN.format(variant)
        shutil.copyfile(ROOT / "target/desktop/release/bundle/nsis" / path.name, path)
        folder = directory / f"unpacked-{variant}"
        run(seven, "x", path, "-bso0", f"-o{folder}")
        verify_bundle(folder, variant)
        submit(path, digest(path))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--windows",
        type=Path,
        help="preflight, build offline first, extract and verify both installers",
    )
    modes.add_argument(
        "--check", type=Path, help="verify the complete signed release folder"
    )
    modes.add_argument(
        "--linux",
        type=Path,
        help="stage an accepted Linux bundle from this release folder",
    )
    parser.add_argument("--arch", choices=("x86_64", "aarch64"), default="x86_64",
                        help="architecture of the verified --linux bundle")
    parser.add_argument("--seven-zip", default="7z")
    parser.add_argument(
        "--draft",
        type=int,
        help="also upload to this existing GitHub draft, never publish",
    )
    args = parser.parse_args()
    if not __debug__ or os.getenv("PYTHONOPTIMIZE"):
        parser.error("Enable Python assertions")
    if args.linux and not args.draft:
        parser.error("--linux requires --draft")
    if args.draft is not None and (
        args.draft <= 0 or not (args.windows or args.linux or args.check)
    ):
        parser.error("--draft needs a positive ID and an asset source")
    versions()
    draft = Draft(args.draft) if args.draft else None
    if not (args.check or args.linux):
        preflight()
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = []

        def submit(path, sha):
            if draft:
                jobs.append(pool.submit(draft.upload, path, sha))

        if args.windows:
            windows(args.windows.resolve(), args.seven_zip, submit)
        elif args.linux:
            kind = "linux-aarch64" if args.arch == "aarch64" else "linux"
            path = args.linux / updates.FILES[kind].format(VERSION)
            verify_linux_arch(path, kind)
            submit(path, digest(path))
        elif args.check:
            files = check_assets(args.check)
            if draft:
                pending = draft.pending(args.check, files)
                for name in sorted(
                    pending, key=lambda n: -(args.check / n).stat().st_size
                ):
                    submit(args.check / name, files[name])
        for job in jobs:
            job.result()
    if args.check and draft:
        require(not draft.pending(args.check, files), "Missing draft files")
    print("PASS. No public release or update channel was changed.")
    if args.check and draft:
        print(f"To publish GitHub Latest and sas207: python -B scripts/publish-updates.py "
              f'"{args.check}" --release {args.draft}')


if __name__ == "__main__":
    main()
