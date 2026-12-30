"""Session storage, refresh flow and the low-level HTTP client."""
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .captures import capture_files, parse_chlz
from .config import (APP_UA, BASE_DIR, DEFAULT_API_KEY, H_LOGIN_SVC,
                     LOGIN_SVC_API_KEY)
from .errors import ApiError, LoginRequired

_SESSION_LOCK = threading.Lock()


def save_session(base_dir, sess):
    sess_file = Path(base_dir) / "monitor" / "session.json"
    try:
        (Path(base_dir) / "monitor").mkdir(parents=True, exist_ok=True)
        sess_file.write_text(json.dumps(sess, ensure_ascii=False, indent=2))
        os.chmod(sess_file, 0o600)
    except Exception:
        pass


def build_session(base_dir, capture_file=None):
    """Merge saved session.json, env vars and captures for credentials/refresh token."""
    base_dir = Path(base_dir)
    sess = {}
    sess_file = base_dir / "monitor" / "session.json"
    if sess_file.exists():
        try:
            sess = json.loads(sess_file.read_text())
        except Exception:
            sess = {}
    people = {}
    logged_in = None
    cap_files = [Path(capture_file)] if capture_file else capture_files(base_dir)
    best_creds = sess if sess.get("session_guid") else None
    best_refresh = sess if sess.get("refresh_token") else None
    for cf in cap_files:
        info = parse_chlz(cf)
        cr = info.get("creds")
        if cr and cr.get("session_guid"):
            if not best_creds or (cr.get("captured_at") or "") >= (best_creds.get("captured_at") or ""):
                best_creds = cr
        rf = info.get("refresh")
        if rf and rf.get("refresh_token"):
            if not best_refresh or (rf.get("captured_at") or "") >= (best_refresh.get("captured_at") or ""):
                best_refresh = rf
        people.update(info.get("people") or {})
        if info.get("logged_in"):
            logged_in = info["logged_in"]
    merged = dict(sess)
    if best_creds:
        merged.update(best_creds)
    if best_refresh:
        for k in ("refresh_token", "login_api_key", "refresh_captured_at"):
            if k in best_refresh:
                merged[k] = best_refresh[k]
        if best_refresh.get("refresh_token"):
            merged["refresh_token"] = best_refresh["refresh_token"]
            merged["login_api_key"] = best_refresh.get("login_api_key") or LOGIN_SVC_API_KEY
            merged["refresh_captured_at"] = best_refresh.get("captured_at")
    sess = merged

    # env / explicit overrides
    if os.environ.get("SUNDHED_SESSION_GUID"):
        sess["session_guid"] = os.environ["SUNDHED_SESSION_GUID"]
    if os.environ.get("SUNDHED_SS_PID"):
        sess["ss_pid"] = os.environ["SUNDHED_SS_PID"]
        sess["cookie"] = f"SRVNAME=webportal177; ss-pid={sess['ss_pid']}"
    if os.environ.get("SUNDHED_API_KEY"):
        sess["api_key"] = os.environ["SUNDHED_API_KEY"]
    if os.environ.get("SUNDHED_REFRESH_TOKEN"):
        sess["refresh_token"] = os.environ["SUNDHED_REFRESH_TOKEN"]
    sess.setdefault("api_key", DEFAULT_API_KEY)
    sess.setdefault("login_api_key", LOGIN_SVC_API_KEY)
    if not sess.get("cookie") and sess.get("ss_pid"):
        sess["cookie"] = f"SRVNAME=webportal177; ss-pid={sess['ss_pid']}"
    if sess.get("ss_pid") and "ss-pid=" not in (sess.get("cookie") or ""):
        sess["cookie"] = f"ss-pid={sess['ss_pid']}"

    # merge people file if present
    people_file = base_dir / "monitor" / "people.json"
    if people_file.exists():
        try:
            old = json.loads(people_file.read_text())
            merged_people = dict(old.get("people") or {})
            merged_people.update(people)
            people = merged_people
            if not logged_in and old.get("logged_in"):
                logged_in = old["logged_in"]
        except Exception:
            pass

    if not sess.get("session_guid") and not sess.get("refresh_token"):
        raise LoginRequired("No session or refresh token found in any capture or session.json")
    if not sess.get("cookie"):
        raise LoginRequired("No ss-pid cookie found in any capture or session.json")

    (base_dir / "monitor").mkdir(parents=True, exist_ok=True)
    (base_dir / "monitor" / "people.json").write_text(
        json.dumps({"logged_in": logged_in, "people": people}, ensure_ascii=False, indent=2))
    save_session(base_dir, sess)
    return sess, people, logged_in


