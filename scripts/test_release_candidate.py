"""Offline regression cases for draft staging and stable releases."""

from pathlib import Path
import runpy
import tarfile
import zipfile
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

candidate = runpy.run_path(str(Path(__file__).with_name("release-candidate.py")))
publisher = runpy.run_path(str(Path(__file__).with_name("publish-updates.py")))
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


class Publication(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        (self.path / "updates.json").write_bytes(b"signed")
        self.files = {"updates.json": candidate["digest"](self.path / "updates.json")}
        self.tag = "v" + candidate["VERSION"]
        self.release = dict(id=17, tag_name=self.tag, draft=True, prerelease=False, assets=[
            dict(name="updates.json", size=6, state="uploaded", digest="sha256:" + self.files["updates.json"])
        ])
        self.old = dict(id=16, tag_name="v1.0.0")
        self.http = Mock()
        self.http.patch.return_value.status_code = 200
        self.enterContext(patch("subprocess.check_output", return_value="head\n"))

    def promote(self, latest, after=None):
        replies = [{"object": {"type": "commit", "sha": "head"}}, self.release, latest, after]
        self.http.get.side_effect = [Mock(status_code=200, json=Mock(return_value=r)) for r in replies]
        publisher["promote"](candidate, self.http, 17, self.path, self.files)

    def test_missing_manifest_or_newer_latest_blocks_publication(self):
        with self.assertRaises(ValueError):
            self.promote(dict(id=18, tag_name="v99.0.0"))
        self.release["assets"].clear()
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            self.promote(self.old)
        self.http.patch.assert_not_called()

    def test_make_latest_requires_confirmation_and_is_resumable(self):
        with self.assertRaisesRegex(ValueError, "GitHub Latest"):
            self.promote(self.old, self.old)
        self.assertEqual(self.http.patch.call_args.kwargs["json"], {"draft": False, "make_latest": "true"})
        self.release["draft"] = False
        self.promote(self.release)
        self.http.patch.assert_called_once()

    def test_retry_with_sas207_already_live_still_checks_both_sources(self):
        publish = publisher["publish"]
        promote = Mock()
        transfer = Mock()
        with patch.dict(publish.__globals__, remote=Mock(return_value=b"signed")), \
                patch.object(publisher["updates"], "transfer", transfer), patch("subprocess.run") as run:
            for source in ("sas207", "github"):
                transfer.reset_mock()
                transfer.side_effect = lambda name: b"old" if name == source else b"signed"
                with self.assertRaisesRegex(ValueError, source):
                    publish(self.path, b"signed", {}, promote)
            self.assertEqual(promote.call_count, 2)
            self.assertEqual([c.args[0] for c in transfer.call_args_list], ["sas207", "github"])
            run.assert_not_called()

    def test_failed_github_publish_leaves_sas207_manifest_untouched(self):
        publish = publisher["publish"]
        promote = Mock(side_effect=ValueError("Incomplete"))
        with patch.dict(publish.__globals__, remote=Mock(return_value=b"")), patch("subprocess.run") as run:
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                publish(self.path, b"signed", {}, promote)
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0][0], "scp")


if __name__ == "__main__":
    unittest.main()
