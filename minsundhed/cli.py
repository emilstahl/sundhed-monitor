"""Command line entrypoint and the monitor loop."""
import argparse
import fcntl
import json
import sys
import time
from datetime import datetime
from pathlib import Path

from .alerts import (flush_alerts, queue_alerts, resolve_alert_choices, send_ntfy,
                     send_test_alert, send_webhook)
from .autreg import extract_caregivers, health_persons_section, resolve_name
from .api import (fetch_config, fetch_person, live_people, switch_user)
from .auth import build_session, refresh_session, save_session, yield_minutes
from .config import BASE_DIR, CONFIG_SECTIONS, SECTIONS
from .diff import (compute_diff, drop_unresolved_journals, entity_label,
                   keep_history, rekey_journals, render_diff)
from .errors import ApiError, LoginRequired, RetryNeeded, SessionTakenOver
from .people import resolve_people, slugify
from .state import (ensure_monitor_dirs, load_cache, load_config_state,
                    load_state, monitor_dir, persist_people, save_cache,
                    save_config_state, save_report, save_snapshot, save_state,
                    log, write_text_atomic, _read_json)


# --------------------------------------------------------------------------
# login / who
# --------------------------------------------------------------------------

def print_login_help(base):
    print(
        "\nHow to refresh the login:\n"
        f"  1. Open the Min Sundhed app on the phone and log in with MitID.\n"
        f"  2. Open one screen through Charles Proxy and save/export the .chlz dump into {base}\n"
        f"     (or pass --capture-file /path/file.chlz).\n"
        f"  3. Run: python3 {Path(sys.argv[0]).name} login\n"
        f"  4. Then run the monitor again.\n")


def cmd_login(args):
    base = Path(args.base_dir) if args.base_dir else BASE_DIR
    try:
        sess, _people, _logged = build_session(base, args.capture_file)
    except LoginRequired as e:
        print(f"LOGIN FAILED: {e}")
        return 2
    sess["last_ok"] = 0  # asked for by hand: refresh even if the phone app holds the session
    try:
        logged_in, people, delegates = live_people(sess)
    except LoginRequired as e:
        print(f"LOGIN FAILED (session rejected): {e}")
        print_login_help(base)
        return 2
    except ApiError as e:
        print(f"API error: {e}")
        return 1
    persist_people(base, logged_in, people)

    print("Session OK.")
    print(f"Logged in as: {logged_in.get('name') if logged_in else '?'} "
          f"({logged_in.get('id') if logged_in else '?'})")
    print("Persons with power of attorney:")
    for it in delegates:
        print(f"  - {((it.get('personName') or {}).get('full'))}  id={it.get('id')}  "
              f"slug={slugify((it.get('personName') or {}).get('full'))}")
    print(f"Session guid: {sess.get('session_guid')}  source={sess.get('source')}  "
          f"captured_at={sess.get('captured_at')}")
    print(f"Refresh token saved: {'yes (auto-refresh on expiry)' if sess.get('refresh_token') else 'no'}"
          f"  captured_at={sess.get('refresh_captured_at')}")
    print(f"Idle timeout: {sess.get('app_session_timeout_minutes', 15)} min")
    return 0


def cmd_who(args):
    base = Path(args.base_dir) if args.base_dir else BASE_DIR
    try:
        sess, people, logged_in = build_session(base, args.capture_file)
    except LoginRequired as e:
        print(f"LOGIN REQUIRED: {e}")
        print_login_help(base)
        return 2
    sess["last_ok"] = 0  # asked for by hand: refresh even if the phone app holds the session
    try:
        logged_in, people, _delegates = live_people(sess)
    except LoginRequired as e:
        print(f"LOGIN REQUIRED: {e}")
        print_login_help(base)
        return 2
    persist_people(base, logged_in, people)
    print(f"logged_in: {logged_in}")
    for k, v in people.items():
        print(f"  {slugify(v):10} {v}  id={k}")
    return 0


