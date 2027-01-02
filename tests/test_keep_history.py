import unittest

from minsundhed.diff import compute_diff, keep_history


class KeepHistoryTest(unittest.TestCase):
    def test_partial_response_does_not_realert(self):
        full = {"labs": {"a": {}, "b": {}}}
        partial = {"labs": {"a": {}}}
        keep_history(full, partial)
        again = {"labs": {"a": {}, "b": {}}}
        keep_history(partial, again)
        self.assertNotIn("labs", compute_diff(partial, again))
