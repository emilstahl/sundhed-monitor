"""Min Sundhed endpoint wrappers and the per-person fetch pipeline."""
from concurrent.futures import ThreadPoolExecutor

from .auth import api
from .config import (APP_VERSION, H_APPT, H_CORE, H_LOGIN, H_MED, H_TL, H_VACC)
from .errors import ApiError, LoginRequired, RetryNeeded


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


def fetch_config(sess):
    """App-level config/feature flags (not per person)."""
    out = {}
    out["featureflags"] = api(sess, H_CORE, "/api/v2/featureflags/2") or {}
    out["forceupdate"] = api(sess, H_CORE, "/api/v1/forceupdate",
                             {"deviceType": "2", "currentVersion": APP_VERSION}) or {}
    promo = api(sess, H_CORE, "/api/v1/promotions") or []
    out["promotions"] = {str(it.get("id") or i): it for i, it in enumerate(promo) if isinstance(it, dict)}
    news = api(sess, H_CORE, "/api/v1/news") or {}
    out["news"] = {str(it.get("newsId") or i): it
                   for i, it in enumerate(news.get("result") or []) if isinstance(it, dict)}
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
        j = api(sess, H_TL, "/api/v5/timeline", params or None)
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
        old = cache.get(key)
        if not full and sig is not None and old is not None and old.get("sig") == sig:
            return key, old.get("data"), False, None
        try:
            return key, fn(), True, None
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


def fetch_person(sess, user_id, display_name, cache, workers, full=False):
    """Fetch everything for one person (session must be switched to user_id first)."""
    seq0 = sess.get("_refreshed_seq", 0)
    errors = []
    sections = {}
    sections["appointments"] = flatten_appointments(
        api(sess, H_APPT, "/api/v2/appointments", {"isPast": "false"}))
    med = api(sess, H_MED, "/api/v2/medicinecard", {"isComplete": "false"})
    sections["medicine"] = {str(it.get("id") or i): it for i, it in enumerate(med.get("items") or [])}
    sections["medicine_meta"] = {
        "version": med.get("medicineCardVersion"),
        "hospitalized": med.get("hospitalized"),
        "drugAdmin": med.get("drugAdmin"),
        "invalid": med.get("medicinecardInvalid"),
    }
    sections["vaccinations"] = flatten_vaccinations(
        api(sess, H_VACC, "/api/v1/vaccinations/effectuated"))
    for scope, key in (("LabResult", "labs"), ("Ejournal", "journals"),
                       ("Radiology", "radiology"), (None, "timeline_all")):
        sections[key] = flatten_timeline(fetch_timeline(sess, scope))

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
    if errors:
        print(f"  ({len(errors)} detail fetch error(s), skipped: {errors[0][0][:40]})")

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
    return sections
