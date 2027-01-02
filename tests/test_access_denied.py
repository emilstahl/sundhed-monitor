import io
import unittest
import urllib.error
from unittest.mock import patch

from minsundhed import auth
from minsundhed.errors import AccessDenied


def forbidden(url, headers, method):
    if url.endswith("/userinfo"):
        return {}
    raise urllib.error.HTTPError(url, 403, "no", {}, io.BytesIO(b"logged off"))


class AccessDeniedTest(unittest.TestCase):
    def test_403_with_live_session_does_not_refresh(self):
        sess = {"api_key": "k", "session_guid": "g", "cookie": "c", "refresh_token": "r"}
        with patch.object(auth, "_http_once", forbidden), patch.object(auth, "_pace"), \
                patch.object(auth, "log"), patch.object(auth, "refresh_session") as refresh:
            with self.assertRaises(AccessDenied):
                auth.api(sess, "h", "/x")
        refresh.assert_not_called()
