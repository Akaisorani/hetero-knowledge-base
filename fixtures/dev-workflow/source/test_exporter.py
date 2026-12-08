import unittest

from exporter import resume_action, retry_allowed


class ExporterTest(unittest.TestCase):
    def test_retry_budget(self):
        self.assertTrue(retry_allowed("queued", 2))
        self.assertFalse(retry_allowed("queued", 3))
        self.assertFalse(retry_allowed("accepted", 0))

    def test_resume_after_accept(self):
        self.assertEqual(resume_action("accepted", "rcpt-example"), "reconcile")


if __name__ == "__main__":
    unittest.main()