def cmd_status(args):
    """Show local state: monitored people, last snapshot time, counts, alerts."""
    base = Path(args.base_dir) if args.base_dir else BASE_DIR
    mon = monitor_dir(base)
    state_dir = mon / "state"
    print(f"base: {base}")
    print(f"monitor dir: {mon} ({'exists' if mon.exists() else 'missing'})")
    if (mon / "session.json").exists():
        try:
            sess = json.loads((mon / "session.json").read_text())
            print(f"session: guid={str(sess.get('session_guid'))[:8]}.. "
                  f"captured_at={sess.get('captured_at')} refresh_token={'yes' if sess.get('refresh_token') else 'no'}")
        except Exception:
            print("session: unreadable")
    else:
        print("session: none (run login)")
    cfg = mon / "alert_config.json"
    if cfg.exists():
        try:
            ac = json.loads(cfg.read_text())
            print(f"alerts: ntfy_topic={'set' if ac.get('ntfy_topic') else 'not set'} "
                  f"webhook={'set' if ac.get('webhook') else 'not set'}")
        except Exception:
            print("alerts: unreadable")
    else:
        print("alerts: no monitor/alert_config.json (env/CLI flags only)")
    if state_dir.exists():
        for p in sorted(state_dir.glob("*.json")):
            if p.name.startswith("_"):
                continue
            try:
                st = json.loads(p.read_text())
                secs = st.get("sections") or {}
                counts = {k: len(v) for k, v in secs.items() if v}
                print(f"person {st.get('person', {}).get('name', p.stem)} ({p.stem}): "
                      f"captured_at={st.get('captured_at')} "
                      + ", ".join(f"{k}={n}" for k, n in counts.items()))
            except Exception:
                print(f"person {p.stem}: unreadable state")
        cfg_state = state_dir / "_config.json"
        if cfg_state.exists():
            try:
                cs = json.loads(cfg_state.read_text())
                ff = (cs.get("sections") or {}).get("featureflags") or {}
                print(f"config: captured_at={cs.get('captured_at')} featureflags={ff}")
            except Exception:
                pass
    reports = sorted((mon / "reports").glob("changes-*.md")) if (mon / "reports").exists() else []
    alerts = mon / "alerts.jsonl"
    n_alerts = sum(1 for _ in alerts.open()) if alerts.exists() else 0
    print(f"reports: {len(reports)}" + (f" (latest {reports[-1].name})" if reports else ""))
    print(f"alerts logged: {n_alerts}")
    return 0


def cmd_autreg(args):
    """Look up healthcare persons from notes in local state against AutReg."""
    import time as _time
    base = Path(args.base_dir) if args.base_dir else BASE_DIR
    mon = monitor_dir(base)
    state_dir = mon / "state"
    cache_file = mon / "cache" / "_autreg.json"
    cache = {}
    if cache_file.exists():
        try:
            cache = json.loads(cache_file.read_text())
        except Exception:
            cache = {}
    since = args.since or ""
    for p in sorted(state_dir.glob("*.json")):
        if p.name.startswith("_"):
            continue
        try:
            st = json.loads(p.read_text())
        except Exception:
            continue
        secs = dict(st.get("sections") or {})
        if since:
            secs["journal_note_texts"] = {k: v for k, v in (secs.get("journal_note_texts") or {}).items()
                                          if (v.get("dato") or "") >= since}
            secs["radiology_details"] = {k: v for k, v in (secs.get("radiology_details") or {}).items()
                                         if (((v.get("undersoegelse") or {}).get("undersoegelseDato") or "") >= since)}
        cg = extract_caregivers(secs)
        if not cg:
            continue
        print(f"\n## {st.get('person', {}).get('name') or p.stem}"
              + (f" (since {since})" if since else "") + f": {len(cg)} names")
        for name, info in sorted(cg.items()):
            r = resolve_name(name, cache)
            ms = "; ".join(f"{m['name']} | {m['profession']} | {m['status']} [{m['match']}]"
                           for m in r.get("matches") or [])
            print(f"  {name} [{','.join(info['titles']) or '-'}] -> "
                  f"{'LOOKUP FAILED' if r.get('error') else 'FOUND' if r.get('found') else 'NOT FOUND'}"
                  f"{' (stale)' if r.get('stale') else ''} {ms}")
            _time.sleep(0.05)
    try:
        write_text_atomic(cache_file, json.dumps(cache, ensure_ascii=False))
    except Exception as e:
        log("ERROR", "autreg", f"could not save cache: {e}")
    return 0


