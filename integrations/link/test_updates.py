import base64
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import ssl
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import hub
import notices
import updates


class Updates(unittest.TestCase):
    def test_interactive_notice_never_waits_for_network(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)), \
                patch("notices.bundle", return_value=(Path(tmp), "linux")), \
                patch("notices._refresh_later") as schedule, patch("updates.check") as fetch:
            notices.notify(background=True)
            schedule.assert_called_once()
            fetch.assert_not_called()
            fetch.return_value = {"version":"9.0.0"}
            with patch("sys.stderr", new_callable=io.StringIO) as err:
                notices.notify()
                notices.notify(background=True)
                self.assertEqual(err.getvalue().count("9.0.0"), 2)
            fetch.assert_called_once_with("linux", "auto")
            schedule.assert_called_once()

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux process and file locking")
    def test_refresh_is_detached_and_backed_off(self):
        with tempfile.TemporaryDirectory() as tmp, patch("subprocess.Popen") as spawn:
            target = Path(tmp)/"check-linux.json"
            notices._refresh_later(target)
            notices._refresh_later(target)
            spawn.assert_called_once()
            self.assertTrue(spawn.call_args.kwargs["start_new_session"])
            self.assertEqual(spawn.call_args.args[0][-2:], ["update", "--refresh-notice"])
            os.utime(target.with_suffix(".attempt"), (1,1))
            notices._refresh_later(target)
            self.assertEqual(spawn.call_count, 2)

    def setUp(self):
        self.key = Ed25519PrivateKey.generate()
        public = self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        self.enterContext(patch.object(updates, "PUBLIC", public))
        self.enterContext(patch.dict(os.environ, {"NO_PROXY": "*"}))

    def manifest(self, version, name=None, digest="d" * 64, kind="windows"):
        item = dict(file=name or updates.FILES[kind].format(version), bytes=1, sha256=digest)
        payload = json.dumps(dict(schema=1, product="heterokb", version=version, files={kind: item})).encode()
        return json.dumps(dict(data=base64.b64encode(payload).decode(),
                               signature=base64.b64encode(self.key.sign(payload)).decode())).encode()

    def test_linux_architectures(self):
        for machine, kind, arch in (("x86_64", "linux", "x86_64"), ("aarch64", "linux-aarch64", "aarch64"),
                                    ("arm64", "linux-aarch64", "aarch64")):
            with self.subTest(machine=machine), patch("platform.machine", return_value=machine):
                self.assertEqual(updates.linux_kind(), kind)
                raw = self.manifest("9.0.0", kind=kind)
                self.assertEqual(updates.verify(raw, kind)["file"], f"heterokb-linux-{arch}-9.0.0.tar.gz")
        with patch("platform.machine", return_value="armv7l"), self.assertRaises(ValueError):
            updates.linux_kind()
        with self.assertRaises(ValueError):
            updates.verify(self.manifest("9.0.0", updates.FILES["linux"].format("9.0.0"), kind="linux-aarch64"),
                           "linux-aarch64")
        with patch.object(updates, "transfer", side_effect=[
            self.manifest("9.0.0", kind="linux"), self.manifest("9.0.0", kind="linux-aarch64")
        ]):
            self.assertEqual(updates.check("linux-aarch64", "auto")["source"], "github")

    def test_signature_version_and_platform(self):
        self.assertFalse(updates.verify(self.manifest("1.0.0"), "windows")["newer"])
        self.assertFalse(updates.verify(self.manifest(updates.VERSION), "windows")["newer"])
        self.assertGreater(updates.version("1.10.0"), updates.version("1.9.0"))
        tampered = json.loads(self.manifest("9.0.0"))
        tampered["data"] = json.loads(self.manifest("9.0.1"))["data"]
        with self.assertRaises(InvalidSignature):
            updates.verify(json.dumps(tampered), "windows")
        with self.assertRaises(ValueError):
            updates.verify(self.manifest("9.0.0", "../foo.exe"), "windows")

    def test_fallback_and_fixed_source(self):
        with patch.object(updates, "transfer", side_effect=[b"bad", self.manifest("9.0.0")]):
            self.assertEqual(updates.check("windows", "auto")["source"], "github")
        with patch.object(updates, "transfer", return_value=b"bad") as get:
            with self.assertRaises(RuntimeError):
                updates.check("windows", "sas207")
            get.assert_called_once_with("sas207")

    def test_verify_download_disposes_package_without_installing(self):
        for version, body in [(updates.VERSION, b"x"), ("9.0.0", b"x"), ("9.0.0", b"y")]:
            with self.subTest(version=version, body=body), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(updates, "bundle", return_value=(Path(tmp), "windows")), \
                    patch.object(updates, "UpdateConnection") as connection, \
                    patch.object(updates, "install_linux") as install, \
                    patch.object(updates, "log"), patch.object(updates.logging, "basicConfig"), \
                    patch.object(sys, "stdout", new_callable=io.StringIO) as stdout, \
                    patch.object(updates, "download", wraps=updates.download) as download:
                manifest, package = Mock(status=200), Mock(status=200)
                manifest.read.return_value = self.manifest(version, digest=hashlib.sha256(b"x").hexdigest())
                package.read.side_effect = [body, b""]
                connection.return_value.getresponse.side_effect = [manifest, package]
                args = ["--verify-download", "--source", "github", "--json"]
                if body == b"x":
                    updates.run(args)
                    self.assertTrue(json.loads(stdout.getvalue())["download_verified"])
                else:
                    with self.assertRaises(SystemExit):
                        updates.run(args)
                    self.assertEqual(stdout.getvalue(), "")
                install.assert_not_called()
                self.assertFalse(download.call_args.args[2].exists())

    def test_redirect_and_digest(self):
        with patch.object(updates, "UpdateConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 302
            response.getheader.return_value = "https://untrusted.example/file"
            with self.assertRaises(ValueError):
                updates.transfer("github")
            connection.assert_called_once()
            response.status = 200
            response.read.side_effect = [b"x", b""]
            item = dict(updates.verify(self.manifest("9.0.0"), "windows"), source="github")
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(RuntimeError):
                    updates.download(item, "github", Path(tmp))
                self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_proxy_selection(self):
        host = updates.HOST
        request = updates.urllib.request
        with patch.dict(os.environ, {}, clear=True), patch.object(sys, "platform", "win32"), \
                patch.object(request, "getproxies_registry", create=True) as registry, \
                patch.object(request, "proxy_bypass_registry", create=True) as bypass:
            registry.return_value = {}
            self.assertEqual(updates.proxy_for(host), ("direct", None))
            registry.return_value = {"https": "http://system:8080"}
            bypass.return_value = False
            os.environ["NO_PROXY"] = "localhost"
            self.assertEqual(updates.proxy_for(host), ("windows", "http://system:8080"))
            bypass.return_value = True
            self.assertEqual(updates.proxy_for(host), ("windows-bypass", None))
            os.environ["HTTP_PROXY"] = "fallback:8080"
            self.assertEqual(updates.proxy_for(host), ("http_proxy", "fallback:8080"))
            os.environ["https_proxy"] = "http://preferred:8000"
            self.assertEqual(updates.proxy_for(host), ("https_proxy", "http://preferred:8000"))
            os.environ["NO_PROXY"] = ".akaisora.tech:443"
            self.assertEqual(updates.proxy_for(host), ("no_proxy", None))

    def test_tunnel_failure_and_tls_timeout(self):
        for status in (407, 200):
            with self.subTest(status=status), patch.dict(os.environ, {"NO_PROXY": "", "HTTPS_PROXY": "proxy:8080"}), \
                    patch.object(socket, "create_connection") as tcp, \
                    patch.object(ssl.SSLContext, "wrap_socket", side_effect=TimeoutError) as tls, \
                    self.assertLogs(updates.log, "INFO") as logs:
                tcp.return_value.makefile.return_value = io.BytesIO(
                    f"HTTP/1.1 {status} secret\r\n\r\n".encode())
                with self.assertRaises(RuntimeError):
                    updates.check("windows", "sas207")
                self.assertEqual(tcp.call_count, 1)
                self.assertEqual(tcp.call_args.args[:2], (("proxy", 8080), updates.CONNECT_TIMEOUT))
                self.assertIn(b"CONNECT hkb.akaisora.tech:443 ", tcp.return_value.sendall.call_args.args[0])
                self.assertNotIn("secret", logs.output[0])
                if status == 407:
                    tls.assert_not_called()
                    self.assertIn("CONNECT HTTP-407", logs.output[0])
                else:
                    self.assertEqual(tls.call_args.kwargs["server_hostname"], updates.HOST)
                    self.assertIn("CONNECT-200/TLS timeout", logs.output[0])

    def test_unsupported_proxy_fails_closed(self):
        for url in ("socks5://proxy:1080", "http://user:secret@proxy:8080"):
            with patch.dict(os.environ, {"NO_PROXY": "", "HTTPS_PROXY": url}), \
                    patch.object(socket, "create_connection") as tcp, self.assertLogs(updates.log) as logs:
                with self.assertRaises(RuntimeError):
                    updates.check("windows", "auto")
                tcp.assert_not_called()
                self.assertIn("proxy-config", logs.output[0])
                self.assertNotIn("secret", str(logs.output))

    def test_pin_before_get_and_verified_github_fallback(self):
        with patch.object(updates, "UpdateConnection") as connection, \
                patch("cryptography.x509.load_der_x509_certificate") as cert, \
                self.assertLogs(updates.log) as logs:
            cert.return_value.public_key.return_value.public_bytes.return_value = b"substituted"
            conn = connection.return_value
            response = conn.getresponse.return_value
            response.status = 200
            response.read.return_value = self.manifest("9.0.0")
            self.assertEqual(updates.check("windows", "auto")["source"], "github")
            self.assertIn("SPKI", logs.output[0])
            conn.request.assert_called_once()
            self.assertEqual(conn.request.call_args.kwargs["headers"]["Host"], "github.com")
            context = connection.call_args.kwargs["context"]
            self.assertTrue(context.check_hostname)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)

    def test_redirect_reselects_proxy_and_download_timeout(self):
        proxy = "http://proxy:8080"
        with patch.dict(os.environ, {"HTTPS_PROXY": proxy, "NO_PROXY": "github.com"}), \
                patch.object(updates, "UpdateConnection") as connection:
            conn = connection.return_value
            redirect, response = Mock(status=302), Mock(status=200)
            conn.getresponse.side_effect = [redirect, response]
            redirect.getheader.return_value = "https://release-assets.githubusercontent.com/file?secret"
            response.read.side_effect = [b"x", b""]
            item = dict(updates.verify(self.manifest("9.0.0"), "windows"), source="github")
            with tempfile.TemporaryDirectory() as tmp, self.assertLogs(updates.log, "DEBUG") as logs:
                with self.assertRaises(RuntimeError):
                    updates.download(item, "github", Path(tmp))
                self.assertEqual(list(Path(tmp).iterdir()), [])
                self.assertNotIn("secret", str(logs.output))
                self.assertIn("SHA256", logs.output[-1])
            self.assertEqual(connection.call_args_list[0].args, ("github.com",))
            self.assertEqual(connection.call_args.args, ("proxy", 8080))
            self.assertEqual(conn.set_tunnel.call_args.args, ("release-assets.githubusercontent.com", 443))
            conn.sock.settimeout.assert_called_with(updates.DOWNLOAD_TIMEOUT)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux directory exchange")
    def test_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            root.mkdir()
            (root / "kb-link").write_bytes(b"old")
            path = root.parent / "release.tgz"
            for bad in (True, False):
                with tarfile.open(path, "w:gz") as archive:
                    for name in ("kb-link", "../outside" if bad else "dsh-heterokb.tgz"):
                        file = tarfile.TarInfo(name)
                        data = b"#!/bin/sh\nexit 0\n"
                        file.mode, file.size = 0o755, len(data)
                        archive.addfile(file, io.BytesIO(data))
                if bad:
                    with self.assertRaises(ValueError):
                        updates.install_linux(root, path, "client")
                    self.assertFalse((root.parent / "outside").exists())
            extra = root / "personal.txt"
            extra.touch()
            with self.assertRaises(ValueError):
                updates.install_linux(root, path, "client")
            extra.unlink()
            backup = updates.install_linux(root, path, "client")
            self.assertEqual((backup / "kb-link").read_bytes(), b"old")
            self.assertTrue((root / "dsh-heterokb.tgz").is_file())


class Versions(unittest.TestCase):
    def test_independent_protocol(self):
        self.assertEqual(hub.compatibility(dict(app_version="1.0.0", api_version=1))["state"], "compatible")
        self.assertEqual(hub.compatibility(dict(api_version=2))["state"], "incompatible")
        self.assertEqual(hub.compatibility({})["state"], "legacy")
        self.assertEqual(hub.compatibility(dict(api_version=True))["state"], "unknown")

    def test_consolidate_by_host(self):
        hosts = {k: dict(host_id="aa", url=url) for k, url in zip("abcd", ["A", "A", "B", "C"])}
        with patch.object(hub, "fetch", side_effect=lambda url, *_: {
            "A": dict(host_id="aa", api_version=2, app_version="2.0.0"),
            "B": dict(host_id="bb")}[url]) as get:
            states = hub.peer_versions(hosts)
            self.assertEqual(get.call_count, 3)
            self.assertEqual(states["a"], states["b"])
            self.assertEqual(states["a"]["state"], "incompatible")
            self.assertEqual(states["c"]["state"], "identity")
            self.assertEqual(states["d"]["state"], "unreachable")
