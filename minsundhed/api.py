"""Min Sundhed endpoint wrappers and the per-person fetch pipeline."""
import json
import time
from concurrent.futures import ThreadPoolExecutor

from .auth import api
from .config import (APP_VERSION, H_APPT, H_BEHANDLERE, H_CONSENT, H_CORE,
                     H_DENTIST, H_HENV, H_LOGIN, H_MED, H_ORGAN, H_TL, H_VACC)
from .errors import (AccessDenied, ApiError, LoginRequired, RetryNeeded,
                     SessionTakenOver)
from .state import log


# --------------------------------------------------------------------------
# account-level endpoints
# --------------------------------------------------------------------------

def switch_user(sess, user_id, people):
    """Switch the active session to another person (power of attorney)."""
    r = api(sess, H_LOGIN, f"/api/v5/user/switch/{user_id}", method="POST")
    su = (r or {}).get("selectedUser") or {}
    if su.get("id") != user_id:
        raise ApiError(f"switch to {user_id} did not take effect: {str(r)[:200]}")
    lu = r.get("loggedInUser") or {}
    if lu.get("id"):
        people.setdefault(lu["id"], (lu.get("name") or {}).get("full"))
    people[user_id] = (su.get("name") or {}).get("full") or people.get(user_id)
    return r


def get_fuldmagt(sess):
    return api(sess, H_LOGIN, "/api/v4/user/delegations/fuldmagt")


def get_userinfo(sess):
    return api(sess, H_LOGIN, "/api/v3/userinfo")


def live_people(sess):
    """Live logged-in user + delegates (ids are per-login, never trust old captures)."""
    ui = get_userinfo(sess) or {}
    lu = ui.get("loggedInUser") or {}
    logged_in = {"id": lu.get("id"), "name": (lu.get("name") or {}).get("full")} if lu.get("id") else None
    fuld = get_fuldmagt(sess) or {}
    people = {}
    if logged_in:
        people[logged_in["id"]] = logged_in["name"]
    delegates = ((fuld.get("powerOfAttorney") or {}).get("items") or [])
    for it in delegates:
        if it.get("id"):
            people[it["id"]] = (it.get("personName") or {}).get("full") or it.get("id")
    return logged_in, people, delegates


def _flatten_items(items):
    out = {}
    for i, it in enumerate(items or []):
        k = it.get("id") if isinstance(it, dict) else None
        out[str(k or i)] = it
    return out


def _safe(errors, label, fn):
    """Run an optional endpoint; keep auth/retry exceptions, swallow other API errors."""
    try:
        return fn()
    except (LoginRequired, RetryNeeded):
        raise
    except AccessDenied as e:
        errors.append(("denied:" + label, str(e)[:120]))
        return {}  # not "keep previous": earlier data here may be the owner's
    except ApiError as e:
        errors.append((label, str(e)[:120]))
        return {"_error": "unavailable"}


def fetch_extra(sess, errors):
    """Extra features discovered from the Android APK: dentist, GP, referrals,
    prescription dispensings, CAVE allergies, organ donation, consent."""
    out = {}

    def dentist():
        return {
            "dentistSelection": api(sess, H_DENTIST, "/api/v1/dentist/dentistSelection"),
            "hasRegistered": api(sess, H_DENTIST, "/api/v1/dentist/hasRegistered"),
        }
    out["dentist"] = _safe(errors, "dentist", dentist)
    out["minbehandler"] = _safe(errors, "minbehandler",
                                lambda: {"organisation": (api(sess, H_BEHANDLERE, "/api/v1/minbehandler") or {}).get("organisation")})
    out["referrals"] = _safe(errors, "referrals",
                             lambda: _flatten_items((api(sess, H_HENV, "/api/v1/referrals") or {}).get("referrals")))
    out["prescription_dispensings"] = _safe(
        errors, "prescription_dispensings",
        lambda: _flatten_items((api(sess, H_MED, "/api/v1/prescriptionDispensings") or {}).get("prescriptionDispensings")))

    def cave():
        items = (api(sess, H_TL, "/api/v2/cave") or {}).get("cave") or []
        return {f"{it.get('dato', '')}|{str(it.get('beskrivelse', ''))[:40]}": it for it in items if isinstance(it, dict)}
    out["cave"] = _safe(errors, "cave", cave)
    out["organdonation"] = _safe(errors, "organdonation",
                                 lambda: {"status": api(sess, H_ORGAN, "/api/v1/registerOrganDonation")})
    out["consent"] = _safe(errors, "consent",
                           lambda: {"consent": api(sess, H_CONSENT, "/api/v1/consent/userconsent")})
    return out


