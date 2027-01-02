"""Whole monitor runs against a fake Min Sundhed server (no network, temp folder)."""
import contextlib
import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.parse
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from minsundhed import auth, cli

NAMES = {"O": "Owner One", "D": "Dele Gate"}


class Resp:
    def __init__(self, body):
        self.body = json.dumps(body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.body


class Server:
    """One account (O) with power of attorney for D. Ids change with every login."""

    def __init__(self):
        self.n = 0  # login counter
        self.hits = 0
        self.guid = "g0"
        self.sel = "O"
        self.labs = {"O": ["o1"], "D": ["d1"]}
        self.ntfy = []
        self.kill = None  # fn(path, selected) -> True: the session dies before this request

    def user(self, who):
        return {"id": f"{who}-{self.n}", "name": {"full": NAMES[who]}}

    def __call__(self, req, timeout=None):
        self.hits += 1
        u = urllib.parse.urlsplit(req.full_url)
        path, q = u.path, dict(urllib.parse.parse_qsl(u.query))

        def fail(code):
            raise urllib.error.HTTPError(req.full_url, code, "no", {}, io.BytesIO(b"denied"))

        if u.netloc == "ntfy.sh":
            self.ntfy.append(req.data.decode())
            return Resp({})
        if path == "/api/v4/session":  # refresh: new session, new ids, owner selected
            self.n += 1
            self.guid, self.sel = f"g{self.n}", "O"
            return Resp({"sessionGuid": self.guid, "appSessionTimeoutMinutes": 15})
        if self.kill and self.kill(path, self.sel):
            self.guid = "dead"
        if req.get_header("Session-guid") != self.guid:
            fail(401)
        if "minsundhedcore" in u.netloc:
            return Resp({})
        if path == "/api/v3/userinfo":
            return Resp({"loggedInUser": self.user("O"), "selectedUser": self.user(self.sel)})
        if path.endswith("/delegations/fuldmagt"):
            return Resp({"powerOfAttorney": {"items": [
                {"id": f"D-{self.n}", "personName": {"full": NAMES["D"]}}]}})
        if "/user/switch/" in path:
            who, _, n = path.rsplit("/", 1)[1].partition("-")
            if n != str(self.n):
                fail(403)  # an id from an earlier login
            self.sel = who
            return Resp({"selectedUser": self.user(who), "loggedInUser": self.user("O")})
        if path == "/api/v2/appointments":
            return Resp({"appointments": []})
        if path == "/api/v2/medicinecard":
            return Resp({"items": [{"id": "med-" + self.sel}]})
        if path.endswith("/vaccinations/effectuated"):
            return Resp({"vaccines": []})
        if path == "/api/v5/timeline":
            ids = self.labs[self.sel] if q.get("scope") in (None, "LabResult") else []
            return Resp({"timeline": [{"year": "2027", "items": [{"header": "1. januar", "items": [
                {"id": i, "title": "Lab", "subtype": "Other", "lastUpdated": "x"} for i in ids]}]}]})
        if path == "/api/v1/referrals" and self.sel == "D":
            fail(403)  # delegates may not see referrals; the session itself is fine
        return Resp({"v": self.sel})


class EndToEndTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        (self.base / "monitor").mkdir()
        (self.base / "monitor" / "session.json").write_text(json.dumps(
            {"session_guid": "g0", "cookie": "ss-pid=x", "refresh_token": "r", "captured_at": "1"}))
        self.server = Server()
        self.args = Namespace(command="monitor", who="all", capture_file=None, base_dir=str(self.base),
                              workers=1, full=False, interval=0, alert=False, new_only=False,
                              webhook=None, ntfy="t", summary_only=True, quiet=True)
        for p in (patch("urllib.request.urlopen", self.server), patch("time.sleep"),
                  patch.object(auth, "BASE_DIR", self.base),
                  patch.dict(os.environ, {"SUNDHED_MIN_INTERVAL": "0"}),
                  contextlib.redirect_stdout(io.StringIO())):
            p.__enter__()
            self.addCleanup(p.__exit__, None, None, None)
        self.addCleanup(self.tmp.cleanup)

    def run_monitor(self):
        return cli.cmd_monitor(self.args)

    def state(self, slug="dele-gate"):
        return json.loads((self.base / "monitor" / "state" / f"{slug}.json").read_text())

    def test_new_item_alerts_once_and_denied_endpoint_costs_no_login(self):
        self.assertEqual(self.run_monitor(), 0)
        self.assertEqual(self.server.ntfy, [])  # baseline never alerts
        self.server.labs["D"].append("d2")
        self.assertEqual(self.run_monitor(), 0)
        self.assertEqual(len(self.server.ntfy), 1)
        self.assertIn("Dele Gate: 1", self.server.ntfy[0])
        self.assertNotIn("Owner One", self.server.ntfy[0])
        self.assertEqual(self.server.n, 0)
        self.assertEqual(self.state()["denied"], ["referrals"])

    def test_app_taking_the_session_pauses_the_monitor_without_a_refresh(self):
        self.run_monitor()
        self.server.guid = "phone"  # the app refreshed: our session is dead
        self.assertEqual(self.run_monitor(), 0)
        self.assertEqual(self.server.n, 0)  # we did not refresh it back
        pause = self.base / "monitor" / "pause.json"
        self.assertTrue(pause.exists())
        hits = self.server.hits
        self.assertEqual(self.run_monitor(), 0)
        self.assertEqual(self.server.hits, hits)  # paused runs send nothing
        pause.write_text(json.dumps({"until": 0, "streak": 1}))
        self.assertEqual(self.run_monitor(), 0)
        self.assertEqual(self.server.n, 1)  # after the pause we log in again
        self.assertFalse(pause.exists())
        self.assertEqual(self.server.ntfy, [])

    @patch.dict(os.environ, {"SUNDHED_YIELD_MINUTES": "0"})
    def test_session_dying_mid_fetch_never_saves_the_owners_data(self):
        self.run_monitor()
        once = []
        self.server.kill = lambda path, sel: (sel == "D" and "vaccinations" in path
                                              and not once and not once.append(1))
        self.assertEqual(self.run_monitor(), 0)
        self.assertEqual(self.server.n, 1)  # one refresh, and the stale ids were replaced
        s = self.state()["sections"]
        self.assertEqual((list(s["labs"]), list(s["medicine"])), (["d1"], ["med-D"]))
        self.assertEqual(s["dentist"]["dentistSelection"], {"v": "D"})
        self.assertEqual(self.server.ntfy, [])

    @patch.dict(os.environ, {"SUNDHED_YIELD_MINUTES": "0"})
    def test_session_that_keeps_dying_skips_the_person_and_alerts_once(self):
        self.run_monitor()
        before = self.state()
        self.server.kill = lambda path, sel: sel == "D" and "appointments" in path
        for _ in range(4):
            self.assertEqual(self.run_monitor(), 1)
        self.assertLessEqual(self.server.n, 4 * auth.MAX_REFRESHES_PER_RUN)
        self.assertEqual(self.state(), before)
        self.assertEqual(len(self.server.ntfy), 1)
        self.assertIn("failing", self.server.ntfy[0])
