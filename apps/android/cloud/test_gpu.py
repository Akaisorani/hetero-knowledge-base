import unittest
import base64
from gpu_worker import Engine


class Pcm(unittest.TestCase):
    def test_silence_never_invokes_model(self):
        worker = Engine.__new__(Engine)
        p = dict(pcm=base64.b64encode(bytes(32000)), terms=[], english=False, far=False)
        self.assertEqual(worker.decode(p), "")
        for bad in [
            dict(terms=["<target>"]),
            dict(pcm="a"),
            dict(pcm=base64.b64encode(bytes(32001))),
        ]:
            with self.assertRaises(ValueError):
                worker.decode(p | bad)
