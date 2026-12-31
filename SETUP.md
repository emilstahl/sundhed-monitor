# Min Sundhed monitor — setup guide

## 1. Requirements

- macOS or Linux, Python 3.9+ (stdlib only, no pip installs).
- Min Sundhed app on the phone logged in with MitID.
- Charles Proxy exports (`.chlz` capture dumps) from the phone.
- Optional: `osascript` for macOS desktop notifications.

## 2. Folder layout

```
sundhed_monitor.py       CLI entrypoint
minsundhed/              implementation package
  config.py              hosts, constants, diff sections
  errors.py              LoginRequired / ApiError / RetryNeeded
  captures.py            Charles Proxy .chlz parser (creds + refresh token + people)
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
2. Open one screen through Charles Proxy and export the `.chlz` dump into
   `~/sundhed/` (or `monitor/captures/`), or pass `--capture-file /path/file.chlz`.
3. `python3 sundhed_monitor.py login`
   → re-reads newest capture, refreshes if needed, prints logged-in user + delegates.
4. `python3 sundhed_monitor.py --who alice,bob`

Env overrides: `SUNDHED_SESSION_GUID`, `SUNDHED_SS_PID`, `SUNDHED_API_KEY`,
`SUNDHED_REFRESH_TOKEN`.

## 4. Configuration — what to fill in

Everything personal lives in **untracked** files (`.gitignore` excludes `*.chlz*`
and `monitor/`). Nothing here needs editing in the code.

### 4.1 Session (filled automatically)

You do not type these by hand — `login` extracts them from the newest `.chlz` dump
and saves `monitor/session.json` (chmod 600):

| Field | Where it comes from |
|---|---|
| `api_key` | `Api-Key` request header in the dump (default app key used if absent) |
| `session_guid` | `Session-Guid` request header in the dump |
| `ss_pid` / `cookie` | `Cookie: ss-pid=...` request header in the dump |
| `refresh_token` | JSON body of `POST /api/v4/session` in the dump |
| `login_api_key` | `Api-Key` from that `/api/v4/session` request |

Optional env overrides if you already have fresh values (skip the dump):
`SUNDHED_SESSION_GUID`, `SUNDHED_SS_PID`, `SUNDHED_API_KEY`, `SUNDHED_REFRESH_TOKEN`.
Precedence: env > newest dump > saved `monitor/session.json`.

### 4.2 Alerts — fill this in

Copy `alert_config.example.json` to `monitor/alert_config.json` (local, untracked) and
set your values:

```json
{
  "ntfy_topic": "your-ntfy-topic-here",
  "webhook": ""
}
```

| Key | Fill in with | Example |
|---|---|---|
| `ntfy_topic` | your ntfy.sh topic name (push target `https://ntfy.sh/<topic>`) | `my-unique-topic-1234` |
| `webhook` | optional Slack-style webhook URL; POSTs `{"text": "..."}` on new items | `https://hooks.slack.com/...` |

Leave `webhook` empty (`""`) if unused. Set `ntfy_topic` to `none` to disable ntfy.
Precedence: CLI flag / env > `monitor/alert_config.json` > nothing:
`--ntfy TOPIC` / `SUNDHED_NTFY_TOPIC`, `--webhook URL` / `SUNDHED_ALERT_WEBHOOK`.
The ntfy topic is a shared secret (anyone who knows the name can subscribe) — never
commit it.

### 4.3 Optional settings

| Setting | Default | How to change |
|---|---|---|
| Which people | `all` = logged-in user + delegates | `--who alice,bob` (first name or slug) |
| Where state/captures live | project folder | `--base-dir DIR` |
| Parallel detail fetches | `2` | `--workers N` |
| Min gap between requests | `0.2` s | `SUNDHED_MIN_INTERVAL` env (pacing/backoff guard) |
| Poll interval | off (one-shot) | `--interval SECONDS` (e.g. `1800`) |
| Refetch all details | off (cached) | `--full` |
| Alert only on new items | off (new + changed alerted) | `--new-only` |
| macOS notification | off | `--alert` / `--notify` |

## 4.4 Running

```sh
python3 sundhed_monitor.py                      # everyone + config, alerts on new items
python3 sundhed_monitor.py --who alice,bob       # subset
python3 sundhed_monitor.py --who alice,bob --interval 1800   # poll every 30 min
python3 sundhed_monitor.py --full               # ignore detail cache, refetch all
python3 sundhed_monitor.py --summary-only       # no field-level diff lines
python3 sundhed_monitor.py --quiet              # only errors/alerts on stdout
python3 sundhed_monitor.py status               # local state + counts + last report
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
- Default: alert on **NEW + CHANGED** items; `--new-only` restricts to NEW items only.

## 6. What is monitored

Per person (logged-in user + power-of-attorney delegates):
appointments (`isPast=false`), medicine card + meta, vaccinations, timeline
(`LabResult`, `Ejournal`, `Radiology`, unscoped; all pages), with detail documents:
biochemistry (`/api/v1/biochemistry`), microbiology (`/api/v1/microbiology`),
pathology (`/api/v1/pathology`), radiology descriptions
(`/api/v1/billedbeskrivelse/undersoegelse`), journal meta (`/api/v3/ejournal`),
note lists (`/api/v3/ejournal/notes`) and note texts (`/api/v1/ejournal/note`).

Extra per-person features (discovered from the Android APK): dentist
(`/api/v1/dentist/dentistSelection`, `/api/v1/dentist/hasRegistered`), own GP
(`/api/v1/minbehandler`), referrals (`/api/v1/referrals`), prescription
dispensings (`/api/v1/prescriptionDispensings`), CAVE/allergies (`/api/v2/cave`),
organ donation (`/api/v1/registerOrganDonation`), consent
(`/api/v1/consent/userconsent`).

App config (not per person): `/api/v2/featureflags/2`, `/api/v1/forceupdate`,
`/api/v1/promotions`, `/api/v1/news`.

Health persons: every run extracts caregiver names from journal notes/radiology
and resolves them against AutReg (autregweb.stps.dk public search, cached 30 days
in `monitor/cache/_autreg.json`); results land in the `health_persons` section.
CLI: `python3 sundhed_monitor.py autreg [--since YYYY-MM-DD]`.


## 7. Troubleshooting

- `LOGIN REQUIRED` / `LOGIN FAILED` → follow section 3 (new capture + `login`).
- `500` / timeout / network error → exponential backoff + jitter (3 attempts), shared cooldown
  while other workers pause; persistent failure is logged and skipped. `429` respects
  `Retry-After`. Requests are paced globally (default 0.2 s gap) to avoid burst-triggered
  500s / security logout. `401`/`403` refresh the session once and retry; a refresh
  mid-fetch triggers re-switch + whole-person retry.
- Session refreshed mid-fetch → script re-reads live people IDs, re-switches and retries.
- Journal timestamps: timeline `lastUpdated` is UTC (`Z`), journal/note `dato` is local
  (+01/+02); journal entry shows last update, not start.
- User ids change every login — never hardcode ids; `login`/`who` always calls
  `/api/v3/userinfo` + `/api/v4/user/delegations/fuldmagt`.
