from pathlib import Path
from unittest import TestCase
import os
import tempfile
from unittest.mock import patch
import network


class ModelLocations(TestCase):
    def test_online_offline_preserved_and_explicit(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"LOCALAPPDATA": tmp}, clear=True),
        ):
            home = Path(tmp) / "com.heterokb.desktop"
            runtime = Path(tmp) / "runtime"

            def create(directory):
                directory.mkdir(parents=True)
                (directory / "tokenizer.json").touch()
                (directory / "model.onnx").touch()

            for directory in (
                home / "models/legacy-e5-614241f6",
                runtime / "model",
                home / "models/e5-614241f6",
            ):
                create(directory)
                network.configure_models(home, runtime)
                self.assertEqual(os.environ.pop("HKB_E5_MODEL"), str(directory))
            os.environ["HKB_E5_MODEL"] = "explicit"
            vision = home / "models/siglip2-ba1f3b0"
            create(vision)
            network.configure_models(home, runtime)
            self.assertEqual(os.environ["HKB_E5_MODEL"], "explicit")
            self.assertEqual(os.environ.pop("HKB_VISION_MODEL"), str(vision))
            (home / "models/vision.disabled").touch()
            network.configure_models(home, runtime)
            self.assertNotIn("HKB_VISION_MODEL", os.environ)
