"""Monitor folder layout and state/cache/report IO."""
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path


def write_text_atomic(path, text, mode=0o600):
    """Write file via tmp + os.replace so a crash never leaves a half-written JSON."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def log(kind, who, detail):
    """Timestamped DROP / ERROR / UNCERTAIN line; printed even with --quiet (cron.log)."""
    print(f"{datetime.now().astimezone().isoformat(timespec='seconds')} {kind} [{who}] {detail}", flush=True)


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


def _read_state(path):
    """None only if there is no file: a corrupt one must not become a silent new baseline."""
    return json.loads(path.read_text()) if path.exists() else None


def load_state(mon, slug):
    return _read_state(Path(mon) / "state" / f"{slug}.json")


def save_state(mon, slug, obj):
    write_text_atomic(Path(mon) / "state" / f"{slug}.json", json.dumps(obj, ensure_ascii=False))


def load_cache(mon, slug):
    return _read_json(Path(mon) / "cache" / f"{slug}.json", {}) or {}


def save_cache(mon, slug, cache):
    write_text_atomic(Path(mon) / "cache" / f"{slug}.json", json.dumps(cache, ensure_ascii=False))


def save_snapshot(mon, slug, ts, obj):
    snap_dir = Path(mon) / "snapshots" / slug
    snap_dir.mkdir(parents=True, exist_ok=True)
    _chmod(snap_dir, 0o700)
    write_text_atomic(snap_dir / f"{ts}.json", json.dumps(obj, ensure_ascii=False))


def load_config_state(mon):
    return _read_state(Path(mon) / "state" / "_config.json")


def save_config_state(mon, obj):
    write_text_atomic(Path(mon) / "state" / "_config.json", json.dumps(obj, ensure_ascii=False))


def save_report(mon, ts, lines):
    p = Path(mon) / "reports" / f"changes-{ts}.md"
    write_text_atomic(p, "\n".join(lines) + "\n")
    return p


def persist_people(base, logged_in, people):
    mon = monitor_dir(base)
    mon.mkdir(parents=True, exist_ok=True)
    write_text_atomic(mon / "people.json",
                      json.dumps({"logged_in": logged_in, "people": people}, ensure_ascii=False, indent=2))
