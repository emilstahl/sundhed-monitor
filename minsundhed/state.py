"""Monitor folder layout and state/cache/report IO."""
import json
import os
from pathlib import Path


def monitor_dir(base):
    return Path(base) / "monitor"


def _chmod(path, mode):
    try:
        os.chmod(path, mode)
    except Exception:
        pass


def ensure_monitor_dirs(base):
    mon = monitor_dir(base)
    for sub in ("state", "reports", "cache", "snapshots", "captures"):
        (mon / sub).mkdir(parents=True, exist_ok=True)
        _chmod(mon / sub, 0o700)
    _chmod(mon, 0o700)
    return mon


def _read_json(path, default=None):
    p = Path(path)
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text())
    except Exception:
        return default


def load_state(mon, slug):
    return _read_json(Path(mon) / "state" / f"{slug}.json")


def save_state(mon, slug, obj):
    p = Path(mon) / "state" / f"{slug}.json"
    p.write_text(json.dumps(obj, ensure_ascii=False))
    _chmod(p, 0o600)


def load_cache(mon, slug):
    return _read_json(Path(mon) / "cache" / f"{slug}.json", {}) or {}


def save_cache(mon, slug, cache):
    p = Path(mon) / "cache" / f"{slug}.json"
    p.write_text(json.dumps(cache, ensure_ascii=False))
    try:
        os.chmod(p, 0o600)
    except Exception:
        pass


def save_snapshot(mon, slug, ts, obj):
    snap_dir = Path(mon) / "snapshots" / slug
    snap_dir.mkdir(parents=True, exist_ok=True)
    _chmod(snap_dir, 0o700)
    p = snap_dir / f"{ts}.json"
    p.write_text(json.dumps(obj, ensure_ascii=False))
    _chmod(p, 0o600)


def load_config_state(mon):
    return _read_json(Path(mon) / "state" / "_config.json")


def save_config_state(mon, obj):
    p = Path(mon) / "state" / "_config.json"
    p.write_text(json.dumps(obj, ensure_ascii=False))
    _chmod(p, 0o600)


def save_report(mon, ts, lines):
    p = Path(mon) / "reports" / f"changes-{ts}.md"
    p.write_text("\n".join(lines) + "\n")
    _chmod(p, 0o600)
    return p


def persist_people(base, logged_in, people):
    mon = monitor_dir(base)
    mon.mkdir(parents=True, exist_ok=True)
    p = mon / "people.json"
    p.write_text(json.dumps({"logged_in": logged_in, "people": people}, ensure_ascii=False, indent=2))
    _chmod(p, 0o600)