# --------------------------------------------------------------------------
# monitor
# --------------------------------------------------------------------------

def _refresh_people(sess, base, slug, name, owner_id):
    """After a session refresh/reset: get fresh people ids and re-locate the person by slug.

    api() already refreshes the session on 401/403, so first just re-read userinfo/fuldmagt
    (ids are per-login). Only if that session is still invalid refresh explicitly once.
    """
    try:
        logged_in, people, _delegates = live_people(sess)
    except LoginRequired:
        refresh_session(sess, base)
        logged_in, people, _delegates = live_people(sess)
    persist_people(base, logged_in, people)
    owner_id = (logged_in or {}).get("id") or owner_id
    matches = [(k, v) for k, v in people.items() if slugify(v) == slug]
    if not matches:
        raise ApiError(f"person {name} vanished after session refresh "
                       f"(list had: {', '.join(map(str, people.values())) or 'nobody'})")
    return matches[0][0], matches[0][1], logged_in, people, owner_id


def _fetch_one(args, sess, base, slug, uid, name, cache, people, owner_id, counts):
    """Switch to the person and fetch all sections, retrying on session refresh/reset."""
    actual_name = name
    last_err = None
    for attempt in range(3):
        try:
            sw = switch_user(sess, uid, people)
            su = sw.get("selectedUser") or {}
            actual_name = (su.get("name") or {}).get("full") or name
            if attempt == 0 and not getattr(args, "quiet", False):
                print(f"[{slug}] fetching as {actual_name} ...")
            sections = fetch_person(sess, uid, actual_name, cache, args.workers, full=args.full, counts=counts)
            return sections, actual_name, uid, name, owner_id
        except (RetryNeeded, LoginRequired) as e:
            last_err = f"session reset {attempt + 1}x: {e}"
            try:
                log("ERROR", slug, f"{last_err}; retrying")
                uid, name, _logged_in, fresh, owner_id = _refresh_people(sess, base, slug, name, owner_id)
                people.clear()  # in place: the caller's next person needs the new ids too
                people.update(fresh)
            except ApiError as e2:  # e.g. person vanished: skip them, not the whole run
                last_err = e2
                break
        except ApiError as e:
            last_err = e
            break
    log("UNCERTAIN", slug, f"not checked this run: {last_err}")
    return None, actual_name, uid, name, owner_id


def _monitor_once(args, base, mon):
    base = Path(base)
    mon = Path(mon)
    ensure_monitor_dirs(base)
    sess, _people, _logged = build_session(base, args.capture_file)
    try:
        return _monitor_run(args, base, mon, sess)
    finally:
        save_session(base, sess)  # keeps last_ok: it tells a takeover from an idle timeout