def fetch_config(sess):
    """App-level config/feature flags (not per person)."""
    out = {}
    out["featureflags"] = api(sess, H_CORE, "/api/v2/featureflags/2") or {}
    out["forceupdate"] = api(sess, H_CORE, "/api/v1/forceupdate",
                             {"deviceType": "2", "currentVersion": APP_VERSION}) or {}
    promo = api(sess, H_CORE, "/api/v1/promotions") or []
    out["promotions"] = {str(it.get("id") or i): it for i, it in enumerate(promo) if isinstance(it, dict)}
    news = api(sess, H_CORE, "/api/v1/news")
    out["news"] = {str(it.get("newsId") or i): it
                   for i, it in enumerate((news.get("result") if isinstance(news, dict) else None) or [])
                   if isinstance(it, dict)}
    return out


# --------------------------------------------------------------------------
# list endpoints and flatteners
# --------------------------------------------------------------------------

def fetch_timeline(sess, scope):
    """Fetch all pages of /api/v5/timeline for a scope (or unscoped when scope=None)."""
    pages = []
    nxt = None
    seen = set()
    for _ in range(200):
        params = {}
        if scope:
            params["scope"] = scope
        if nxt:
            params["nextDateEntry"] = nxt
        j = need_dict(api(sess, H_TL, "/api/v5/timeline", params or None), "timeline")
        pages.append(j)
        nxt = j.get("nextDateEntry")
        if not nxt or nxt in seen:
            break
        seen.add(nxt)
    return pages


def flatten_timeline(pages):
    out = {}
    for j in pages:
        for year in j.get("timeline") or []:
            for grp in year.get("items") or []:
                for it in grp.get("items") or []:
                    key = it.get("id") or f"{it.get('type')}:{it.get('title')}:{grp.get('header')}:{it.get('lastUpdated')}"
                    rec = dict(it)
                    rec["_year"] = year.get("year")
                    rec["_date_header"] = grp.get("header")
                    out[key] = rec
    return out


def flatten_appointments(j):
    out = {}
    for year in j.get("appointments") or []:
        for grp in year.get("items") or []:
            for it in grp.get("items") or []:
                key = it.get("id") or f"{it.get('title')}:{grp.get('header')}:{it.get('subtitle')}"
                rec = dict(it)
                rec["_year"] = year.get("year")
                rec["_date_header"] = grp.get("header")
                out[key] = rec
    return out


def flatten_vaccinations(j):
    out = {}
    for year in j.get("vaccines") or []:
        for it in year.get("items") or []:
            key = str(it.get("id") or f"{it.get('title')}:{year.get('year')}")
            rec = dict(it)
            rec["_year"] = year.get("year")
            out[key] = rec
    return out


DROP_RETRIES = 2
SHORT_RUNS_TO_ACCEPT = 6  # a list this short for ~1 h is a real removal


def need_dict(j, what):
    """A null / list body on HTTP 200 is a failure, not an empty result."""
    if not isinstance(j, dict):
        raise ApiError(f"{what}: unexpected {type(j).__name__} response")
    return j


def next_count(prev, got):
    """Remember the last full size of a list: {"full": n, "short": runs in a row below it}."""
    full, short = (prev or {}).get("full", 0), (prev or {}).get("short", 0)
    if got >= full or short + 1 >= SHORT_RUNS_TO_ACCEPT:
        return {"full": got, "short": 0}
    return {"full": full, "short": short + 1}


