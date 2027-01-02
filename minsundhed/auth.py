"""Session storage, refresh flow and the low-level HTTP client."""
import json
import os
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .captures import capture_files, parse_chlz
from .config import (APP_UA, BASE_DIR, DEFAULT_API_KEY, H_LOGIN, H_LOGIN_SVC,
                     LOGIN_SVC_API_KEY)
from .errors import (AccessDenied, ApiError, LoginRequired, RetryNeeded,
                     SessionTakenOver)
from .state import log, write_text_atomic

# A session that keeps dying right after a refresh usually means another login on the
# same account (the phone app): stop instead of logging each other out all run long.
MAX_REFRESHES_PER_RUN = 4

_SESSION_LOCK = threading.Lock()
_RATE_LOCK = threading.Lock()
_LAST_REQUEST_AT = [0.0]
_COOLDOWN_UNTIL = [0.0]


def _min_interval():
    """Minimum gap between HTTP requests (seconds) to avoid burst-triggered 500/logout."""
    try:
        return max(0.0, float(os.environ.get("SUNDHED_MIN_INTERVAL", "0.2")))
    except Exception:
        return 0.2


def _pace():
    """Global request pacing + shared cooldown after server-side errors."""
    gap = _min_interval()
    while True:
        wait = 0.0
        with _RATE_LOCK:
            now = time.monotonic()
            target = max(_LAST_REQUEST_AT[0] + gap, _COOLDOWN_UNTIL[0])
            if now >= target:
                _LAST_REQUEST_AT[0] = now
                return
            wait = target - now
        time.sleep(min(wait, 0.25))


def _cooldown(seconds):
    with _RATE_LOCK:
        _COOLDOWN_UNTIL[0] = max(_COOLDOWN_UNTIL[0], time.monotonic() + seconds)


def _backoff_sleep(attempt, base=0.8, cap=8.0):
    """Exponential backoff with jitter: 0.8, 1.6, 3.2 ... capped, +-30%."""
    delay = min(cap, base * (2 ** max(0, attempt - 1)))
    delay *= 0.7 + random.random() * 0.6
    time.sleep(delay)


def yield_minutes():
    """How long the monitor stays away after the phone app took the session (0 = never yield)."""
    try:
        return max(0.0, float(os.environ.get("SUNDHED_YIELD_MINUTES", "30")))
    except Exception:
        return 30.0


def _taken_over(sess):
    """True if the session died too soon to be the idle timeout.

    The account has ONE live session per refresh token: every refresh kills the previous
    session. So if ours is dead shortly after it last worked, the phone app refreshed, and
    refreshing back would sign the app out while it is being used.
    """
    if sess.get("_taken_over"):
        return True
    idle = (sess.get("app_session_timeout_minutes") or 15) * 60
    if yield_minutes() > 0 and time.time() - sess.get("last_ok", 0) < idle - 120:
        sess["_taken_over"] = True
        sess["last_ok"] = 0  # the first run after the pause may refresh
        return True
    return False


def save_session(base_dir, sess):
    sess_file = Path(base_dir) / "monitor" / "session.json"
    try:
        # keys starting with "_" are per-run bookkeeping, never persisted
        write_text_atomic(sess_file, json.dumps({k: v for k, v in sess.items() if not k.startswith("_")},
                                                ensure_ascii=False, indent=2))
    except Exception as e:
        log("ERROR", "auth", f"could not save session.json: {e}")


def _redact(path):
    return re.sub(r"[0-9a-fA-F]{8}-[0-9a-fA-F-]{27}", "<id>", path)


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
        try:
            os.chmod(cf, 0o600)
        except Exception:
            pass
        info = parse_chlz(cf)
        cr = info.get("creds")
        if cr and cr.get("session_guid"):
            if not best_creds or (cr.get("captured_at") or "") > (best_creds.get("captured_at") or ""):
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
    sess = {k: v for k, v in merged.items() if not k.startswith("_")}
    sess["_base_dir"] = str(base_dir)  # where refresh_session() saves (honours --base-dir)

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

    write_text_atomic(base_dir / "monitor" / "people.json",
                      json.dumps({"logged_in": logged_in, "people": people}, ensure_ascii=False, indent=2))
    save_session(base_dir, sess)
    return sess, people, logged_in


