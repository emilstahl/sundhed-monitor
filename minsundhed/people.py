"""Person slug helpers and --who resolution."""
import re
import unicodedata

# Characters that Unicode NFKD does not decompose to ASCII letters
_TRANSLIT = str.maketrans({
    "æ": "ae", "ø": "oe", "å": "aa", "ä": "a", "ö": "o", "ü": "u",
    "ß": "ss", "œ": "oe", "ð": "d", "þ": "th", "ł": "l", "đ": "d",
    "ı": "i", "ñ": "n", "ç": "c", "é": "e", "è": "e", "ê": "e", "ë": "e",
    "á": "a", "à": "a", "â": "a", "ã": "a", "í": "i", "î": "i", "ï": "i",
    "ó": "o", "ô": "o", "õ": "o", "ú": "u", "ù": "u", "û": "u", "ý": "y",
    "ÿ": "y", "š": "s", "ž": "z", "č": "c", "ř": "r", "ě": "e", "ů": "u",
})


def slugify(name):
    """ASCII-safe slug: 'Ane Kirstine Pedersen' -> 'ane-kirstine-pedersen'.

    Handles Unicode: NFKD decomposition + transliteration table for characters
    that don't decompose (æ, ø, å, ß, ð, ł, ...), drops remaining accents,
    replaces any non-alphanumeric run with a single '-'.
    Keeps existing slugs stable (æ->ae, ø->oe, å->aa, ö->o ...).
    """
    s = (name or "").strip().lower().translate(_TRANSLIT)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s or "person"


def resolve_people(who, people, logged_in, base_dir=None, sess=None):
    """Return list of (id, name) for who='all' or comma list of names/ids."""
    all_people = dict(people or {})
    if logged_in and logged_in.get("id"):
        all_people.setdefault(logged_in["id"], logged_in.get("name"))
    all_people = {k: (v or k) for k, v in all_people.items() if k}

    if not who or who.strip().lower() == "all":
        ordered = []
        if logged_in and logged_in.get("id") in all_people:
            ordered.append((logged_in["id"], all_people[logged_in["id"]]))
        for k, v in all_people.items():
            if not ordered or k != ordered[0][0]:
                ordered.append((k, v))
        return ordered

    out = []
    for want in [w.strip() for w in who.split(",") if w.strip()]:
        wl = want.lower()
        match = None
        for k, v in all_people.items():
            if k == want or k.lower() == wl:
                match = (k, v)
                break
            first = (v or "").split(" ")[0].lower()
            if first == wl or slugify(v) == slugify(want) or wl in (v or "").lower():
                match = (k, v)
                break
        if not match:
            avail = ", ".join(f"{slugify(v)} ({v})" for v in all_people.values())
            raise SystemExit(f"Unknown person '{want}'. Known: {avail}")
        out.append(match)
    return out