def _monitor_run(args, base, mon, sess):
    # live userinfo + fuldmagt: valid session (auto-refreshed if expired) and fresh ids
    logged_in, people, _delegates = live_people(sess)
    persist_people(base, logged_in, people)
    targets = resolve_people(args.who, people, logged_in, base, sess)
    if not targets:
        raise SystemExit("No people to monitor")
    owner_id = (logged_in or {}).get("id")

    def say(*a, **k):
        if not getattr(args, "quiet", False):
            print(*a, **k)

    now = datetime.now().astimezone()
    ts = now.strftime("%Y%m%d-%H%M%S")
    report_lines = [f"# Min Sundhed monitor - {now.isoformat(timespec='seconds')}",
                    f"Logged in: {logged_in.get('name') if logged_in else '?'}", ""]
    all_changes = 0
    baseline = False
    new_items = []
    changed_items = []
    skipped = []

    for uid, name in targets:
        slug = slugify(name)
        # ids change with every login: a refresh for an earlier person made this one stale
        uid = next((k for k, v in people.items() if slugify(v) == slug), uid)
        cache = load_cache(mon, slug)
        prev = load_state(mon, slug)

        sections, actual_name, uid, name, owner_id = _fetch_one(
            args, sess, base, slug, uid, name, cache, people, owner_id,
            (prev or {}).get("counts")
            or {k: {"full": len(v)} for k, v in ((prev or {}).get("sections") or {}).items()
                if k in ("labs", "journals", "radiology", "timeline_all")})
        if sections is None:
            skipped.append(slug)
            continue

        save_cache(mon, slug, cache)
        counts_now = sections.pop("_counts", {})
        denied = sections.pop("_denied", [])
        old = (prev or {}).get("sections") or {}
        if prev is not None and denied != prev.get("denied", []):
            log("UNCERTAIN", slug, f"no access to: {', '.join(denied) or 'nothing, all accessible again'}")
        rekey_journals(old, sections)
        for sec, val in list(sections.items()):
            if isinstance(val, dict) and "_error" in val:
                log("UNCERTAIN", slug, f"{sec} unavailable, keeping previous data")
                sections[sec] = old.get(sec) or {}
        # a list that suddenly comes back empty is more often a bad response than a real change
        empty_runs = {}
        for sec in FLAPPING_SECTIONS:
            if old.get(sec) and not sections.get(sec) and sec not in denied:
                n = (prev.get("empty_runs") or {}).get(sec, 0) + 1
                if n < EMPTY_RUNS_TO_ACCEPT:
                    log("UNCERTAIN", slug, f"{sec} came back empty ({n}/{EMPTY_RUNS_TO_ACCEPT}), keeping previous data")
                    sections[sec] = old[sec]
                    empty_runs[sec] = n
        if prev is not None:
            n = drop_unresolved_journals(old, sections)
            if n:
                log("UNCERTAIN", slug, f"{n} new journal(s) without detail, retrying next run")
            keep_history(old, sections)
        try:
            # merged: a failed AutReg lookup must not drop (and later re-alert) a name
            sections["health_persons"] = {**(old.get("health_persons") or {}),
                                          **health_persons_section(sections, mon)}
        except Exception as e:
            log("ERROR", slug, f"health_persons enrichment: {e}")
            sections["health_persons"] = old.get("health_persons") or {}
        cur = {
            "person": {"id": uid, "name": actual_name, "slug": slug},
            "captured_at": now.isoformat(timespec="seconds"),
            "sections": sections,
            "counts": counts_now,
            "denied": denied,
            "empty_runs": empty_runs,
        }
        diff = compute_diff(old, sections) if prev is not None else {}
        if prev is None or diff:  # unchanged runs would only fill the disk
            save_snapshot(mon, slug, ts, cur)
        first_new, first_changed = len(new_items), len(changed_items)

        counts = {sec: len(sections.get(sec) or {}) for sec, _ in SECTIONS}
        if prev is None:
            baseline = True
            line = (f"[{slug}] baseline saved: " +
                    ", ".join(f"{sec}={n}" for sec, n in counts.items() if n))
            say(line)
            report_lines.append(line)
        else:
            for sec, d in diff.items():
                for k in d["added"]:
                    new_items.append({"who": actual_name, "slug": slug, "section": sec, "key": k,
                                      "label": entity_label(sec, k, d["new"][k])})
                # health_persons counters change with every note: only new names matter
                for k in ([] if sec == "health_persons" else d["changed"]):
                    changed_items.append({"who": actual_name, "slug": slug, "section": sec, "key": k,
                                          "label": entity_label(sec, k, d["new"][k])})
            lines, n = render_diff(actual_name, now.strftime("%Y-%m-%d %H:%M:%S"),
                                   prev.get("captured_at", "?"), diff,
                                   summary_only=args.summary_only)
            for ln in lines:
                say(ln)
            report_lines.extend(lines)
            all_changes += n
        queue_alerts(mon, new_items[first_new:], changed_items[first_changed:], args)
        save_state(mon, slug, cur)
        report_lines.append("")

    # ---- app-level config / feature flags (not per person) ----
    prev_cfg = load_config_state(mon)
    try:
        cfg = fetch_config(sess)
        cur_cfg = {"captured_at": now.isoformat(timespec="seconds"), "sections": cfg}
        first_new, first_changed = len(new_items), len(changed_items)
        if prev_cfg is None:
            baseline = True
            line = ("[config] baseline saved: featureflags=" +
                    ", ".join(f"{k}={v}" for k, v in (cfg.get("featureflags") or {}).items()) +
                    f" forceupdate={cfg.get('forceupdate')} promotions={len(cfg.get('promotions') or {})}"
                    f" news={len(cfg.get('news') or {})}")
            say(line)
            report_lines.append(line)
        else:
            cdiff = compute_diff(prev_cfg.get("sections") or {}, cfg, CONFIG_SECTIONS)
            for sec, d in cdiff.items():
                for k in d["added"]:
                    new_items.append({"who": "config", "slug": "config", "section": sec, "key": k,
                                      "label": entity_label(sec, k, d["new"][k])})
                for k in d["changed"]:
                    changed_items.append({"who": "config", "slug": "config", "section": sec, "key": k,
                                          "label": entity_label(sec, k, d["new"][k])})
            clines, cn = render_diff("config", now.strftime("%Y-%m-%d %H:%M:%S"),
                                     prev_cfg.get("captured_at", "?"), cdiff,
                                     summary_only=args.summary_only, sections_spec=CONFIG_SECTIONS)
            for ln in clines:
                say(ln)
            report_lines.extend(clines)
            all_changes += cn
        queue_alerts(mon, new_items[first_new:], changed_items[first_changed:], args)
        save_config_state(mon, cur_cfg)
    except LoginRequired:
        raise
    except ApiError as e:
        log("ERROR", "config", str(e))

    # switch back to the owner so the session is left as it was
    if owner_id:
        for _ in range(2):
            try:
                switch_user(sess, owner_id, people)
                break
            except LoginRequired:
                # session died/refreshed: owner id is per-login, refresh + look it up again
                try:
                    refresh_session(sess, base)
                    logged_in2, people, _delegates = live_people(sess)
                    persist_people(base, logged_in2, people)
                    owner_id = (logged_in2 or {}).get("id") or owner_id
                except LoginRequired:
                    break
            except Exception as e:
                log("ERROR", "run", f"could not switch back to the owner: {e}")
                break

    if all_changes or baseline:  # a report per unchanged run is only clutter
        report_file = save_report(mon, ts, report_lines)
        say(f"\nReport: {report_file}")
    return 1 if skipped else 0