def refresh_session(sess, base_dir=None):
    """Use the refresh token to get a fresh sessionGuid (15 min idle timeout)."""
    rt = sess.get("refresh_token")
    if not rt:
        raise LoginRequired("Session expired and no refresh token saved (need a new capture)")
    url = f"https://{H_LOGIN_SVC}/api/v4/session"
    body = json.dumps({"refreshToken": rt}).encode()
    headers = {
        "Api-Key": sess.get("login_api_key") or LOGIN_SVC_API_KEY,
        "Cookie": sess.get("cookie") or "",
        "Session-Guid": "-",
        "User-Agent": APP_UA,
        "Content-Type": "application/json; charset=UTF-8",
        "Accept": "*/*",
        "Accept-Language": "da-DK",
        "Cache-Control": "no-store, no-cache",
        "Pragma": "no-cache",
        "Expires": "0",
    }
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            j = json.loads(r.read().decode("utf-8-sig"))
    except urllib.error.HTTPError as e:
        b = e.read()[:300].decode("utf-8", "replace")
        raise LoginRequired(f"refresh failed: HTTP {e.code} {b}")
    except Exception as e:
        raise ApiError(f"session refresh failed: {e}")
    sg = j.get("sessionGuid")
    if not sg:
        raise LoginRequired(f"refresh returned no sessionGuid: {str(j)[:200]}")
    sess["session_guid"] = sg
    sess["app_session_timeout_minutes"] = j.get("appSessionTimeoutMinutes")
    sess["_refreshed_seq"] = sess.get("_refreshed_seq", 0) + 1
    save_session(Path(base_dir) if base_dir else BASE_DIR, sess)
    return sess


def api(sess, host, path, params=None, method="GET", base_dir=None, _retry=True):
    """Authenticated JSON request against a Min Sundhed host.

    On 401/403 tries the refresh token once and retries; 5xx GET retried once.
    """
    url = f"https://{host}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    headers = {
        "Accept": "*/*",
        "Accept-Language": "da-DK",
        "Api-Key": sess["api_key"],
        "Session-Guid": sess["session_guid"],
        "Cookie": sess["cookie"],
        "User-Agent": APP_UA,
        "Content-Type": "application/json; charset=UTF-8",
        "Cache-Control": "no-store, no-cache",
        "Pragma": "no-cache",
        "Expires": "0",
        "Connection": "keep-alive",
    }
    data = None
    if method == "POST":
        data = b""
        headers["Content-Length"] = "0"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            raw = r.read()
        return json.loads(raw.decode("utf-8-sig"))
    except urllib.error.HTTPError as e:
        body = e.read()[:300].decode("utf-8", "replace")
        if e.code in (401, 403):
            if _retry and sess.get("refresh_token"):
                with _SESSION_LOCK:
                    old = sess.get("session_guid")
                    # another thread may already have refreshed
                    refresh_session(sess, base_dir)
                if sess.get("session_guid") != old:
                    return api(sess, host, path, params, method, base_dir, _retry=False)
            raise LoginRequired(f"HTTP {e.code} from {host}{path}: {body}")
        if e.code >= 500 and method == "GET" and _retry:
            time.sleep(0.6)
            return api(sess, host, path, params, method, base_dir, _retry=False)
        raise ApiError(f"HTTP {e.code} from {host}{path}: {body}")
    except LoginRequired:
        raise
    except Exception as e:
        raise ApiError(f"{url}: {e}")
