import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from minsundhed import alerts, api
from minsundhed.diff import drop_unresolved_journals
from minsundhed.errors import RetryNeeded
from minsundhed.state import load_state


class ResilienceTest(unittest.TestCase):
    def test_failed_send_is_kept_and_sent_once(self):
        item = {"who": "A", "slug": "a", "section": "labs", "key": "1", "label": "x"}
        with tempfile.TemporaryDirectory() as d, \
                patch.object(alerts, "resolve_alert_choices", return_value=("t", None)), \
                patch.object(alerts, "send_ntfy", side_effect=[False, True]) as send, \
                patch.object(alerts, "log"):
            alerts.queue_alerts(d, [item, dict(item, section="timeline_all")], [], Namespace())
            self.assertEqual(alerts.flush_alerts(d, Namespace()), 0)
            self.assertEqual(alerts.flush_alerts(d, Namespace()), 1)
            self.assertEqual(alerts.flush_alerts(d, Namespace()), 0)
        self.assertEqual(send.call_count, 2)

    def test_real_removal_is_accepted(self):
        c = {"full": 10, "short": 0}
        for _ in range(api.SHORT_RUNS_TO_ACCEPT):
            c = api.next_count(c, 9)
        self.assertEqual(c, {"full": 9, "short": 0})

    def test_refresh_during_fetch_discards_result(self):
        sess = {}

        def extra(*_):
            sess["_refreshed_seq"] = 1
            return {}
        with patch.object(api, "api", return_value={}), patch.object(api, "fetch_extra", extra):
            with self.assertRaises(RetryNeeded):
                api.fetch_person(sess, "u", "n", {}, 1)

    def test_corrupt_state_is_not_a_baseline(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "state").mkdir()
            (Path(d) / "state" / "a.json").write_text("{")
            with self.assertRaises(ValueError):
                load_state(d, "a")

    def test_unresolved_journal_is_held_back(self):
        cur = {"journals": {"new": {"id": "new"}}, "journal_note_texts": {"new:n": {}}}
        self.assertEqual(drop_unresolved_journals({}, cur), 1)
        self.assertEqual((cur["journals"], cur["journal_note_texts"]), ({}, {}))
