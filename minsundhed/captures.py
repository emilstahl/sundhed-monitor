"""Parse Charles Proxy .chlz dumps (zip of *-meta.json / *-req.json / *-res.json).

Extracts:
  - session credentials (Api-Key, Session-Guid, cookie ss-pid)
  - refresh token from POST /api/v4/session request body
  - known people (logged-in user, selected users, power-of-attorney delegates)
"""
import json
import zipfile
from pathlib import Path

from .config import DEFAULT_API_KEY, H_LOGIN_SVC, LOGIN_SVC_API_KEY


def _parse_cookie(cookie):
    ss_pid = None
    for part in (cookie or "").split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            if k == "ss-pid":
                ss_pid = v
    return ss_pid


def parse_chlz(path):
    """Extract credentials, refresh token and people from a Charles Proxy .chlz dump."""
    out = {"creds": None, "refresh": None, "people": {}, "logged_in": None}
    try:
        z = zipfile.ZipFile(path)
    except Exception:
        return out
    with z:
        names = set(z.namelist())
        metas = [n for n in names if n.endswith("-meta.json")]
        best = None
        for n in metas:
            try:
                m = json.loads(z.read(n))
            except Exception:
                continue
            start = (m.get("times") or {}).get("start") or ""
            p = m.get("path") or ""
            hdrs = {h["name"].lower(): h["value"] for h in
                    ((m.get("request") or {}).get("header") or {}).get("headers", [])}
            cookie = hdrs.get("cookie") or ""
            # credentials from requests that actually carry a real session guid
            sg = hdrs.get("session-guid") or ""
            if sg and sg != "-" and sg.strip():
                if best is None or start > best[0]:
                    best = (start, {
                        "api_key": hdrs.get("api-key") or DEFAULT_API_KEY,
                        "session_guid": sg,
                        "ss_pid": _parse_cookie(cookie),
                        "cookie": cookie,
                        "captured_at": start,
                        "source": str(path),
                    })
            # refresh token from POST /api/v4/session request body
            if p.startswith("/api/v4/session") and m.get("host") == H_LOGIN_SVC:
                rbf = (m.get("request") or {}).get("bodyFile")
                if rbf and rbf in names:
                    try:
                        rb = json.loads(z.read(rbf))
                    except Exception:
                        rb = {}
                    if rb.get("refreshToken") and start >= (out["refresh"] or {}).get("captured_at", ""):
                        out["refresh"] = {
                            "refresh_token": rb["refreshToken"],
                            "login_api_key": hdrs.get("api-key") or LOGIN_SVC_API_KEY,
                            "ss_pid": _parse_cookie(cookie),
                            "cookie": cookie,
                            "captured_at": start,
                            "source": str(path),
                        }
            # people / login user from responses
            rbf = (m.get("response") or {}).get("bodyFile")
            if not rbf or rbf not in names:
                continue
            try:
                body = json.loads(z.read(rbf))
            except Exception:
                continue
            if p.startswith("/api/v5/user/switch/") or p.startswith("/api/v3/userinfo"):
                lu = body.get("loggedInUser")
                su = body.get("selectedUser")
                if lu and lu.get("id"):
                    out["logged_in"] = {"id": lu["id"], "name": (lu.get("name") or {}).get("full")}
                for u in (lu, su):
                    if u and u.get("id"):
                        out["people"][u["id"]] = (u.get("name") or {}).get("full")
            if p.startswith("/api/v4/user/delegations/fuldmagt"):
                poa = (body.get("powerOfAttorney") or {}).get("items") or []
                for it in poa:
                    if it.get("id"):
                        out["people"][it["id"]] = (it.get("personName") or {}).get("full")
        if best:
            out["creds"] = best[1]
    return out


def capture_files(base_dir):
    """All capture files in base_dir and monitor/captures/ (newest last by name)."""
    files = sorted(Path(base_dir).glob("*.chlz*"))
    cap_dir = Path(base_dir) / "monitor" / "captures"
    if cap_dir.exists():
        files += sorted(cap_dir.glob("*.chlz*"))
    return [f for f in files if f.is_file()]
