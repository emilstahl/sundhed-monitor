#!/usr/bin/env python3
"""Min Sundhed change monitor - CLI entrypoint.

The implementation lives in the `minsundhed` package next to this file:

    minsundhed/config.py     constants, API hosts, diff sections
    minsundhed/errors.py     exception types
    minsundhed/captures.py   Charles Proxy .chlz dump parsing
    minsundhed/auth.py       session storage, token refresh, HTTP client
    minsundhed/api.py        endpoint wrappers + per-person fetch pipeline
    minsundhed/diff.py       snapshot diff / report rendering
    minsundhed/people.py     person resolution / slug helpers
    minsundhed/alerts.py     ntfy / webhook / macOS notifications
    minsundhed/state.py      monitor/ state, cache, snapshots, reports
    minsundhed/cli.py        argparse entrypoint + monitor loop

Quick usage:
    python3 sundhed_monitor.py                 # monitor everyone + config, alert on new items
    python3 sundhed_monitor.py login           # re-read newest capture, verify/refresh session
    python3 sundhed_monitor.py who             # list logged-in user + delegates
    python3 sundhed_monitor.py --who alice,bob
    python3 sundhed_monitor.py --test-alert
See README.md / SETUP.md.
"""
import sys

from minsundhed.cli import main

if __name__ == "__main__":
    sys.exit(main())
