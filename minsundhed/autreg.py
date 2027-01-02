"""Look up healthcare persons (from journal notes / radiology) in AutReg.

AutReg = Styrelsen for Patientsikkerheds autorisationsregister:
https://autregweb.stps.dk/da  (public search API, POST /api/search/GetSearchResults)

Extracts names from structured fields in Min Sundhed data:
  - journal note texts: behandlerNavn (+ behandlerTitel), registreretAf
  - radiology descriptions: undersoegelse.svarLaege
and resolves each name against AutReg with fuzzy order/hyphen matching.
"""
import json
import re
import time
import unicodedata
import urllib.parse
import urllib.request
import zlib
from pathlib import Path

from .state import log, write_text_atomic

AUTREG_URL = "https://autregweb.stps.dk/api/search/GetSearchResults"
AUTREG_CACHE_TTL_DAYS = 30
SKIP_NAMES = {"system", "bookingsystemuser", "bookingsystem", "*km*", "epj"}


def _norm(s):
    s = (s or "").lower()
    s = s.replace("æ", "ae").replace("ø", "oe").replace("å", "aa")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return s.strip()


def _tokens(s):
    return {t for t in _norm(s).split() if t}


def autreg_search(name, page_size=100):
    """POST to AutReg public search. Returns dict items/totalCount."""
    q = "?healthcareName=" + urllib.parse.quote(name)
    body = json.dumps({"Category": "Sundhedsperson", "Page": 0, "PageSize": page_size,
                       "Query": q, "Language": "da"}).encode()
    req = urllib.request.Request(AUTREG_URL, data=body, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "Accept": "application/json",
                                          "User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8-sig"))


def _match_score(name, item):
    """2 = all name tokens match (order-insensitive, allows hyphenated/middle names);
    1 = name tokens are subset of candidate tokens; 0 = no match."""
    want = _tokens(name)
    if not want:
        return 0
    cand = _tokens(f"{item.get('column1', '')} {item.get('column2', '')}")
    if want == cand:
        return 2
    if want <= cand:
        return 1
    return 0


def resolve_name(name, cache, refresh_after_days=AUTREG_CACHE_TTL_DAYS):
    """Cached AutReg lookup for one name. Returns a compact resolved record."""
    key = _norm(name)
    now = time.time()
    entry = cache.get(key)
    # up to 14 extra days per name, so the whole cache doesn't expire in the same run
    ttl = refresh_after_days * 86400 + zlib.crc32(key.encode()) % (14 * 86400)
    if entry and (now - entry.get("fetched_at", 0)) < ttl:
        return entry
    result = {"name": name, "fetched_at": now, "found": False, "matches": [],
              "total": 0, "error": None}
    try:
        j = autreg_search(name)
        items = j.get("items") or []
        result["total"] = j.get("totalCount", len(items))
        scored = [(_match_score(name, it), it) for it in items]
        best = max([s for s, _ in scored], default=0)
        if best:
            for s, it in scored:
                if s == best:
                    result["matches"].append({
                        "name": f"{it.get('column1', '')} {it.get('column2', '')}".strip(),
                        "profession": it.get("column4"),
                        "birthdate": it.get("column3"),
                        "status": (it.get("authorizationStatusObject") or {}).get("value"),
                        "valid": (it.get("authorizationStatusObject") or {}).get("isValid"),
                        "match": "exact" if s == 2 else "partial",
                        "id": it.get("id"),
                    })
            result["found"] = True
    except Exception as e:
        result["error"] = str(e)[:150]
        log("ERROR", "autreg", f"lookup failed: {result['error']}")
        # a stale answer beats a fake "not found"; neither is cached
        return {**entry, "stale": True} if entry else result
    cache[key] = result
    return result


def extract_caregivers(sections):
    """Names found in note texts + radiology descriptions. Returns {name: {titles, sources, count}}."""
    names = {}

    def add(name, title=None, source="note"):
        name = (name or "").strip()
        if not name or name.lower() in SKIP_NAMES or name.startswith("*"):
            return
        if _tokens(name) <= {"bookingsystemuser", "system"} or "system" in _norm(name):
            return
        rec = names.setdefault(name, {"titles": [], "sources": set(), "count": 0})
        rec["count"] += 1
        rec["sources"].add(source)
        if title and title not in rec["titles"]:
            rec["titles"].append(title)

    for nt in (sections.get("journal_note_texts") or {}).values():
        if not isinstance(nt, dict):
            continue
        add(nt.get("behandlerNavn"), nt.get("behandlerTitel"), "note")
        reg = (nt.get("registreretAf") or "").strip()
        if reg and reg != (nt.get("behandlerNavn") or "").strip() and reg not in SKIP_NAMES and not reg.startswith("*"):
            add(reg, None, "registered_by")
    for r in (sections.get("radiology_details") or {}).values():
        u = (r or {}).get("undersoegelse") or {}
        add(u.get("svarLaege"), None, "radiology")
    return names


def health_persons_section(sections, mon_dir, refresh_after_days=AUTREG_CACHE_TTL_DAYS):
    """Build the 'health_persons' monitor section: caregivers enriched with AutReg data."""
    mon_dir = Path(mon_dir)
    cache_file = mon_dir / "cache" / "_autreg.json"
    cache = {}
    if cache_file.exists():
        try:
            cache = json.loads(cache_file.read_text())
        except Exception:
            cache = {}
    caregivers = extract_caregivers(sections)
    out = {}
    fails = 0
    for name, info in sorted(caregivers.items()):
        if fails >= 3:  # AutReg is down: don't wait out a timeout for every name
            res = cache.get(_norm(name)) or {"error": "skipped"}
        else:
            res = resolve_name(name, cache, refresh_after_days)
            fails = fails + 1 if (res.get("error") or res.get("stale")) else 0
        if res.get("error"):
            continue  # picked up on a later run
        out[name] = {
            "name": name,
            "titles": sorted(info["titles"]),
            "sources": sorted(info["sources"]),
            "count": info["count"],
            "autreg_found": res.get("found"),
            "autreg_status": [m.get("status") for m in res.get("matches") or []],
            "autreg_profession": [m.get("profession") for m in res.get("matches") or []],
            "autreg_birthdate": [m.get("birthdate") for m in res.get("matches") or []],
            "autreg_match": [m.get("match") for m in res.get("matches") or []],
            "autreg_total": res.get("total"),
        }
    try:
        write_text_atomic(cache_file, json.dumps(cache, ensure_ascii=False))
    except Exception as e:
        log("ERROR", "autreg", f"could not save cache: {e}")
    return out

