"""Packaged WebView test with isolated local credentials and a disposable bucket."""

import logging
import os
from pathlib import Path
import subprocess
import botocore.session
from moto.server import ThreadedMotoServer

logging.getLogger("werkzeug").setLevel(logging.ERROR)
server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
server.start()
try:
    url = "http://127.0.0.1:" + str(server.get_host_and_port()[1])
    client = botocore.session.get_session().create_client(
        "s3",
        endpoint_url=url,
        region_name="us-east-1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )
    client.create_bucket(Bucket="desktop-test")
    exe = Path(
        os.environ.get("KB_DESKTOP_EXE", "target/desktop/release/kb-desktop.exe")
    ).resolve(strict=True)
    subprocess.run(
        ["node", "apps/desktop/tests/first-library.cjs", "--storage-only"],
        env=dict(os.environ, KB_TEST_MOTO=url, KB_DESKTOP_EXE=str(exe)),
        check=True,
        timeout=240,
    )
finally:
    server.stop()
