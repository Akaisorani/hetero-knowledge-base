"""Packaged WebView test with isolated local credentials and a disposable bucket."""

import hashlib
import logging
import sys
from types import SimpleNamespace
import os
from pathlib import Path
import subprocess
import botocore.session
from moto.server import ThreadedMotoServer

source = Path(__file__).resolve().parents[1] / "integrations"
sys.path[:0] = [str(source / "s3"), str(source / "link")]
import native  # noqa: E402
from native_objects import Client, ClientError  # noqa: E402


def immutable(runtime, url, reference):
    native.configure(runtime)
    bucket = "desktop-test"
    cfg = SimpleNamespace(
        bucket=bucket,
        endpoint=url,
        oss_region=None,
        s3_region="us-east-1",
        oss_internal=False,
    )
    creds = dict(aws_access_key_id="desktop-test-id", aws_secret_access_key="test")
    objects = Client(cfg, creds)
    prefix = "测试/blocks/"
    for data in (b"one", b"two"):
        digest = hashlib.sha256(data).hexdigest()
        key = prefix + digest
        dest = dict(Bucket=bucket, Key=key)
        objects.put_object(**dest, Body=data, Metadata={"sha256": digest})
        assert reference.get_object(**dest)["Body"].read() == data
        assert objects.head_object(**dest)["Metadata"]["sha256"] == digest
        assert objects.get_object(**dest)["Body"].read() == data
        try:
            objects.put_object(**dest, Body=data, Metadata={"sha256": digest})
        except ClientError as error:
            assert error.response["ResponseMetadata"]["HTTPStatusCode"] == 412
        else:
            raise AssertionError("overwrote an immutable object")
    first = objects.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=1)
    assert first["IsTruncated"] and first["Contents"] == [{"Size": 3}]
    last = objects.list_objects_v2(
        Bucket=bucket,
        Prefix=prefix,
        MaxKeys=1,
        ContinuationToken=first["NextContinuationToken"],
    )
    assert not last["IsTruncated"] and last["Contents"] == [{"Size": 3}]
    reference.put_object(**dest, Body=b"bad")
    try:
        objects.get_object(**dest)
    except native.Rejected:
        pass
    else:
        raise AssertionError("accepted a corrupt block")
    native.storage.close()
    print(
        "PASS Rust S3 conditional create, Unicode paths, pagination and digest rejection",
        flush=True,
    )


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
    immutable(exe.parent / "runtime", url, client)
    subprocess.run(
        ["node", "apps/desktop/tests/first-library.cjs", "--storage-only"],
        env=dict(os.environ, KB_TEST_MOTO=url, KB_DESKTOP_EXE=str(exe)),
        check=True,
        timeout=240,
    )
finally:
    server.stop()
