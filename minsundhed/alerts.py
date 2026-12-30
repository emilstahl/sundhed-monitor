"""Alert channels: ntfy.sh, Slack-style webhook, macOS notification, alerts.jsonl log."""
import json
import os
import subprocess
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from .config import BASE_DIR, DEFAULT_NTFY_TOPIC, NTFY_SERVER


def load_alert_config(base=None):
    """Local, untracked alert settings: monitor/alert_config.json."""
    p = Path(base or BASE_DIR) / "monitor" / "alert_config.json"
    try:
        return json.loads(p.read_text())
    except Exception:
        return {}


def resolve_alert_choices(args, base=None):
    """Return (ntfy_topic, webhook) honouring flag > env > local config file."""
    cfg = load_alert_config(base)
    topic = getattr(args, "ntfy", None)
    if topic is None:
        topic = os.environ.get("SUNDHED_NTFY_TOPIC") or cfg.get("ntfy_topic") or DEFAULT_NTFY_TOPIC
    webhook = getattr(args, "webhook", None) or os.environ.get("SUNDHED_ALERT_WEBHOOK") or cfg.get("webhook")
    return topic, webhook


def notify_macos(title, message):
    """Desktop notification; values passed as osascript argv, never interpolated."""
    script = ("on run argv\n"
              "  display notification (item 2 of argv) with title (item 1 of argv)\n"
              "end run")
    try:
        subprocess.run(["osascript", "-e", script, str(title)[:100], str(message)[:300]],
                       check=False, timeout=10,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def send_webhook(url, text):
    try:
        body = json.dumps({"text": text}).encode()
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            r.read()
        return True
    except Exception as e:
        print(f"alert webhook failed: {e}")
        return False


def send_ntfy(topic, title, message, priority="default", tags=None):
    if not topic or str(topic).lower() in ("none", "off", "0"):
        return False
    url = f"{NTFY_SERVER.rstrip('/')}/{urllib.parse.quote(str(topic).strip('/'))}"
    headers = {"Title": title.encode("utf-8").decode("latin-1", "replace"),
               "Priority": priority, "Content-Type": "text/plain; charset=utf-8"}
    if tags:
        headers["Tags"] = tags
    try:
        req = urllib.request.Request(url, data=message.encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=15) as r:
            r.read()
        return True
    except Exception as e:
        print(f"ntfy alert failed: {e}")
        return False


def build_alert_lines(items):
    by_person = {}
    for it in items:
        by_person.setdefault(it["who"], []).append(it)
    lines = []
    for who, its in by_person.items():
        lines.append(f"{who}: {len(its)}")
        for it in its[:8]:
            lines.append(f"  - [{it['section']}] {it['label']}")
        if len(its) > 8:
            lines.append(f"  ... +{len(its)-8} more")
    text = "Min Sundhed: " + "; ".join(f"{w} ({len(v)})" for w, v in by_person.items())
    return by_person, lines, text


def fire_alerts(mon, new_items, changes_only_items, args, base=None):
    """Alert on NEW items + CHANGED items (default). --new-only restricts to NEW."""
    items = list(new_items)
    if not getattr(args, "new_only", False):
        items += list(changes_only_items)
    if not items:
        return 0
    by_person, lines, text = build_alert_lines(items)
    short_msg = text if len(text) <= 200 else text[:197] + "..."

    record = {"at": datetime.now().astimezone().isoformat(timespec="seconds"), "items": items}
    try:
        p = Path(mon) / "alerts.jsonl"
        with open(p, "a") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        os.chmod(p, 0o600)
    except Exception:
        pass

    if getattr(args, "alert", False) or getattr(args, "notify", False):
        notify_macos(text, short_msg)

    topic, webhook = resolve_alert_choices(args, base)
    if webhook:
        send_webhook(webhook, "\n".join(lines))
    if topic:
        send_ntfy(topic, "Min Sundhed: new items", "Min Sundhed: " + "\n".join(lines),
                  priority="high", tags="bell")

    print("\nALERT " + text)
    return len(items)


def send_test_alert(topic, webhook=None, macos=False):
    ok = send_ntfy(topic, "Min Sundhed: test alert", "Test alert from sundhed_monitor.py",
                   priority="default", tags="white_check_mark")
    if webhook:
        send_webhook(webhook, "Min Sundhed: test alert")
    if macos:
        notify_macos("Min Sundhed: test alert", "Test alert from sundhed_monitor.py")
    return ok
