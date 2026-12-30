"""Min Sundhed monitor package.

Modules:
    config    constants, API hosts, diff section definitions
    errors    exception types
    captures  Charles Proxy .chlz dump parsing
    auth      session storage, refresh flow and HTTP client
    api       Min Sundhed endpoint wrappers and per-person fetch
    diff      snapshot comparison and report rendering
    people    person resolution / slug helpers
    alerts    macOS / ntfy / webhook alerting
    state     monitor/ folder layout and state/cache IO
    cli       command line entrypoint
"""
