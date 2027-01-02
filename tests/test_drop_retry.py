import unittest
from unittest.mock import patch

from minsundhed import api


def pages(*ids):
    return [{"timeline": [{"year": "2027", "items": [{"header": "h", "items": [{"id": i} for i in ids]}]}]}]


class DropRetryTest(unittest.TestCase):
    def test_retries_and_combines_until_complete(self):
        with patch.object(api, "fetch_timeline", side_effect=[pages("a"), pages("b")]) as f, \
                patch.object(api.time, "sleep"), patch.object(api, "log"):
            items = api.fetch_list(None, "LabResult", 2, "x")
        self.assertEqual((sorted(items), f.call_count), (["a", "b"], 2))

    def test_gives_up(self):
        with patch.object(api, "fetch_timeline", return_value=pages()) as f, \
                patch.object(api.time, "sleep"), patch.object(api, "log"):
            api.fetch_list(None, "LabResult", 5, "x")
        self.assertEqual(f.call_count, 1 + api.DROP_RETRIES)
