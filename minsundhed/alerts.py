"""Alert channels: ntfy.sh, Slack-style webhook, macOS notification, alerts.jsonl log."""
import json
import os
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from .config import BASE_DIR, DEFAULT_NTFY_TOPIC, NTFY_SERVER
from .state import log, write_text_atomic


def load_alert_config(base=None):
    """Local, untracked alert settings: monitor/alert_config.json."""
    p = Path(base or BASE_DIR) / "monitor" / "alert_config.json"
    try:
        return json.loads(p.read_text())
    except FileNotFoundError:
        return {}
    except Exception as e:
        log("ERROR", "alert", f"alert_config.json unreadable: {e}")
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


def _post(req, what):
    for attempt in range(1, 4):
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                r.read()
            return True
        except Exception as e:
            log("ERROR", "alert", f"{what} attempt {attempt}/3: {type(e).__name__}: {getattr(e, 'code', '')}")
            if attempt < 3:
                time.sleep(2 * attempt)
    return False


def send_webhook(url, text):
    try:
        body = json.dumps({"text": text}).encode()
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        return _post(req, "webhook")
    except Exception as e:
        log("ERROR", "alert", f"webhook: {type(e).__name__}")
        return False


def send_ntfy(topic, title, message, priority="default", tags=None):
    if not topic or str(topic).lower() in ("none", "off", "0"):
        return False
    url = f"{NTFY_SERVER.rstrip('/')}/{urllib.parse.quote(str(topic).strip('/'))}"
    headers = {"Title": title.encode("utf-8").decode("latin-1", "replace"),
               "Priority": priority, "Content-Type": "text/plain; charset=utf-8"}
    if tags:
        headers["Tags"] = tags
    data = message.encode("utf-8")
    if len(data) > 4000:  # ntfy turns bodies over 4096 bytes into an attachment
        data = (data[:3900].decode("utf-8", "ignore") + "\n... (see monitor/alerts.jsonl)").encode("utf-8")
    try:
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        return _post(req, "ntfy")
    except Exception as e:
        log("ERROR", "alert", f"ntfy: {type(e).__name__}")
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


# list entry, timeline entry and detail document of one record share its id
SAME_RECORD_SECTIONS = {"labs", "biochemistry", "microbiology", "pathology", "radiology",
                        "radiology_details", "journals", "journal_details", "journal_notes",
                        "timeline_all"}


def _outbox(mon):
    return Path(mon) / "outbox.json"


def _pending(mon):
    try:
        return json.loads(_outbox(mon).read_text())
    except FileNotFoundError:
        return []
    except Exception as e:
        log("ERROR", "alert", f"outbox.json unreadable: {e}")
        return []


def queue_alerts(mon, new_items, changed_items, args):
    """Persist items BEFORE state is saved, so an aborted run or failed send can't lose them."""
    items = list(new_items)
    if not getattr(args, "new_only", False):
        items += list(changed_items)
    if not items:
        return
    record = {"at": datetime.now().astimezone().isoformat(timespec="seconds"), "items": items}
    try:
        p = Path(mon) / "alerts.jsonl"
        with open(p, "a") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        os.chmod(p, 0o600)
    except Exception as e:
        log("ERROR", "alert", f"could not write alerts.jsonl: {e}")
    write_text_atomic(_outbox(mon), json.dumps(_pending(mon) + items, ensure_ascii=False))


def flush_alerts(mon, args, base=None):
    """Send everything queued. Kept for the next run if every configured channel fails."""
    items = _pending(mon)
    if not items:
        return 0
    # one lab result shows up in labs, timeline and detail sections: alert it once
    unique = {}
    for it in items:
        key = it["key"] if it["section"] in SAME_RECORD_SECTIONS else (it["section"], it["key"])
        unique.setdefault((it["slug"], key), it)
    items = list(unique.values())
    by_person, lines, text = build_alert_lines(items)

    if getattr(args, "alert", False) or getattr(args, "notify", False):
        notify_macos(text, text[:200])

    topic, webhook = resolve_alert_choices(args, base)
    sent = []
    if webhook:
        sent.append(send_webhook(webhook, "\n".join(lines)))
    if topic and str(topic).lower() not in ("none", "off", "0"):
        sent.append(send_ntfy(topic, "Min Sundhed: new items", "Min Sundhed: " + "\n".join(lines),
                              priority="high", tags="bell"))
    if sent and not any(sent):
        log("ERROR", "alert", f"{len(items)} item(s) not delivered, will retry next run")
        return 0
    if not sent:
        log("UNCERTAIN", "alert", "no channel configured; items are only in alerts.jsonl")
    _outbox(mon).unlink(missing_ok=True)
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
