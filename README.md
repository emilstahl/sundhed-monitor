# Min Sundhed monitor

Change monitor for the Danish Min Sundhed app API (`*.app.sundhed.dk`), built from
Charles Proxy dumps (`.chlz`). Fetches what the app fetches, for the logged-in
user and every person with a power of attorney (delegation), stores normalized
snapshots and reports/alters on what changed. Python stdlib only.

> Health data is personal. Captures, `monitor/` state and session tokens are
> gitignored and never leave the machine. The GitHub repo holds code only.

## Quick start

```sh
python3 sundhed_monitor.py login       # read newest Charles .chlz dump, verify/refresh session
python3 sundhed_monitor.py who         # list logged-in user + delegates
python3 sundhed_monitor.py             # fetch all people + config, diff, alert on new items
python3 sundhed_monitor.py --who alice,bob
python3 sundhed_monitor.py status      # local state: people, snapshots, counts, alerts
python3 sundhed_monitor.py --test-alert
python3 -m unittest discover -s tests -v   # unit tests
```

Configuration (what to fill in: `monitor/alert_config.json` ntfy topic / webhook, or
env vars): see [SETUP.md § Configuration](SETUP.md#4-configuration--what-to-fill-in).
Full guide (captures, MitID re-login, cron, ntfy/webhook, troubleshooting): [SETUP.md](SETUP.md).

## Features

- Switches user per person (`POST /api/v5/user/switch/<id>`) and switches back.
- Fetches appointments, medicine card, vaccinations, timeline scopes
  (`LabResult`/`Ejournal`/`Radiology`/all, paginated) and detail documents
  (biochemistry, microbiology, pathology, radiology descriptions, journal meta,
  note lists, note texts). Details cached by `lastUpdated`; `--full` overrides.
- Extra features from the Android APK: dentist, own GP (`minbehandler`),
  referrals, prescription dispensings, CAVE/allergies, organ donation, consent.
- Healthcare persons from journal notes/radiology (`behandlerNavn`, `registreretAf`,
  `svarLaege`) resolved against AutReg (autregweb.stps.dk) into a monitored
  `health_persons` section; `python3 sundhed_monitor.py autreg --since YYYY-MM-DD`.
- Fetches app config: feature flags, force-update, promotions, news.
- Auto-refresh of the 15-minute session via the captured refresh token; on
  session reset mid-run re-reads live IDs, re-switches and retries.
- Diff per section: NEW / REMOVED / CHANGED with field-level diffs; a report
  in `monitor/reports/` and a snapshot in `monitor/snapshots/` per run with changes.
- Alerts on NEW + CHANGED items: ntfy.sh, optional macOS notification, Slack-style webhook,
  and `monitor/alerts.jsonl`.

## Runtime files and log lines

Everything lives in `monitor/` (never committed):

- `state/<person>.json` is the last known data per person, `snapshots/` a copy per
  run that had changes, `reports/` one report per run that had changes.
- `outbox.json` holds alerts that are not delivered yet; they are sent again on the
  next run. `alerts.jsonl` is the permanent record of every alert.
- `failures.json` counts failed runs in a row: one alert after 3, one on recovery.
- `cron.log` gets timestamped lines even with `--quiet`:
  - `DROP`: a list came back shorter than known (retried, known entries are kept).
  - `ERROR`: a request, refresh or delivery failed (with the retry count).
  - `UNCERTAIN`: something could not be checked this run and previous data was kept,
    or the set of endpoints a person has no access to changed.

Sharing the login with the phone app: the account has one live session, and every
refresh ends the previous one. When the monitor finds its session dead too soon for the
15-minute idle timeout, the app has taken it, so the monitor does not refresh but pauses
for 30 minutes (`monitor/pause.json`, `SUNDHED_YIELD_MINUTES`, `0` = never yield).
Nothing is checked during a pause. `login` and `who` always refresh.

Safeguards: a person's data is only saved after the service confirms that person is
still the selected user; a session that dies more than 4 times in one run stops the
run (usually the phone app is logged in at the same time); history entries are never
dropped because one response was short.

## Security notes

- This repo is public and holds **code only**. Session tokens, medical data,
  captures and alert settings are never committed (`.gitignore`: `*.chlz*`, `monitor/`).
- Runtime files are local and locked down: `monitor/` and subfolders `0700`,
  `session.json` / `alert_config.json` / state / snapshots / reports / `alerts.jsonl`
  `0600`; `.chlz` dumps are tightened to `0600` when read.
- App client constants (`DEFAULT_API_KEY`, `LOGIN_SVC_API_KEY`) are the public
  `Api-Key` headers baked into the Min Sundhed iOS app, not user secrets. Your
  own credentials live only in `monitor/session.json` or env vars.
- Your ntfy topic in `monitor/alert_config.json` is a shared secret (anyone with
  the name can subscribe). Keep it local, rotate if leaked.
- Reports/state contain personal health data — keep the folder local/encrypted;
  never paste them into issues or commits.
- `osascript` notifications pass text as argv (no shell/interpolation).

## Project layout

```
sundhed_monitor.py   CLI entrypoint (calls minsundhed.cli:main)
minsundhed/
  config.py          hosts, constants, section definitions
  errors.py          LoginRequired / ApiError / RetryNeeded
  captures.py        Charles Proxy .chlz parsing (creds, refresh token, people)
  auth.py            session.json, refresh flow, HTTP client
  api.py             endpoint wrappers + fetch_person pipeline
  diff.py            canonical JSON diff and report rendering
  people.py          --who resolution and slugs
  alerts.py          ntfy / webhook / macOS / alerts.jsonl
  state.py           monitor/ layout and state/cache IO
  cli.py             argparse commands and monitor loop
SETUP.md             setup, login, config values, cron, alerts, troubleshooting
tests/               stdlib unittest suite (slugify, diff, alerts config, state)
alert_config.example.json  template for monitor/alert_config.json (copy locally)
```
