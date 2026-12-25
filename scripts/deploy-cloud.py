"""Bootstrap or update a dedicated Ubuntu host over an authenticated SSH alias."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import tomllib

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "integrations" / name) for name in ("link", "s3")]
from hub import fetch, save  # noqa: E402
from network import DEFAULT, endpoint_id, shutdown  # noqa: E402


def engine_files(runtime):
    """Only take native Linux files from the verified unpacked distribution."""
    directory = runtime / "bin"
    names = {"kb", "kb-center", "kb-transport", "libpdfium.so", "libonnxruntime.so",
             "libonnxruntime_providers_shared.so"}
    graph = list(directory.glob("liblbug.so*"))
    if len(graph) != 1 or not re.fullmatch(r"liblbug\.so(?:\.[0-9]+)*", graph[0].name):
        raise ValueError("expected a single Linux Ladybug library")
    names.add(graph[0].name)
    manifest = {}
    for line in (runtime / "SHA256SUMS").read_text(encoding="utf8").splitlines():
        sha, name = line.split(maxsplit=1)
        manifest[name.removeprefix("./")] = sha
    files = []
    checks = []
    for name in sorted(names):
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"invalid Linux runtime file {name}")
        with path.open("rb") as file:
            header = file.read(20)
            if header[:6] != b"\x7fELF\x02\x01" or header[18:20] != b"\x3e\x00":
                raise ValueError(f"expected Linux x86-64 ELF file {name}")
            file.seek(0)
            sha = hashlib.file_digest(file, "sha256").hexdigest()
        if manifest.get("bin/" + name) != sha:
            raise ValueError(f"invalid Linux runtime digest {name}")
        files.append(path)
        checks.append(f"{sha}  {name}")
    return files, ("\n".join(checks) + "\n").encode("ascii")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host", help="root SSH alias (known host key)")
    p.add_argument("--runtime", type=Path, help="Verified extracted Linux x86-64 bundle")
    p.add_argument("--bucket", required=True)
    p.add_argument("--region", default="cn-beijing")
    p.add_argument("--gateway", default=DEFAULT)
    p.add_argument(
        "--model", type=Path, default=ROOT / ".local/models/multilingual-e5-small"
    )
    p.add_argument("--oss-windows-credential", action="store_true")
    p.add_argument("--deepseek-key", type=Path)
    p.add_argument(
        "--kb", type=Path, help="Local trusted kb binary for the Windows publish dialog"
    )
    p.add_argument("--update", action="store_true", help="preserve server credentials")
    p.add_argument(
        "--home",
        type=Path,
        default=Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".local/share")))
        / "com.heterokb.desktop",
    )
    args = p.parse_args()
    if args.kb and not args.kb.is_file():
        p.error("expected a local kb executable")
    if not re.fullmatch(r"[A-Za-z0-9][\w.-]*", args.host):
        p.error("invalid SSH host")
    if not (
        re.fullmatch("[a-z0-9-]{3,63}", args.bucket)
        and re.fullmatch("[a-z0-9-]+", args.region)
    ):
        p.error("invalid bucket or region")
    native = engine_files(args.runtime) if args.runtime else None
    if not native and not args.update:
        p.error("initial installation requires --runtime with the matching Linux bundle")
    opts = ["-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oConnectTimeout=15"]

    def ssh(command, body=None):
        return subprocess.run(
            ["ssh", *opts, args.host, command],
            input=body,
            stdout=subprocess.PIPE,
            check=True,
        ).stdout

    def copy(files, where):
        subprocess.run(["scp", *opts, *files, args.host + ":" + where], check=True)

    link = ROOT / "integrations/link"
    s3 = ROOT / "integrations/s3"
    if args.update:
        current = json.loads(
            ssh(
                """python3 -c 'import json; c=json.load(open("/etc/heterokb/cloud.json"));print(json.dumps([c["bucket"],c["region"]]))'"""
            )
        )
        if current != [args.bucket, args.region]:
            p.error("bucket or region differs from the active server")
    version = tomllib.loads((ROOT / "Cargo.toml").read_text("utf8"))["workspace"]["package"]["version"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        p.error("unexpected workspace version")
    ssh("""set -eu
test "$(uname -sm)" = "Linux x86_64"
test "$(id -u)" = 0
id heterokb >/dev/null 2>&1 || useradd --system --home /var/lib/heterokb --shell /usr/sbin/nologin heterokb
""")
    if native:
        files, checks = native
        staging = ssh("mktemp -d /opt/heterokb-bin.XXXXXXXX").decode().strip()
        if not re.fullmatch(r"/opt/heterokb-bin\.[a-zA-Z0-9]{8}", staging):
            raise ValueError("invalid staging path")
        copy(files, staging + "/")
        ssh(f"""set -eu
