import unittest

from meeting_score import normalize, score


class ScoreTest(unittest.TestCase):
    def test_empty_and_repeated(self):
        clips = [dict(start=0, end=2000, text="Plan plan now")]
        missing = score(clips, [])
        self.assertEqual(missing["edits"], 3)
        self.assertEqual(missing["wer"], 1)
        row = dict(start=0, end=1250, text="plan NOW")
        self.assertEqual(score(clips, [row])["edits"], 1)

    def test_midpoint_and_term_boundaries(self):
        clips = [
            dict(start=0, end=1000, text="we're on CPU", terms=["CPU"]),
            dict(start=1000, end=2000, text="prefix", terms=["prefix"]),
        ]
        rows = [
            dict(start=0, end=500, text="we are on C P U"),
            dict(start=900, end=1100, text="prefixes"),
        ]
        self.assertEqual(score(clips, rows)["terms_found"], 1)
        self.assertEqual(score(clips, rows)["edits"], 1)
        self.assertEqual(normalize("Latency, UM, 10."), "latency 10")

    def test_turns_missing_audio_and_identity(self):
        clips = [
            dict(
                start=0,
                end=4000,
                turns=[
                    [0, 1000, "A"],
                    [1000, 2000, "A"],
                    [2000, 3000, "B"],
                    [3000, 4000, "A"],
                ],
            )
        ]
        rows = [dict(start=0, end=2050, voice=7), dict(start=2050, end=3000, voice=3)]
        result = score(clips, rows)
        self.assertEqual(result["changes_detected"], 1)
        self.assertEqual(result["changes"], 2)
        self.assertEqual(result["unassigned"], 1)
        self.assertEqual(result["same_speaker_retained"], 1)
        self.assertIsNone(result["wer"])

    def test_overlap(self):
        with self.assertRaises(ValueError):
            score([dict(start=0, end=500), dict(start=400, end=1000)], [])


if __name__ == "__main__":
    unittest.main()
