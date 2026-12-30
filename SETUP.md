# Min Sundhed monitor — setup guide

## 1. Requirements

- macOS or Linux, Python 3.9+ (stdlib only, no pip installs).
- Min Sundhed app on the phone logged in with MitID.
- A capture proxy on the phone that exports `.chlz` files (the proxy tool you already use).
- Optional: `osascript` for macOS desktop notifications.

## 2. Folder layout

```
sundhed_monitor.py       CLI entrypoint
minsundhed/              implementation package
  config.py              hosts, constants, diff sections
  errors.py              LoginRequired / ApiError / RetryNeeded
  captures.py            .chlz parser (creds + refresh token + people)
  auth.py                session.json, token refresh, HTTP client
  api.py                 endpoint wrappers + per-person fetch
  diff.py                snapshot diff and report rendering
  people.py              --who resolution and slugs
  alerts.py              ntfy / webhook / macOS / alerts.jsonl
  state.py               monitor/ state, cache, snapshots, reports
  cli.py                 argparse and monitor loop
*.chlz*                  captures (gitignored, sensitive)
monitor/                 runtime state (gitignored, sensitive, 0700)
  session.json           Api-Key, Session-Guid, ss-pid, refresh token (0600)
  people.json            live logged-in user + power-of-attorney delegates
  state/<slug>.json      latest normalized snapshot per person
  state/_config.json     latest featureflags/forceupdate/promotions/news
  cache/<slug>.json      detail documents keyed by item id + lastUpdated
  snapshots/<slug>/*.json  full history, kept forever
  reports/changes-<ts>.md  full reports, kept forever
  alerts.jsonl           every alert sent
```

## 3. First login (and whenever the refresh token dies)

The API session is `Api-Key` + `Session-Guid` header + `ss-pid` cookie; the app
session idles out after **15 minutes** (`appSessionTimeoutMinutes`). On 401/403 the
script automatically calls `POST mobilloginservice.app.sundhed.dk/api/v4/session`
with the saved `refreshToken` and retries — so normally nothing to do.

The refresh token comes from a capture of `POST /api/v4/session`. Only when the
refresh token itself is invalidated (new MitID login, long idle, security logout):

1. Open Min Sundhed on the phone, log in with MitID.
2. Open one screen through the capture proxy and export the `.chlz` file into
   `~/sundhed/` (or `monitor/captures/`), or pass `--capture-file /path/file.chlz`.
3. `python3 sundhed_monitor.py login`
   → re-reads newest capture, refreshes if needed, prints logged-in user + delegates.
4. `python3 sundhed_monitor.py --who alice,bob`

Env overrides: `SUNDHED_SESSION_GUID`, `SUNDHED_SS_PID`, `SUNDHED_API_KEY`,
`SUNDHED_REFRESH_TOKEN`.

## 4. Running

```sh
python3 sundhed_monitor.py                      # everyone + config, alerts on new items
python3 sundhed_monitor.py --who alice,bob       # subset
python3 sundhed_monitor.py --who alice,bob --interval 1800   # poll every 30 min
python3 sundhed_monitor.py --full               # ignore detail cache, refetch all
python3 sundhed_monitor.py --summary-only       # no field-level diff lines
```

Cron (recommended for always-on):

```
*/30 * * * * cd ~/sundhed && /usr/bin/python3 sundhed_monitor.py --alert >> monitor/cron.log 2>&1
```

## 5. Alerts

- **ntfy.sh**: set your topic via `--ntfy TOPIC`, `SUNDHED_NTFY_TOPIC`, or
  `monitor/alert_config.json` (`{"ntfy_topic": "..."}`). Disable with `--ntfy none`.
  The topic is a shared secret — do not commit it.
  Test: `python3 sundhed_monitor.py --test-alert`.
  Topic is public/unlisted — anyone with the name can read messages.
- **macOS notification**: `--alert` (or `--notify`).
- **Slack-style webhook**: `--webhook URL` or `SUNDHED_ALERT_WEBHOOK` (POST `{"text": ...}`).
- **Log**: every alert appended to `monitor/alerts.jsonl`.
- Default: alert only on **NEW** items; add `--notify-changes` to include changed items.

## 6. What is monitored

Per person (logged-in user + power-of-attorney delegates):
appointments (`isPast=false`), medicine card + meta, vaccinations, timeline
(`LabResult`, `Ejournal`, `Radiology`, unscoped; all pages), with detail documents:
biochemistry (`/api/v1/biochemistry`), microbiology (`/api/v1/microbiology`),
pathology (`/api/v1/pathology`), radiology descriptions
(`/api/v1/billedbeskrivelse/undersoegelse`), journal meta (`/api/v3/ejournal`),
note lists (`/api/v3/ejournal/notes`) and note texts (`/api/v1/ejournal/note`).

App config (not per person): `/api/v2/featureflags/2`, `/api/v1/forceupdate`,
`/api/v1/promotions`, `/api/v1/news`.

## 7. Troubleshooting

- `LOGIN REQUIRED` / `LOGIN FAILED` → follow section 3 (new capture + `login`).
- `500` on a detail item → auto-retried once; persistent failure is logged and skipped.
- Session refreshed mid-fetch → script re-reads live people IDs, re-switches and retries.
- Journal timestamps: timeline `lastUpdated` is UTC (`Z`), journal/note `dato` is local
  (+01/+02); journal entry shows last update, not start.
- User ids change every login — never hardcode ids; `login`/`who` always calls
  `/api/v3/userinfo` + `/api/v4/user/delegations/fuldmagt`.
