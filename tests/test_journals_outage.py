import tempfile
import unittest
from argparse import Namespace
from unittest.mock import patch

from minsundhed import cli
from minsundhed.diff import compute_diff, keep_history, rekey_journals


def run(jid, nid, notes=("a",)):
    return {
        "journals": {jid: {"id": jid}},
        "journal_details": {jid: {"id": jid, "sygehusNavn": "S", "afdelingNavn": "A",
                                  "datoFra": "2026-12-30T21:50:00+01:00"}},
        "journal_note_texts": {f"{jid}:{nid}{h}": {"noegle": nid + h, "dato": "d", "overskrift": h}
                               for h in notes},
    }


class RekeyTest(unittest.TestCase):
    def test_new_ids_only_alert_new_notes(self):
        prev = run("j1", "n")
        rekey_journals({}, prev)
        cur = run("j2", "m", ("a", "b"))
        rekey_journals(prev, cur)
        keep_history(prev, cur)
        diff = compute_diff(prev, cur)
        self.assertNotIn("journals", {s for s, d in diff.items() if d["added"]})
        self.assertEqual(len(diff["journal_note_texts"]["added"]), 1)
        self.assertEqual(diff["journal_note_texts"]["changed"], [])

    def test_failed_detail_fetch_keeps_key(self):
        prev = run("j1", "n")
        rekey_journals({}, prev)
        cur = {"journals": {"j1": {"id": "j1"}}}
        rekey_journals(prev, cur)
        self.assertEqual(list(cur["journals"]), list(prev["journals"]))


class OutageTest(unittest.TestCase):
    def test_one_alert_and_one_recovery(self):
        with tempfile.TemporaryDirectory() as d, \
                patch.object(cli, "resolve_alert_choices", return_value=("t", None)), \
                patch.object(cli, "send_ntfy", return_value=True) as send:
            for error in ["x"] * 5 + [None, None]:
                cli.track_outage(Namespace(), d, d, error)
        self.assertEqual(send.call_count, 2)
