"""String normalization used for matching (addresses, names, phones)."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

STREET_ABBR = {
    "street": "st", "avenue": "ave", "av": "ave", "road": "rd", "boulevard": "blvd",
    "drive": "dr", "lane": "ln", "pike": "pike", "pk": "pike", "court": "ct",
    "place": "pl", "square": "sq", "parkway": "pkwy", "highway": "hwy", "circle": "cir",
    "terrace": "ter", "trail": "trl", "way": "way",
    "north": "n", "south": "s", "east": "e", "west": "w",
    "northwest": "nw", "northeast": "ne", "southwest": "sw", "southeast": "se",
}

NAME_SUBS = [
    (r"&", " and "),
    (r"\brehab\b", "rehabilitation"),
    (r"\bcentre\b", "center"),
    (r"\bhealth care\b", "healthcare"),
    (r"\bthe\b", " "),
]

# Words that carry no identity when comparing facility names.
NAME_STOPWORDS = {
    "bellhaven", "of", "at", "the", "and", "senior", "living", "care", "center",
    "nursing", "rehabilitation", "healthcare", "health", "home", "retirement",
    "community", "communities", "assisted", "memory", "campus", "village",
}


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9& ]", " ", (s or "").lower())).strip()


def street(s: str) -> str:
    return " ".join(STREET_ABBR.get(t, t) for t in _clean(s).split())


def house_number(s: str) -> str:
    m = re.match(r"\s*(\d+)", s or "")
    return m.group(1) if m else ""


def is_po_box(s: str) -> bool:
    return bool(re.match(r"\s*p\.?\s*o\.?\s*box\b", (s or "").lower()))


def name(s: str) -> str:
    out = (s or "").lower()
    for pat, rep in NAME_SUBS:
        out = re.sub(pat, rep, out)
    return _clean(out).replace("&", " ").strip()


def name_tokens(s: str) -> set:
    return {t for t in name(s).split() if t not in NAME_STOPWORDS}


def city(s: str) -> str:
    return _clean(s)


def zip5(s: str) -> str:
    m = re.search(r"\d{5}", s or "")
    return m.group(0) if m else ""


def phone(s: str) -> str:
    return re.sub(r"\D", "", s or "")[-10:]


def similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


# NANP area codes for the states in this dataset (OH, MI, IN, PA, plus CO for the look-alike).
AREA_CODES = {
    "OH": "216 220 234 283 326 330 380 419 436 440 513 567 614 740 937",
    "MI": "231 248 269 313 517 586 616 679 734 810 906 947 989",
    "IN": "219 260 317 463 574 765 812 930",
    "PA": "215 223 267 272 412 445 484 570 582 610 717 724 814 835 878",
    "CO": "303 719 720 970 983",
}
_AC_TO_STATE = {ac: st for st, acs in AREA_CODES.items() for ac in acs.split()}


def area_code_state(s: str) -> str:
    digits = phone(s)
    return _AC_TO_STATE.get(digits[:3], "") if len(digits) == 10 else ""
