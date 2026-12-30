"""Snapshot comparison and report rendering."""
import json

from .config import SECTIONS


def canon(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False)


def short(v, n=160):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, sort_keys=True)
    s = s.replace("\r", "").replace("\n", "\\n")
    return s if len(s) <= n else s[:n] + "…"


def deep_diff(a, b, path="", out=None, limit=25):
    if out is None:
        out = []
    if len(out) >= limit:
        return out
    if type(a) is not type(b):
        out.append(f"{path or '.'}: {short(a)} -> {short(b)}")
        return out
    if isinstance(a, dict):
        for k in sorted(set(a) | set(b)):
            if len(out) >= limit:
                break
            if k not in a:
                out.append(f"{path}.{k}: (added) {short(b[k])}")
            elif k not in b:
                out.append(f"{path}.{k}: (removed) {short(a[k])}")
            else:
                deep_diff(a[k], b[k], f"{path}.{k}", out, limit)
    elif isinstance(a, list):
        if len(a) != len(b):
            out.append(f"{path}: list length {len(a)} -> {len(b)}")
        for i in range(min(len(a), len(b))):
            if len(out) >= limit:
                break
            deep_diff(a[i], b[i], f"{path}[{i}]", out, limit)
    else:
        if a != b:
            out.append(f"{path or '.'}: {short(a)} -> {short(b)}")
    return out


def entity_label(section, key, item):
    if isinstance(item, dict):
        parts = []
        date = item.get("_date_header")
        if date:
            parts.append(str(date))
        t = (item.get("title") or item.get("overskrift")
             or (item.get("undersoegelse") or {}).get("undersoegelseNavn")
             or item.get("fullName"))
        if t:
            parts.append(str(t))
        sub = item.get("subtitle") or item.get("dato")
        if sub and str(sub) != str(t):
            parts.append(str(sub))
        if parts:
            return " | ".join(p[:100] for p in parts)
    return str(key)


def compute_diff(prev_sections, cur_sections, sections_spec=None):
    res = {}
    for sec, disp in (sections_spec or SECTIONS):
        a = prev_sections.get(sec) or {}
        b = cur_sections.get(sec) or {}
        added = [k for k in b if k not in a]
        removed = [k for k in a if k not in b]
        changed = [k for k in b if k in a and canon(a[k]) != canon(b[k])]
        if added or removed or changed:
            res[sec] = {"display": disp, "added": added, "removed": removed,
                        "changed": changed, "old": a, "new": b}
    return res


def render_diff(person_name, cur_ts, prev_ts, diff, summary_only=False, sections_spec=None):
    lines = []
    total = sum(len(d["added"]) + len(d["removed"]) + len(d["changed"]) for d in diff.values())
    if total == 0:
        return [f"[{person_name}] no changes since {prev_ts}"], 0
    lines.append(f"[{person_name}] {total} change(s) since {prev_ts} (checked {cur_ts})")
    for sec, disp in (sections_spec or SECTIONS):
        d = diff.get(sec)
        if not d:
            continue
        lines.append(f"  == {disp} ({sec}): +{len(d['added'])} -{len(d['removed'])} ~{len(d['changed'])} ==")
        for k in sorted(d["added"], key=lambda k: entity_label(sec, k, d["new"][k])):
            lines.append(f"    NEW      {entity_label(sec, k, d['new'][k])}  [{k}]")
        for k in sorted(d["removed"], key=lambda k: entity_label(sec, k, d["old"][k])):
            lines.append(f"    REMOVED  {entity_label(sec, k, d['old'][k])}  [{k}]")
        for k in sorted(d["changed"], key=lambda k: entity_label(sec, k, d["new"][k])):
            lines.append(f"    CHANGED  {entity_label(sec, k, d['new'][k])}  [{k}]")
            if not summary_only:
                for ln in deep_diff(d["old"][k], d["new"][k]):
                    lines.append(f"        {ln}")
    return lines, total
