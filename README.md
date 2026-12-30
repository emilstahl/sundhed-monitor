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
python3 sundhed_monitor.py --test-alert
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
- Fetches app config: feature flags, force-update, promotions, news.
- Auto-refresh of the 15-minute session via the captured refresh token; on
  session reset mid-run re-reads live IDs, re-switches and retries.
- Diff per section: NEW / REMOVED / CHANGED with field-level diffs; reports kept
  forever in `monitor/reports/`, snapshots in `monitor/snapshots/`.
- Alerts on NEW items: ntfy.sh, optional macOS notification, Slack-style webhook,
  and `monitor/alerts.jsonl`.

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
alert_config.example.json  template for monitor/alert_config.json (copy locally)
```