def fetch_list(sess, scope, known_count, who):
    """Timeline list; re-fetch (and combine) while shorter than what we already know."""
    pages = fetch_timeline(sess, scope)
    items = flatten_timeline(pages)
    for attempt in range(1, DROP_RETRIES + 1):
        if len(items) >= known_count:
            break
        log("DROP", who, f"{scope or 'timeline'}: got {len(items)} of {known_count}, "
            f"retry {attempt}/{DROP_RETRIES}")
        time.sleep(3 * attempt)
        try:
            pages = fetch_timeline(sess, scope)
        except ApiError as e:
            log("ERROR", who, f"{scope or 'timeline'} retry failed: {e}")
            continue
        items.update(flatten_timeline(pages))
    if len(items) < known_count:
        fields = [{k: v for k, v in p.items() if k != "timeline"} for p in pages]
        log("DROP", who, f"{scope or 'timeline'}: still {len(items)} of {known_count}; "
            f"response fields {json.dumps(fields, ensure_ascii=False)[:600]}")
    return items


# --------------------------------------------------------------------------
# per-person fetch
# --------------------------------------------------------------------------

def _detail_jobs(sess, sections):
    """Build (cache_key, signature, fetch_fn) jobs for all detail documents."""
    jobs = []
    for lid, it in sections["labs"].items():
        if it.get("subtype") == "Biochemistry":
            jobs.append((f"biochem:{lid}", str(it.get("lastUpdated")),
                         lambda lid=lid: api(sess, H_TL, "/api/v1/biochemistry", {"id": lid})))
        elif it.get("subtype") == "Microbiology":
            jobs.append((f"microbil:{lid}", str(it.get("lastUpdated")),
                         lambda lid=lid: api(sess, H_TL, "/api/v1/microbiology", {"id": lid})))
        elif it.get("subtype") == "Pathology":
            jobs.append((f"path:{lid}", str(it.get("lastUpdated")),
                         lambda lid=lid: api(sess, H_TL, "/api/v1/pathology", {"id": lid})))
    for rid, it in sections["radiology"].items():
        jobs.append((f"rad:{rid}", str(it.get("lastUpdated")),
                     lambda rid=rid: api(sess, H_TL, "/api/v1/billedbeskrivelse/undersoegelse", {"id": rid})))
    for jid, it in sections["journals"].items():
        jobs.append((f"ejournal:{jid}", str(it.get("lastUpdated")),
                     lambda jid=jid: api(sess, H_TL, "/api/v3/ejournal", {"id": jid})))
        # note list is small and cheap: always refetch
        jobs.append((f"ejnotes:{jid}", None,
                     lambda jid=jid: api(sess, H_TL, "/api/v3/ejournal/notes", {"journalid": jid})))
    return jobs


def _run_jobs(jobs, cache, workers, full, sess, seq0, errors):
    """Run jobs in a thread pool; skip cached (sig unchanged), collect errors."""
    sig_by_key = {j[0]: j[1] for j in jobs}

    def run_job(job):
        key, sig, fn = job
        if sess.get("_taken_over"):  # don't send the rest of the queue into a dead session
            raise SessionTakenOver("session taken over during fetch")
        if sess.get("_refreshed_seq", 0) != seq0:  # don't run the rest of the queue as the owner
            raise RetryNeeded("session refreshed during fetch")
        old = cache.get(key)
        if not full and sig is not None and old is not None and old.get("sig") == sig:
            return key, old.get("data"), False, None
        try:
            data = fn()
            if not data:  # never cache or overwrite good data with an empty body
                raise ApiError("empty response")
            return key, data, True, None
        except (LoginRequired, RetryNeeded):
            raise
        except ApiError as e:
            errors.append((key, str(e)[:120]))
            return key, None, False, str(e)

    results = {}
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for key, data, fetched, err in ex.map(run_job, jobs):
            if sess.get("_refreshed_seq", 0) != seq0:
                raise RetryNeeded("session refreshed during fetch")
            if err is not None:
                continue
            results[key] = data
            if fetched:
                cache[key] = {"sig": sig_by_key.get(key), "data": data}
    return results


def fetch_person(sess, user_id, display_name, cache, workers, full=False, counts=None):
    """Fetch everything for one person (session must be switched to user_id first)."""
    sess["_in_person"] = True  # api() then stops at the first session refresh
    try:
        return _fetch_person(sess, user_id, display_name, cache, workers, full, counts)
    finally:
        sess.pop("_in_person", None)


