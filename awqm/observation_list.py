"""Bounded in-memory filters and stable pages for the operator's current observation."""
import base64
from dataclasses import dataclass
import re
import unicodedata

_MAC = re.compile(r"(?:[0-9a-f]{12}|(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}|(?:[0-9a-f]{4}\.){2}[0-9a-f]{4})", re.I)


_INITIALS = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
_LEADING_JAMO = str.maketrans({0x1100 + idx: letter for idx, letter in enumerate(_INITIALS)})


def _name_key(text):
    return unicodedata.normalize("NFC", text.casefold()).replace("-", "").translate(_LEADING_JAMO)


@dataclass(frozen=True)
class APNameTerms:
    keys: frozenset[str]
    initials: tuple[str, ...]
    single_key: str
    bulk: bool

    def matches(self, name):
        if not name:
            return False
        key = _name_key(name)
        if key in self.keys or self.single_key and self.single_key in key:
            return True
        if not self.initials:
            return False
        # Each Hangul leading consonant has 21 vowels and 28 final-consonant forms.
        initials = "".join(_INITIALS[(ord(char) - 0xAC00) // 588] if "가" <= char <= "힣" else char
                           for char in key)
        return any(term in initials for term in self.initials)


def mac_key(text):
    if isinstance(text, str) and _MAC.fullmatch(text):
        return re.sub("[-:.]", "", text).lower()
    return None


def ap_search_terms(query):
    """A comma denotes pasted exact names or MACs. A single term retains free-text search."""
    if not isinstance(query, str) or len(query) > 1280 or any(ord(c) < 32 or ord(c) == 127 for c in query):
        raise ValueError("invalid observation search")
    terms = [text.strip().casefold() for text in query.split(",") if text.strip()]
    if len(terms) > 20 or any(len(text) > 128 for text in terms):
        raise ValueError("invalid observation search")
    macs = frozenset(key for text in terms if (key := mac_key(text)))
    keys = frozenset(key for text in terms if (key := _name_key(text)))
    initials = tuple(key for key in keys if all(char in _INITIALS for char in key))
    bulk = len(terms) > 1
    single = next(iter(keys)) if len(keys) == 1 and not bulk and not macs else ""
    return APNameTerms(keys, initials, single, bulk), macs


def matches_ap(terms, macs, names, physical, bssids=()):
    return (any(terms.matches(name) for name in names)
            or bool(macs and (mac_key((physical or "").partition(":")[2]) in macs
                              or any(mac_key(bssid) in macs for bssid in bssids))))


def observed_page(rows, ids, page, size, encoded_order=""):
    """Apply the requested order only to currently visible and authorized query results."""
    start = (page - 1) * size
    ranked = list(range(start, min(start + size, len(rows))))
    if not encoded_order:
        return ranked, False
    if (not isinstance(encoded_order, str) or len(encoded_order) > (size * 16 * 4 + 2) // 3
            or not re.fullmatch(r"[a-zA-Z0-9_-]+", encoded_order)):
        raise ValueError("invalid observed page")
    try:
        raw = base64.b64decode(encoded_order + "=" * (-len(encoded_order) % 4), altchars=b"-_", validate=True)
    except ValueError:
        raise ValueError("invalid observed page") from None
    if len(raw) % 16:
        raise ValueError("invalid observed page")
    wanted = [raw[i:i + 16].hex() for i in range(0, len(raw), 16)]
    if len(set(wanted)) != len(wanted):
        raise ValueError("invalid observed page")
    positions = {ident: i for i, ident in enumerate(ids)}
    kept = [positions[ident] for ident in wanted if ident in positions]
    retained = set(kept)
    selected = (kept + [i for i in ranked if i not in retained])[:len(ranked)]
    return selected, selected != ranked