cd {staging}
sha256sum --quiet -c -
chmod 755 . kb kb-center kb-transport
chmod 644 *.so*
""", checks)
    else:
        staging = "/opt/heterokb-cloud/bin"
    ssh(f"""set -eu
cd {staging}
test -x kb-transport
engine() {{ runuser -u heterokb -- env LD_LIBRARY_PATH="$PWD" "$@"; }}
test "$(engine ./kb --version)" = "kb {version}"
echo '{{"op":"close_graphs"}}' | engine ./kb __replica | grep -q '"result":null'
echo '{{"op":"grant"}}' | engine ./kb-center | grep -q '"error":"rejected"'
""")
    if native:
        ssh(f"""set -eu
cd {staging}
install -d /opt/heterokb-cloud
ln -s "$PWD" "$PWD/current"
mv -Tf "$PWD/current" /opt/heterokb-cloud/bin
""")
    print("Preparing private service runtime", flush=True)
    ssh("""set -eu
if ! command -v pip3 >/dev/null; then apt-get update -q; apt-get install -y python3-pip; fi
install -d -m 700 /etc/heterokb
install -d /opt/heterokb-link /opt/heterokb-cloud /opt/heterokb-model
python3 -m venv --without-pip /opt/heterokb-cloud/venv
""")
    copy([link / "requirements.txt", link / "requirements-cloud.txt"], "/opt/heterokb-cloud/")
    ssh("python3 -m pip --python /opt/heterokb-cloud/venv install --disable-pip-version-check "
        "--no-cache-dir -q -r /opt/heterokb-cloud/requirements-cloud.txt")
    for name, sha in [
        (
            "model.onnx",
            "ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665",
        ),
        (
            "tokenizer.json",
            "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
        ),
    ]:
        check = (
            f"cd /opt/heterokb-model && echo '{sha}  {name}' | sha256sum -c --status"
        )
        if ssh(check + " && echo ok || echo missing").strip() != b"ok":
            copy([args.model / name], "/opt/heterokb-model/")
            ssh(check)
    copy([args.model / "LICENSE"], "/opt/heterokb-model/")
    copy(
        [
            link / (module + ".py")
            for module in "cloud_host cloud_store cloud_tiers native hub join gateway link network setup_link".split()
        ]
        + [
            s3 / (module + ".py")
            for module in "kb_s3 native_objects index_cache tiered shards".split()
        ],
        "/opt/heterokb-cloud/",
    )
    copy([link / "gateway.service"], "/etc/systemd/system/heterokb-gateway.service")
    copy([link / "cloud.service"], "/etc/systemd/system/heterokb-cloud.service")
    if not args.update:
        if args.oss_windows_credential:
            from kb_s3 import oss_credentials

            creds = oss_credentials()
        else:
            creds = dict(
                aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
                aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
            )
        config = dict(bucket=args.bucket, region=args.region, credentials=creds)
        if args.deepseek_key:
            key = args.deepseek_key.read_text(encoding="utf-8-sig").strip()
            if not re.fullmatch(r"sk-[\w-]+", key):
                p.error("expected a DeepSeek key file")
            config["llm"] = dict(model="deepseek-flash", api_key=key)
        ssh(
            "set -eu; umask 077; cd /etc/heterokb; cat > cloud.new; mv cloud.new cloud.json",
            json.dumps(config).encode(),
        )
    print("Starting relay and server", flush=True)
    ssh("""set -eu
test -s /etc/heterokb/cloud.json
systemctl daemon-reload
if ! cmp -s /opt/heterokb-cloud/gateway.py /opt/heterokb-link/gateway.py; then
 install -m 644 /opt/heterokb-cloud/gateway.py /opt/heterokb-link/gateway.py
 systemctl restart heterokb-gateway
fi
systemctl enable --now heterokb-gateway
systemctl enable heterokb-cloud
systemctl restart heterokb-cloud
for i in $(seq 1 30); do test ! -s /var/lib/heterokb/identity.json || exit 0; sleep 1; done
exit 1""")
    raw = ssh(
        """python3 -c 'import json; d=json.load(open("/var/lib/heterokb/identity.json"));print(json.dumps({k:d[k] for k in ("route","admin")}))'"""
    )
    profile = json.loads(raw)
    profile.update(gateway=args.gateway, bucket=args.bucket, region=args.region)
    if args.kb:
        profile["kb"] = str(args.kb.resolve())
    url = endpoint_id(profile["route"], args.gateway)
    for _ in range(12):
        try:
            info = fetch(url, "/v1/admin", profile["admin"], {"op": "list"})
            break
        except Exception:
            time.sleep(2)
    else:
        raise SystemExit(
            "Server unreachable; check systemctl status heterokb-cloud and gateway"
        )
    path = args.home / ("cloud-admin-" + info["server_id"] + ".bin")
    save(path, profile)
    print("Online. Admin profile saved locally.", path.name)


if __name__ == "__main__":
    try:
        main()
    finally:
        shutdown()
