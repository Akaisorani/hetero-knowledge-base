"""Loopback-only OpenSSH integration test. Requires Paramiko and a staged CPU runtime."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading

import paramiko


class Worker(paramiko.ServerInterface):
    def __init__(self, key):
        self.key = key
        self.ready = threading.Event()

    def check_auth_publickey(self, username, key):
        if username == "test" and key == self.key:
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def get_allowed_auths(self, username):
        return "publickey"

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_exec_request(self, channel, command):
        if command != b"kb e5-worker":
            return False
        self.ready.set()
        return True


def exchange(listener, host, key, exe, env, mode):
    conn, _ = listener.accept()
    with conn, paramiko.Transport(conn) as ssh:
        ssh.add_server_key(host)
        server = Worker(key)
        ssh.start_server(server=server)
        ch = ssh.accept(20)
        assert ch and server.ready.wait(20)
        ch.settimeout(90)
        if mode == "bad-profile":
            ch.sendall(b"wrong-profile\n")
            assert ch.recv(4096) == b""
            return []
        with subprocess.Popen([exe, "e5-worker"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              env=env) as proc:
            try:
                profile = proc.stdout.readline()
                assert profile.startswith(b"hkb-e5-stdio-v1 ")
                ch.sendall(profile)
                request = ch.makefile("rb").readline()
                assert request
                texts = json.loads(request)
                if mode == "disconnect":
                    return texts
                proc.stdin.write(request)
                proc.stdin.flush()
                response = proc.stdout.readline()
                assert response
                ch.sendall(response)
                return texts
            finally:
                proc.stdin.close()
                proc.wait(timeout=30)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("exe", type=Path)
    parser.add_argument("model", type=Path)
    args = parser.parse_args()
    exe, model = args.exe.resolve(), args.model.resolve()
    env = dict(os.environ, KB_ONNX_DEVICE="cpu", KB_E5_WORKER_MODEL=str(model))
    with tempfile.TemporaryDirectory(prefix="hkb-ssh-") as tmp, ThreadPoolExecutor(1) as executor:
        root = Path(tmp)
        host = paramiko.RSAKey.generate(2048)
        key = paramiko.RSAKey.generate(2048)
        key.write_private_key_file(str(root / "identity"))
        if os.name == "nt":
            user = subprocess.check_output(["whoami"], text=True).strip()
            subprocess.run(["icacls", root / "identity", "/inheritance:r", "/grant:r", user + ":F"],
                           check=True, stdout=subprocess.DEVNULL)
        else:
            os.chmod(root / "identity", 0o600)
        config, known = root / "config", root / "known_hosts"
        source = root / "inputs"
        source.mkdir()
        workspace = root / "db"
        item = source / "a-private-name.md"
        item.write_text("Approved synthetic record for the Atlas team.", encoding="utf8")
        (source / "skip.txt").write_text("EXCLUDED-CANARY", encoding="utf8")

        def run(*args, ok=True):
            p = subprocess.run([exe, *args, "--data-dir", workspace], capture_output=True,
                               timeout=120, env=env)
            assert (p.returncode == 0) == ok, (p.returncode, p.stderr[-800:])
            return json.loads(p.stdout) if ok else None

        def trial(mode):
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                listener.settimeout(20)
                listener.listen(1)
                port = listener.getsockname()[1]
                known.write_text(f"[127.0.0.1]:{port} {host.get_name()} {host.get_base64()}\n")
                config.write_text(
                    f'Host loopback\n HostName 127.0.0.1\n Port {port}\n User test\n'
                    f' IdentityFile "{(root / "identity").as_posix()}"\n IdentitiesOnly yes\n'
                    f' UserKnownHostsFile "{known.as_posix()}"\n', encoding="utf8")
                task = executor.submit(exchange, listener, host, key, exe, env, mode)
                try:
                    report = run("ingest-ssh", config, "loopback", "--root", source,
                                 "--extensions", "md", "--model-dir", model, ok=mode == "success")
                finally:
                    texts = task.result(timeout=60)
                if mode != "bad-profile":
                    assert len(texts) == 1 and item.read_text(encoding="utf8") in texts[0]
                    assert all(t not in texts[0] for t in ("EXCLUDED-CANARY", str(source), "a-private-name"))
                return report

        report = trial("success")
        generation = report["generation"]
        stats = workspace / "generations" / f"g{generation}" / "vector-build.json"
        assert json.loads(stats.read_bytes())["backend"] == "ssh-e5"
        assert run("search", "Atlas", "--retrieval-mode", "vector")["evidence"]
        item.write_text("A different synthetic record for Orion.", encoding="utf8")
        for mode in ("bad-profile", "disconnect"):
            trial(mode)
            assert run("status")["active_generation"] == generation
        trial("success")
        assert run("search", "Orion", "--retrieval-mode", "vector")["evidence"]
        # An E5 conversion would also have to embed a *different* source.
        # Refuse before connecting, including when the config points at a closed port.
        workspace = root / "mixed-db"
        other = root / "other"
        other.mkdir()
        (other / "not-shared.md").write_text("This source stays local.", encoding="utf8")
        old = run("ingest", "--root", other, "--embedding", "test")
        command = [exe, "ingest-ssh", config, "loopback", "--root", source,
                   "--extensions", "md", "--data-dir", workspace, "--model-dir", model]
        failure = subprocess.run(command, capture_output=True, timeout=90, env=env)
        assert failure.returncode and b"another source" in failure.stderr, failure.stderr[-400:]
        assert run("status")["active_generation"] == old["generation"]
        run("ingest-ssh", config, "-invalid", "--root", source, ok=False)
        print("PASS SSH profile, filtered passages, vector recall, disconnect, generation isolation, retry, scope")


if __name__ == "__main__":
    main()