def _fetch_person(sess, user_id, display_name, cache, workers, full, counts):
    seq0 = sess.get("_refreshed_seq", 0)
    errors = []
    sections = {}
    sections["appointments"] = flatten_appointments(need_dict(
        api(sess, H_APPT, "/api/v2/appointments", {"isPast": "false"}), "appointments"))
    med = need_dict(api(sess, H_MED, "/api/v2/medicinecard", {"isComplete": "false"}), "medicinecard")
    sections["medicine"] = {str(it.get("id") or i): it for i, it in enumerate(med.get("items") or [])}
    sections["medicine_meta"] = {
        "version": med.get("medicineCardVersion"),
        "hospitalized": med.get("hospitalized"),
        "drugAdmin": med.get("drugAdmin"),
        "invalid": med.get("medicinecardInvalid"),
    }
    sections["vaccinations"] = flatten_vaccinations(need_dict(
        api(sess, H_VACC, "/api/v1/vaccinations/effectuated"), "vaccinations"))
    for scope, key in (("LabResult", "labs"), ("Ejournal", "journals"),
                       ("Radiology", "radiology"), (None, "timeline_all")):
        prev = (counts or {}).get(key)
        sections[key] = fetch_list(sess, scope, (prev or {}).get("full", 0), display_name)
        sections.setdefault("_counts", {})[key] = next_count(prev, len(sections[key]))

    # ---- detail documents (cached by id + signature) ----
    jobs = _detail_jobs(sess, sections)
    results = _run_jobs(jobs, cache, workers, full, sess, seq0, errors)

    # second stage: note texts for every note in the (fresh) note lists
    note_jobs = []
    for jid in sections["journals"]:
        notes = (results.get(f"ejnotes:{jid}") or {}).get("notaterEpikriserList") or []
        for n in notes:
            nid = n.get("noegle")
            if not nid:
                continue
            note_jobs.append((f"note:{jid}:{nid}", str(n.get("dato")),
                              lambda jid=jid, nid=nid: api(sess, H_TL, "/api/v1/ejournal/note",
                                                           {"journalid": jid, "noteid": nid})))
    results.update(_run_jobs(note_jobs, cache, workers, full, sess, seq0, errors))

    sections["biochemistry"] = {k.split(":", 1)[1]: v for k, v in results.items() if k.startswith("biochem:")}
    sections["microbiology"] = {k.split(":", 1)[1]: v for k, v in results.items() if k.startswith("microbil:")}
    sections["pathology"] = {k.split(":", 1)[1]: v for k, v in results.items() if k.startswith("path:")}
    sections["radiology_details"] = {k.split(":", 1)[1]: v for k, v in results.items() if k.startswith("rad:")}
    sections["journal_details"] = {k.split(":", 1)[1]: v for k, v in results.items() if k.startswith("ejournal:")}
    # the API returns the note list in non-deterministic order -> sort it, or every run shows fake changes
    jn = {}
    for k, v in results.items():
        if not k.startswith("ejnotes:"):
            continue
        if isinstance(v, dict) and isinstance(v.get("notaterEpikriserList"), list):
            v = dict(v)
            v["notaterEpikriserList"] = sorted(
                v["notaterEpikriserList"],
                key=lambda n: (str(n.get("dato") or ""), str(n.get("noegle") or "")),
                reverse=True)
        jn[k.split(":", 1)[1]] = v
    sections["journal_notes"] = jn
    sections["journal_note_texts"] = {"%s:%s" % (k.split(":")[1], k.split(":", 2)[2]): v
                                      for k, v in results.items() if k.startswith("note:")}
    sections.update(fetch_extra(sess, errors))

    # Positive check that this is still the right person's data: a refresh selects the
    # owner again, and records must never be saved under someone else's name.
    selected = ((get_userinfo(sess) or {}).get("selectedUser") or {}).get("id")
    if sess.get("_refreshed_seq", 0) != seq0 or selected != user_id:
        raise RetryNeeded("session no longer on this person after fetch")

    # a journal gets new ids on every update: drop cached versions that no longer exist
    if len(sections["journals"]) >= sections["_counts"]["journals"]["full"]:
        for k in [k for k in cache if k.split(":")[0] in ("ejournal", "ejnotes", "note")
                  and k.split(":")[1] not in sections["journals"]]:
            del cache[k]

    sections["_denied"] = sorted(label[7:] for label, _ in errors if label.startswith("denied:"))
    for label, err in errors:
        if not label.startswith("denied:"):  # cli logs those once, when the set changes
            log("ERROR", display_name, f"fetch {label[:60]}: {err}")
    return sections
