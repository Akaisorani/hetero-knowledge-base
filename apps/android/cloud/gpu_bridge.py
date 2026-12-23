"""Run as the service account over SSH. One private, ordered stream per GPU.

Close the entire stream after a timeout. Never let a late response become the
answer to the next caller. The socket is outside the CPU worker's runtime dir.
"""

import fcntl
import os
from pathlib import Path
import select
import socket
import sys


def serve(folder):
    os.umask(0o077)
    address = folder / "gpu.sock"
    with (folder / "lock").open("a") as lock, socket.socket(socket.AF_UNIX) as server:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        address.unlink(missing_ok=True)
        server.bind(str(address))
        try:
            server.listen(1)
            print("ready", flush=True)
            while True:
                ready = select.select([sys.stdin, server], [], [])[0]
                if sys.stdin in ready:
                    return
                client, _ = server.accept()
                with client:
                    client.settimeout(5)
                    with client.makefile("rb") as source:
                        request = source.readline(1048576)
                    if not request.endswith(b"\n"):
                        continue
                    sys.stdout.buffer.write(request)
                    sys.stdout.buffer.flush()
                    if not select.select([sys.stdin], [], [], 18)[0]:
                        return
                    response = sys.stdin.buffer.readline(32768)
                    if not response.endswith(b"\n"):
                        return
                    try:
                        client.sendall(response)
                    except OSError:
                        pass
        finally:
            address.unlink(missing_ok=True)


if __name__ == "__main__":
    serve(Path("/run/hkb-gpu"))