# non-history lists where "suddenly empty" gets a few runs of doubt before it is believed
FLAPPING_SECTIONS = ("appointments", "medicine", "referrals", "prescription_dispensings", "cave")
EMPTY_RUNS_TO_ACCEPT = 3
OUTAGE_AFTER = 3  # failed runs in a row, ~30 min with the 10 min cron


def track_outage(args, base, mon, error):
    """One alert after OUTAGE_AFTER failed runs in a row, one on recovery."""
    path = Path(mon) / "failures.json"
    try:
        st = json.loads(path.read_text())
    except Exception:
        st = {"count": 0, "alerted": False}
    if not error and not st["count"] and not st["alerted"]:
        return
    st["count"] = st["count"] + 1 if error else 0
    msg = None
    if error and st["count"] >= OUTAGE_AFTER and not st["alerted"]:
        msg = f"Min Sundhed monitor is failing ({st['count']} runs in a row): {error[:300]}"
    elif not error and st["alerted"]:
        msg = "Min Sundhed monitor recovered"
    if msg:
        topic, webhook = resolve_alert_choices(args, base)
        sent = [send_ntfy(topic, "Min Sundhed: monitor status", msg, priority="high")] if topic else []
        if webhook:
            sent.append(send_webhook(webhook, msg))
        if any(sent):  # otherwise try again next run
            st["alerted"] = bool(error)
    write_text_atomic(path, json.dumps(st))


