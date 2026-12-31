"""Stdlib unit tests: python3 -m unittest discover -s tests -v"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from minsundhed.alerts import resolve_alert_choices
from minsundhed.autreg import _match_score, extract_caregivers
from minsundhed.diff import compute_diff, deep_diff, entity_label, render_diff
from minsundhed.people import resolve_people, slugify
from minsundhed.state import load_state, save_state, write_text_atomic


class TestSlugify(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(slugify("Ane Kirstine Pedersen"), "ane-kirstine-pedersen")

    def test_unicode(self):
        self.assertEqual(slugify("Noah Awesome Böhme Rasmussen"), "noah-awesome-bohme-rasmussen")
        self.assertEqual(slugify("Ægir Åse Øst"), "aegir-aase-oest")
        self.assertEqual(slugify("Straße Łódź Þór"), "strasse-lodz-thor")
        self.assertEqual(slugify("  Søren  Müller--Jensen 98 "), "soeren-muller-jensen-98")

    def test_empty(self):
        self.assertEqual(slugify(""), "person")
        self.assertEqual(slugify(None), "person")
        self.assertEqual(slugify("!!!"), "person")


class TestResolvePeople(unittest.TestCase):
    PEOPLE = {"id1": "Alice Smith", "id2": "Bob Jones"}

    def test_all_ordered_logged_in_first(self):
        r = resolve_people("all", self.PEOPLE, {"id": "id2", "name": "Bob Jones"})
        self.assertEqual([x[0] for x in r], ["id2", "id1"])

    def test_first_name_and_slug(self):
        r = resolve_people("alice", self.PEOPLE, None)
        self.assertEqual(r, [("id1", "Alice Smith")])
        r = resolve_people("bob-jones", self.PEOPLE, None)
        self.assertEqual(r, [("id2", "Bob Jones")])

    def test_unknown(self):
        with self.assertRaises(SystemExit):
            resolve_people("nobody", self.PEOPLE, None)


class TestDiff(unittest.TestCase):
    def test_added_removed_changed(self):
        spec = [("a", "A")]
        prev = {"a": {"1": {"v": 1}, "2": {"v": 2}}}
        cur = {"a": {"2": {"v": 3}, "3": {"v": 4}}}
        d = compute_diff(prev, cur, spec)
        self.assertEqual(d["a"]["added"], ["3"])
        self.assertEqual(d["a"]["removed"], ["1"])
        self.assertEqual(d["a"]["changed"], ["2"])
        lines, n = render_diff("X", "now", "then", d, sections_spec=spec)
        self.assertEqual(n, 3)
        self.assertTrue(any("NEW" in l for l in lines))
        self.assertTrue(any("REMOVED" in l for l in lines))
        self.assertTrue(any("CHANGED" in l for l in lines))

    def test_no_changes(self):
        d = compute_diff({"a": {"1": {"v": 1}}}, {"a": {"1": {"v": 1}}}, [("a", "A")])
        self.assertEqual(d, {})
        lines, n = render_diff("X", "now", "then", d, sections_spec=[("a", "A")])
        self.assertEqual(n, 0)
        self.assertIn("no changes", lines[0])

    def test_deep_diff(self):
        out = deep_diff({"a": 1, "b": [1, 2]}, {"a": 2, "b": [1, 3]})
        self.assertTrue(any("a" in l and "1 -> 2" in l for l in out))
        self.assertTrue(any("b[1]" in l for l in out))

    def test_entity_label(self):
        self.assertIn("Title", entity_label("x", "k", {"title": "Title", "subtitle": "Sub"}))
        self.assertIn("note(s)", entity_label("journal_notes", "k", {"notaterEpikriserList": [1, 2]}))
        self.assertEqual(entity_label("x", "rawkey", {}), "rawkey")


class TestAlertsConfig(unittest.TestCase):
    def test_precedence(self):
        with tempfile.TemporaryDirectory() as d:
            mon = Path(d) / "monitor"
            mon.mkdir()
            (mon / "alert_config.json").write_text(json.dumps({"ntfy_topic": "file-topic", "webhook": "file-hook"}))

            class A:
                ntfy = None
                webhook = None

            old = os.environ.pop("SUNDHED_NTFY_TOPIC", None)
            oldw = os.environ.pop("SUNDHED_ALERT_WEBHOOK", None)
            try:
                self.assertEqual(resolve_alert_choices(A(), base=d), ("file-topic", "file-hook"))
                A.ntfy = "flag-topic"
                self.assertEqual(resolve_alert_choices(A(), base=d)[0], "flag-topic")
                os.environ["SUNDHED_NTFY_TOPIC"] = "env-topic"
                self.assertEqual(resolve_alert_choices(A(), base=d)[0], "flag-topic")
                A.ntfy = None
                self.assertEqual(resolve_alert_choices(A(), base=d)[0], "env-topic")
            finally:
                if old is None:
                    os.environ.pop("SUNDHED_NTFY_TOPIC", None)
                else:
                    os.environ["SUNDHED_NTFY_TOPIC"] = old
                if oldw is None:
                    os.environ.pop("SUNDHED_ALERT_WEBHOOK", None)
                else:
                    os.environ["SUNDHED_ALERT_WEBHOOK"] = oldw


class TestState(unittest.TestCase):
    def test_atomic_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.json"
            write_text_atomic(p, json.dumps({"a": 1}))
            self.assertEqual(json.loads(p.read_text()), {"a": 1})
            self.assertEqual(oct(p.stat().st_mode & 0o777), "0o600")
            self.assertEqual(load_state(Path(d), "missing"), None)
            save_state(Path(d), "p", {"k": [1, 2]})
            self.assertEqual(load_state(Path(d), "p"), {"k": [1, 2]})


class TestAutregMatch(unittest.TestCase):
    def test_match(self):
        it = {"column1": "Mats Jacob Hermansson", "column2": "Lindberg"}
        self.assertEqual(_match_score("Mats Lindberg", it), 1)
        it2 = {"column1": "Dorthe", "column2": "Lorenzen"}
        self.assertEqual(_match_score("Dorthe Lorenzen", it2), 2)
        it3 = {"column1": "Agata", "column2": "Zaluska-Jablonska"}
        self.assertEqual(_match_score("Jablonska Agata", it3), 1)
        self.assertEqual(_match_score("Nobody Here", it2), 0)

    def test_extract_caregivers(self):
        secs = {
            "journal_note_texts": {
                "a": {"behandlerNavn": "Mats Lindberg", "behandlerTitel": "Overlæge", "registreretAf": "Mats Lindberg"},
                "b": {"behandlerNavn": "System", "behandlerTitel": None, "registreretAf": "*KM*"},
                "c": {"behandlerNavn": "Dorthe Lorenzen", "behandlerTitel": "Sygeplejerske", "registreretAf": "Susanne Keller Hansen"},
            },
            "radiology_details": {"r": {"undersoegelse": {"svarLaege": "Jablonska Agata"}}},
        }
        cg = extract_caregivers(secs)
        self.assertIn("Mats Lindberg", cg)
        self.assertIn("Dorthe Lorenzen", cg)
        self.assertIn("Susanne Keller Hansen", cg)
        self.assertIn("Jablonska Agata", cg)
        self.assertNotIn("System", cg)
        self.assertNotIn("*KM*", cg)


if __name__ == "__main__":
    unittest.main()
