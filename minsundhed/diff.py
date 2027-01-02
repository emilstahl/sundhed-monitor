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
    """Human label for a diff entity, used in reports and alerts."""
    if isinstance(item, dict):
        parts = []
        date = item.get("_date_header")
        if date:
            parts.append(str(date))
        t = (item.get("title") or item.get("overskrift")
             or (item.get("undersoegelse") or {}).get("undersoegelseNavn")
             or (item.get("organisation") or {}).get("navn")
             or item.get("beskrivelse")
             or item.get("fullName"))
        # detail documents without a title: derive one from their content
        if not t and isinstance(item.get("info"), dict):
            ts = (item.get("info") or {}).get("proevetagningstidspunkt")
            if ts:
                parts.append(str(ts)[:16].replace("T", " "))
            if "resultater" in item:  # biochemistry
                names = [a.get("analysetype", {}).get("titel") for grp in item.get("resultater", [])
                         for a in grp.get("analyseResultater", [])]
                names = [n for n in names if n]
                if names:
                    t = ", ".join(names[:3]) + (f" (+{len(names)-3})" if len(names) > 3 else "")
            elif "resultat" in item:  # microbiology
                unders = [u.get("navn") for u in ((item.get("resultat") or {}).get("undersoegelser") or [])]
                unders = [u for u in unders if u]
                if unders:
                    t = ", ".join(unders[:2])
        if not t and "sygehusNavn" in item:  # ejournal detail
            t = " | ".join(x for x in (item.get("sygehusNavn"), item.get("afdelingNavn"),
                                       item.get("diagnoseNavn")) if x) or None
        if not t and isinstance(item.get("notaterEpikriserList"), list):  # note list
            n = len(item["notaterEpikriserList"])
            t = f"{n} note(s)"
        if t:
            parts.append(str(t))
        sub = item.get("subtitle") or item.get("dato")
        if sub and str(sub) != str(t):
            parts.append(str(sub))
        if parts:
            return " | ".join(p[:100] for p in parts) or str(key)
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


# medical history: entries don't get deleted, but the API intermittently returns partial lists
HISTORY_SECTIONS = ("vaccinations", "labs", "biochemistry", "microbiology", "pathology",
                    "journals", "journal_details", "journal_notes", "journal_note_texts",
                    "radiology", "radiology_details", "timeline_all")


def keep_history(prev_sections, cur_sections):
    """Carry forward seen history entries, so a reappearing one isn't alerted as new."""
    # ponytail: never forgets (replaced ids pile up); expire by last-seen if state gets large
    for sec in HISTORY_SECTIONS:
        cur_sections[sec] = {**(prev_sections.get(sec) or {}), **(cur_sections.get(sec) or {})}


def _journal_ids(sections):
    """Map per-version journal ids to a stable hospital|department|start key."""
    ids = {}
    for jid, d in (sections.get("journal_details") or {}).items():
        if isinstance(d, dict) and d.get("datoFra"):
            ids[d.get("id") or jid] = f"{d.get('sygehusNavn')}|{d.get('afdelingNavn')}|{d['datoFra']}"
    # already re-keyed entries remember their latest real id (covers a failed detail fetch)
    for key, rec in (sections.get("journals") or {}).items():
        if rec.get("id") and rec["id"] != key:
            ids[rec["id"]] = key
    return ids


def rekey_journals(prev_sections, cur_sections):
    """The API issues new journal AND note ids on every journal update: re-key both runs."""
    ids = {**_journal_ids(prev_sections), **_journal_ids(cur_sections)}
    for sections in (prev_sections, cur_sections):
        note_ids = {}  # "jid:noteid" -> stable note key
        texts = sections.get("journal_note_texts") or {}
        seen = {}
        for old, n in sorted(texts.items(), key=lambda kv: canon({**kv[1], "noegle": None})):
            jid = old.split(":", 1)[0]
            if jid not in ids:
                continue
            key = f"{ids[jid]}:{n.get('dato')}|{n.get('notatType')}|{n.get('overskrift')}"
            seen[jid, key] = seen.get((jid, key), 0) + 1
            if seen[jid, key] > 1:
                key += f"#{seen[jid, key]}"
            note_ids[old] = key
        if texts:
            sections["journal_note_texts"] = {
                note_ids.get(k, k): ({**v, "noegle": note_ids[k]} if k in note_ids else v)
                for k, v in texts.items()}

        for jid, v in (sections.get("journal_notes") or {}).items():
            if jid in ids and isinstance(v, dict) and isinstance(v.get("notaterEpikriserList"), list):
                notes = [{**n, "noegle": f"{n.get('dato')}|{n.get('notatType')}|{n.get('overskrift')}"}
                         for n in v["notaterEpikriserList"]]
                v["notaterEpikriserList"] = sorted(notes, key=lambda n: n["noegle"], reverse=True)

        for sec in ("journals", "journal_details", "journal_notes", "timeline_all"):
            items = sections.get(sec)
            if not items:
                continue
            # oldest first, so the latest version of a journal wins
            ordered = sorted(items.items(), key=lambda kv: str(
                kv[1].get("datoOpdateret") or kv[1].get("lastUpdated") or ""))
            sections[sec] = {ids.get(k, k): v for k, v in ordered}


def drop_unresolved_journals(prev_sections, cur_sections):
    """A new journal id whose detail fetch failed can't be matched yet: leave it for next run."""
    known = prev_sections.get("journals") or {}
    bad = [k for k in cur_sections.get("journals") or {}
           if "|" not in k and k not in known and k not in (cur_sections.get("journal_details") or {})]
    for sec in ("journals", "journal_notes", "timeline_all", "journal_note_texts"):
        items = cur_sections.get(sec) or {}
        for k in [k for k in items if k.split(":", 1)[0] in bad]:
            del items[k]
    return len(bad)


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
