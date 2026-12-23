import unittest
import numpy as np
from acoustics import dereverb


class Room(unittest.TestCase):
    def test_silence_and_echo(self):
        rng = np.random.default_rng(42)
        dry = np.zeros(64000, dtype=np.float32)
        np.testing.assert_equal(dereverb(dry), dry)
        for t in range(0, 59000, 4096):
            dry[t : t + 1024] = rng.normal(0, 0.12, 1024)
        wet = dry + 0.55 * np.roll(dry, 1024) + 0.30 * np.roll(dry, 1536)
        y = dereverb(wet)
        self.assertEqual(y.shape, wet.shape)
        self.assertTrue(np.all(np.isfinite(y)))
        self.assertLess(np.mean((y - dry) ** 2), 0.60 * np.mean((wet - dry) ** 2))
