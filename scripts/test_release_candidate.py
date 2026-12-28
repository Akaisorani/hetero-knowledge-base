"""Offline regression cases for draft staging. No live credentials or HTTP."""

from pathlib import Path
import runpy
import tarfile
import zipfile
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

candidate = runpy.run_path(str(Path(__file__).with_name("release-candidate.py")))
Draft = candidate["Draft"]


class Installer(unittest.TestCase):
    def test_cac_requires_both_shipped_clients(self):
        verify = candidate["verify_codeagent"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            win, linux, cac = root / "windows.zip", root / "linux.tar.gz", root / "codeagent-heterokb.zip"
            with zipfile.ZipFile(win, "w") as z:
                z.writestr("kb-link/kb-link.exe", b"win")
                z.writestr("kb-link/kb-transport.exe", b"transport")
            (root / "kb-link").write_bytes(b"linux")
            with tarfile.open(linux, "w:gz") as t:
                t.add(root / "kb-link", "kb-link")
            for stale in ("", "windows/kb-link.exe", "windows/kb-transport.exe", "linux/kb-link"):
                with zipfile.ZipFile(cac, "w") as z:
                    for name, content in (("windows/kb-link.exe", b"win"),
                                          ("windows/kb-transport.exe", b"transport"),
                                          ("linux/kb-link", b"linux")):
                        z.writestr(name, b"other" if name == stale else content)
                if stale:
                    with self.assertRaisesRegex(ValueError, "CAC client differs"):
                        verify(cac, win, linux)
                else:
                    verify(cac, win, linux)

    def test_wrong_linux_cpu_is_rejected_before_upload(self):
        verify = candidate["verify_linux_arch"]
        with tempfile.TemporaryDirectory() as tmp:
            cli = Path(tmp) / "kb"
            package = Path(tmp) / "linux.tar.gz"
            for kind, machine, other in (("linux", 62, "linux-aarch64"), ("linux-aarch64", 183, "linux")):
                cli.write_bytes(b"\x7fELF\x02\x01" + bytes(12) + machine.to_bytes(2, "little"))
                with tarfile.open(package, "w:gz") as tar:
                    tar.add(cli, "bin/kb")
                verify(package, kind)
                with self.assertRaisesRegex(ValueError, "Wrong Linux architecture"):
                    verify(package, other)

    def test_portable_plugins_include_the_same_client_and_install_asset(self):
        verify = candidate["verify_agent_packages"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent, dsh = root / "agent.zip", root / "dsh.tgz"
            client = root / "kb-link.exe"
            plugin = root / "dsh-heterokb.tgz"
            transport = root / "kb-transport.exe"
            transport.write_bytes(b"transport")
            client.write_bytes(b"client")
            plugin.write_bytes(b"plugin")
            with zipfile.ZipFile(agent, "w") as z:
                for file in (client, transport, plugin):
                    z.write(file, "kb-link/" + file.name)
            for contents in (b"client", b"stale!"):
                client.write_bytes(contents)
                with tarfile.open(dsh, "w:gz") as t:
                    for file in (client, transport, plugin):
                        t.add(file, "package/link/" + file.name)
                if contents == b"client":
                    verify(agent, dsh)
                else:
                    with self.assertRaisesRegex(ValueError, "differs"):
                        verify(agent, dsh)

    def test_both_variants_require_full_federation_and_no_second_engine(self):
        verify = candidate["verify_federation_runtime"]
        with tempfile.TemporaryDirectory() as tmp:
            packages = Path(tmp)
            verify(packages)
            for name in ("lance", "botocore", "pyarrow", "aiortc", "av"):
                (packages / name).mkdir()
                with self.assertRaisesRegex(ValueError, name):
                    verify(packages)
                (packages / name).rmdir()


class Staging(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "synthetic.bin"
        self.path.write_bytes(b"sample")
        self.sha = candidate["digest"](self.path)
        self.asset = dict(
            name=self.path.name, state="uploaded", size=6, digest="sha256:" + self.sha
        )
        self.release = dict(draft=True, tag_name="v" + candidate["VERSION"], assets=[])
        self.http = Mock(headers={})
        self.http.get.return_value = Mock(status_code=200, json=lambda: self.release)
        self.http.post.return_value = Mock(status_code=201, json=lambda: self.asset)
        self.enterContext(patch("requests.Session", return_value=self.http))
        self.enterContext(patch.dict("os.environ", GH_TOKEN="synthetic"))

    def test_public_or_wrong_tag(self):
        for fields in ({"draft": False}, {"draft": True, "tag_name": "v0.0.0"}):
            self.release.update(fields)
            with self.assertRaises(ValueError):
                Draft(17)
        self.http.post.assert_not_called()

    def test_resume_and_conflict(self):
        draft = Draft(17)
        draft.upload(self.path, self.sha)
        self.release["assets"] = [self.asset]
        draft.upload(self.path, self.sha)
        for field in ({"size": 1}, {"digest": "sha256:bad"}, {"state": "starter"}):
            self.release["assets"] = [self.asset | field]
            with self.assertRaises(ValueError):
                draft.upload(self.path, self.sha)
        self.http.post.assert_called_once()
        self.http.delete.assert_not_called()
        self.http.patch.assert_not_called()

    def test_batch_rejects_unexpected_or_stale_assets_before_upload(self):
        draft = Draft(17)
        files = {self.path.name: self.sha, "next": "0" * 64}
        self.release["assets"] = [self.asset]
        self.assertEqual(draft.pending(self.path.parent, files), {"next"})
        for field in ({"name": "extra"}, {"digest": "sha256:stale"}):
            self.release["assets"] = [self.asset | field]
            with self.assertRaises(ValueError):
                draft.pending(self.path.parent, files)
        self.http.post.assert_not_called()

    def test_acknowledgement_lost(self):
        def disconnect(*args, **kwargs):
            self.release["assets"] = [self.asset]
            raise requests.Timeout()

        self.http.post.side_effect = disconnect
        Draft(17).upload(self.path, self.sha)
        self.http.post.assert_called_once()

    def test_timeout_without_confirmation(self):
        self.http.post.side_effect = requests.Timeout()
        with self.assertRaises(requests.Timeout):
            Draft(17).upload(self.path, self.sha)
        self.http.post.assert_called_once()

    def test_refuse_incomplete_or_unexpected_checksums(self):
        sums = self.path.parent / "SHA256SUMS.txt"
        for entries in ([], ["../other"], ["updates.json"] * 2):
            sums.write_text(
                "".join(f"{self.sha}  {name}\n" for name in entries), encoding="utf8"
            )
            with self.assertRaises(ValueError):
                candidate["check_assets"](sums.parent)


if __name__ == "__main__":
    unittest.main()