def cmd_monitor(args):
    base = Path(args.base_dir) if args.base_dir else BASE_DIR
    mon = monitor_dir(base)
    ensure_monitor_dirs(base)
    # own lock file: cron's flock(1) already holds monitor/.lock for this very process
    lock = open(mon / ".run.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("another monitor run is in progress; not starting a second one")
        return 0
    with lock:
        return _monitor_loop(args, base, mon)


PAUSES_BEFORE_ALERT = 4  # takeovers in a row before it counts as a failing monitor


def _one_run(args, base, mon):
    pause_file = Path(mon) / "pause.json"
    pause = _read_json(pause_file, {}) or {}
    if pause.get("until", 0) > time.time():
        return 0  # the phone app has the session: stay away, say nothing
    error = None
    try:
        rc = _monitor_once(args, base, mon)
        pause_file.unlink(missing_ok=True)
        if rc:
            error = "one or more people could not be checked"
    except SessionTakenOver as e:
        rc = 0
        streak = pause.get("streak", 0) + 1
        minutes = yield_minutes()
        write_text_atomic(pause_file, json.dumps({"until": time.time() + minutes * 60, "streak": streak}))
        log("UNCERTAIN", "run", f"{e}: probably the phone app. Pausing {minutes:g} min so the app "
            f"is not signed out (takeover {streak} in a row)")
        if streak < PAUSES_BEFORE_ALERT:
            flush_alerts(mon, args, base=base)
            return rc  # neither a success nor a failure for the outage counter
        error = f"session taken over {streak} times in a row, nothing has been checked since"
    except LoginRequired as e:
        error, rc = f"login required: {e}", 2
        log("ERROR", "run", error)
        print_login_help(base)
    except (Exception, SystemExit) as e:
        error, rc = f"{type(e).__name__}: {e}", 1
        log("ERROR", "run", error)
    flush_alerts(mon, args, base=base)  # also after an aborted run
    track_outage(args, base, mon, error)
    return rc


def _monitor_loop(args, base, mon):
    while True:
        rc = _one_run(args, base, mon)
        if not args.interval or args.interval <= 0:
            return rc
        print(f"Sleeping {args.interval}s until next check (Ctrl-C to stop)...")
        try:
            time.sleep(args.interval)
        except KeyboardInterrupt:
            return 0


# --------------------------------------------------------------------------
# argparse entrypoint
# --------------------------------------------------------------------------

def build_parser():
    ap = argparse.ArgumentParser(description="Min Sundhed change monitor")
    ap.add_argument("command", nargs="?", default="monitor",
                    choices=["monitor", "login", "who", "status", "autreg"],
                    help="monitor, login, who, status, autreg (look up note authors in AutReg)")
    ap.add_argument("--who", default="all",
                    help="comma list: all (default, logged-in + delegations), or first names/slugs")
    ap.add_argument("--capture-file", "--capture", dest="capture_file", default=None,
                    help="specific Charles Proxy .chlz dump to read the session from")
    ap.add_argument("--base-dir", default=None, help="folder with .chlz dumps and monitor/ (default: project folder)")
    ap.add_argument("--workers", type=int, default=2, help="parallel detail fetches (default 2)")
    ap.add_argument("--full", action="store_true", help="refetch all detail documents, ignore cache")
    ap.add_argument("--interval", type=int, default=0, help="repeat every N seconds")
    ap.add_argument("--notify", "--alert", dest="alert", action="store_true",
                    help="also macOS notification on new items (alerts.jsonl + ntfy always on)")
    ap.add_argument("--new-only", action="store_true",
                    help="alert only on NEW items (default: NEW + CHANGED items)")
    ap.add_argument("--notify-changes", action="store_true",
                    help="(kept for compatibility; changed items are alerted by default now)")
    ap.add_argument("--webhook", default=None,
                    help="POST Slack-style {\"text\": ...} to this URL on new items (or env SUNDHED_ALERT_WEBHOOK)")
    ap.add_argument("--ntfy", default=None,
                    help="ntfy.sh topic for alerts (env SUNDHED_NTFY_TOPIC, or monitor/alert_config.json; 'none' disables)")
    ap.add_argument("--test-alert", action="store_true", help="send one test alert to configured channels and exit")
    ap.add_argument("--since", default=None, help="autreg command: only notes since YYYY-MM-DD")
    ap.add_argument("--summary-only", action="store_true", help="do not print field-level diffs")
    ap.add_argument("--quiet", action="store_true", help="shh")
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.test_alert:
        mon = (Path(args.base_dir) if args.base_dir else BASE_DIR) / "monitor"
        mon.mkdir(parents=True, exist_ok=True)
        topic, webhook = resolve_alert_choices(args, base=(Path(args.base_dir) if args.base_dir else BASE_DIR))
        ok = send_test_alert(topic, webhook=webhook, macos=args.alert)
        print(f"test alert sent: ntfy={topic} ({'ok' if ok else 'FAILED'})")
        return 0 if ok else 1
    if args.command == "login":
        return cmd_login(args)
    if args.command == "who":
        return cmd_who(args)
    if args.command == "status":
        return cmd_status(args)
    if args.command == "autreg":
        return cmd_autreg(args)
    return cmd_monitor(args)
