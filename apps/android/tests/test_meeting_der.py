import unittest
from meeting_der import der


class Diarization(unittest.TestCase):
    def test_overlap_and_permutation(self):
        ref = [[0, 600, "A"], [500, 1000, "B"]]
        rows = [dict(start=0, end=550, voice=3), dict(start=550, end=1000, voice=1)]
        self.assertEqual(der(ref, rows, 1000)["der"], 0.0909)
        rows[1]["voice"] = 3
        self.assertEqual(der(ref, rows, 1000)["confusion"], 0.3636)

    def test_unvoiced_and_empty(self):
        ref = [[0, 600, "A"]]
        self.assertEqual(der(ref, [], 1000)["miss"], 1)
        rows = [dict(start=0, end=900, voice=2)]
        self.assertEqual(der(ref, rows, 1000)["false_alarm"], 0.5)
