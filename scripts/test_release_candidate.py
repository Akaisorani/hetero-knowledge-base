"""Offline regression cases for draft staging. No live credentials or HTTP."""

from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

candidate = runpy.run_path(str(Path(__file__).with_name("release-candidate.py")))
Draft = candidate["Draft"]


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