def refresh_session(sess, base_dir=None):
    """Use the refresh token to get a fresh sessionGuid (15 min idle timeout)."""
    rt = sess.get("refresh_token")
    if not rt:
        raise LoginRequired("Session expired and no refresh token saved (need a new capture)")
    if sess.get("_refreshes", 0) >= MAX_REFRESHES_PER_RUN:
        raise ApiError(f"session died again after {MAX_REFRESHES_PER_RUN} refreshes this run "
                       "(another login on the same account?); giving up until the next run")
    sess["_refreshes"] = sess.get("_refreshes", 0) + 1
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
    j = None
    last_err = None
    for attempt in range(1, 4):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                j = json.loads(r.read().decode("utf-8-sig"))
            break
        except urllib.error.HTTPError as e:
            b = e.read()[:300].decode("utf-8", "replace")
            # 5xx / 429 from the refresh endpoint are transient (seen: sporadic HTTP 500)
            if e.code >= 500 or e.code == 429:
                last_err = f"HTTP {e.code} {b}"
                log("ERROR", "auth", f"session refresh attempt {attempt}/3: HTTP {e.code}")
                if attempt < 3:
                    time.sleep(1.0 * attempt)
                    continue
                raise ApiError(f"session refresh transient failure after {attempt} attempts: {last_err}")
            raise LoginRequired(f"refresh failed: HTTP {e.code} {b}")
        except Exception as e:
            last_err = str(e)
            log("ERROR", "auth", f"session refresh attempt {attempt}/3: {last_err[:150]}")
            if attempt < 3:
                time.sleep(1.0 * attempt)
                continue
            raise ApiError(f"session refresh failed: {last_err}")
    if not j:
        raise ApiError(f"session refresh failed: {last_err}")
    sg = j.get("sessionGuid")
    if not sg:
        raise LoginRequired(f"refresh returned no sessionGuid: {str(j)[:200]}")
    sess["session_guid"] = sg
    sess["app_session_timeout_minutes"] = j.get("appSessionTimeoutMinutes")
    sess["_refreshed_seq"] = sess.get("_refreshed_seq", 0) + 1
    sess["last_ok"] = time.time()
    save_session(Path(base_dir or sess.get("_base_dir") or BASE_DIR), sess)
    return sess


def _http_once(url, headers, method, timeout=45):
    """Single HTTP request -> parsed JSON, raises urllib HTTPError on status errors."""
    data = b"" if method == "POST" else None
    if method == "POST":
        headers = dict(headers)
        headers["Content-Length"] = "0"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw.decode("utf-8-sig"))


def _session_alive(sess):
    try:
        api(sess, H_LOGIN, "/api/v3/userinfo", relogin=False, _retry=False)
        return True
    except (ApiError, LoginRequired):
        return False


def api(sess, host, path, params=None, method="GET", base_dir=None, _retry=True, relogin=True):
    """Authenticated JSON request against a Min Sundhed host.

    Pacing: global min gap between requests (SUNDHED_MIN_INTERVAL, default 0.2 s)
    plus a brief shared cooldown when the server answers 5xx.

    Retries (up to 3 attempts for transient errors):
      - 401/403: use the refresh token once (global sequence bump -> higher layer
        re-switches the person if needed), then retry with the new session.
      - 429: respect Retry-After (or backoff) and retry.
      - 5xx / network timeout: exponential backoff + jitter, shared cooldown, retry.
      - other 4xx: fail immediately (ApiError).
    """
    url = f"https://{host}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    attempts = 3 if _retry else 1
    refreshed = False
    last_body = ""
    for attempt in range(1, attempts + 1):
        _pace()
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
        try:
            result = _http_once(url, headers, method)
            if not sess.get("_taken_over"):
                sess["last_ok"] = time.time()
            return result
        except urllib.error.HTTPError as e:
            last_body = e.read()[:300].decode("utf-8", "replace")
            code = e.code
            used = headers["Session-Guid"]
            if code in (401, 403) and relogin and sess.get("session_guid") == used and _session_alive(sess):
                if method == "GET":
                    # refreshing here would switch back to the owner and fetch THEIR data
                    raise AccessDenied(f"no access (HTTP {code}) to {host}{_redact(path)}")
                # e.g. a switch to an id from an earlier login: re-read the ids, don't refresh
                raise LoginRequired(f"HTTP {code} from {host}{_redact(path)} with a live session: {last_body}")
            log("ERROR", "auth", f"HTTP {code} {host}{_redact(path)} attempt {attempt}/{attempts}")
            if code in (401, 403):
                # 403 can be "logged off for security reasons" - same handling
                if relogin and not refreshed and sess.get("refresh_token"):
                    refreshed = True
                    with _SESSION_LOCK:
                        # another worker may already have refreshed while we waited
                        if sess.get("session_guid") == used:
                            if _taken_over(sess):
                                raise SessionTakenOver(f"session died on {host}{_redact(path)}")
                            refresh_session(sess, base_dir)
                    if sess.get("session_guid") != used:
                        if sess.get("_in_person"):
                            # the new session has the owner selected: stop this person's fetch now
                            raise RetryNeeded("session refreshed during fetch")
                        time.sleep(0.3)
                        continue  # retry with refreshed session
                raise LoginRequired(f"HTTP {code} from {host}{_redact(path)}: {last_body}")
            if code == 429:
                ra = e.headers.get("Retry-After") if e.headers else None
                try:
                    delay = float(ra)
                except Exception:
                    delay = 1.5 * attempt
                _cooldown(min(delay, 15))  # slows all workers, via _pace()
                continue
            if code >= 500:
                _cooldown(1.5)
                if attempt < attempts:
                    _backoff_sleep(attempt)
                    continue
                raise ApiError(f"HTTP {code} from {host}{_redact(path)}: {last_body}")
            raise ApiError(f"HTTP {code} from {host}{_redact(path)}: {last_body}")
        except (LoginRequired, AccessDenied, RetryNeeded, SessionTakenOver):
            raise
        except Exception as e:
            # network errors / timeouts / bad JSON
            log("ERROR", "auth", f"{host}{_redact(path)} attempt {attempt}/{attempts}: {type(e).__name__}: {str(e)[:100]}")
            if attempt < attempts:
                _backoff_sleep(attempt)
                continue
            raise ApiError(f"{host}{_redact(path)}: {e}")
    raise ApiError(f"HTTP error after {attempts} attempt(s) from {host}{_redact(path)}: {last_body[:120]}")
