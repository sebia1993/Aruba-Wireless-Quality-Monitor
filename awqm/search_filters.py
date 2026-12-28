"""Public diagnostic filters and transient approved AP inventory search metadata."""
from collections import Counter, defaultdict
import re
import unicodedata

_CONTROLLER = re.compile(r"[A-Za-z0-9_.-]{1,64}", re.ASCII)
_CHANNEL_QUERY = re.compile(r"ch\s*([1-9][0-9]{0,2})", re.ASCII)
_KNOWN_BANDS = frozenset(("2.4GHz", "5GHz", "6GHz"))
_BANDS = frozenset(("2.4GHz", "5GHz", "6GHz", "unknown"))


def validate_filters(controller="", band=""):
    if not isinstance(controller, str) or (controller and not _CONTROLLER.fullmatch(controller)):
        raise ValueError("invalid controller filter")
    if not isinstance(band, str) or (band and band not in _BANDS):
        raise ValueError("invalid band filter")


def band_matches(value, band=""):
    if not band:
        return True
    if band == "unknown":
        return not value or value not in _KNOWN_BANDS
    return value == band


def query_channel(query):
    """Recognize an exact ch44-style channel token without exposing extra fields."""
    parsed = _CHANNEL_QUERY.fullmatch(query.strip())
    channel = int(parsed[1]) if parsed else 0
    return channel if 1 <= channel <= 233 else None


_AP_DASHES = str.maketrans("", "", "-‐‑‒–—−")
_CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
_CHO_JAMO = str.maketrans({chr(0x1100+i): ch for i, ch in enumerate(_CHO)})
_AP_WORD = re.compile(r"[a-z0-9가-힣]{2,128}", re.ASCII)


def ap_name_matcher(query):
    """Literal first; smart lookup applies only to an already-visible AP name."""
    term = unicodedata.normalize("NFC", query).strip().casefold()
    plain = term.translate(_AP_DASHES)
    initials = "".join(plain.split()).translate(_CHO_JAMO)
    choseong = len(initials) >= 2 and all(ch in _CHO for ch in initials)
    compact = bool(_AP_WORD.fullmatch(plain)) and query_channel(term) is None

    def match(name):
        if not term or not isinstance(name, str):
            return False
        value = unicodedata.normalize("NFC", name).casefold()
        if term in value:
            return True
        if not (compact or choseong):
            return False
        value = value.translate(_AP_DASHES)
        if compact and plain in value:
            return True
        if choseong:
            projected = "".join(_CHO[(ord(ch)-0xAC00)//588] if "가" <= ch <= "힣" else ch
                                for ch in value if not ch.isspace()).translate(_CHO_JAMO)
            return initials in projected
        return False
    return match


def matches(row, controller="", band=""):
    return (not controller or row["controller"] == controller) and band_matches(row.get("band"), band)


def inventory_search_claims(snapshots, workers, now):
    """Join existing AAC readings only. The view matches these to committed Radio rows."""
    claims = {}
    groups = defaultdict(set)
    for controller, snap in snapshots.items():
        worker = workers.get(controller)
        approval = getattr(worker, "field_approval", None)
        if (snap is None or not approval or worker.session is None or worker.schedule.paused
                or snap.field_connection != f"{worker.instance_id}:{worker.generation}"
                or snap.field_tag != approval.tag or snap.inventory_at is None or snap.anchor_at is None
                or not snap.field_until):
            continue
        radio_age = 360 if snap.field_profile == "safe" else 90
        times = (snap.observed_at, snap.inventory_at, snap.anchor_at)
        until = min(snap.field_until, snap.observed_at+radio_age+1, snap.inventory_at+661, snap.anchor_at+151)
        if min(times) < approval.approved_at or max(times) > now or now >= until:
            continue
        inventory = defaultdict(list)
        for ap in snap.inventory:
            inventory[(ap["name"], ap["ip"])].append(ap)
            if ap.get("group"):
                groups[ap["mac"]].add(ap["group"])
        owners = Counter((ap["name"], ap["ip"]) for ap in snap.active if "A" in ap["roles"])
        for radio in snap.radios:
            pair = (radio["name"], radio["ip"])
            candidates = inventory.get(pair, ())
            if not radio["service"] or owners[pair] != 1 or len(candidates) != 1:
                continue
            ap = candidates[0]
            group = ap.get("group")
            if not group or group in ("-", "N/A") or group != radio.get("group"):
                group = None
            key = (controller, ap["mac"], radio["name"], radio["band"], radio["channel"], snap.observed_at)
            # Duplicate summaries cannot establish a unique Radio.
            claims[key] = None if key in claims else (ap["ip"], group, until, snap.field_tag[:12])
    confirmed = {}
    for key, claim in claims.items():
        if claim is not None:
            addr, group, until, tag = claim
            confirmed[key] = (addr, group if len(groups[key[1]]) == 1 else None, until, tag)
    return confirmed

_MAINTENANCE_ID = re.compile(r"[a-f0-9]{32}", re.ASCII)


def maintenance_ids(value):
    """Validate legacy AP display hints but never exclude APs from a read.

    The opaque maintenance_id itself remains available for existing memo keys.
    This compatibility parameter is unrelated to planned WLC maintenance.
    """
    if not isinstance(value, str) or len(value) > 659:
        raise ValueError("invalid maintenance display scope")
    if not value:
        return frozenset()
    values = value.split(",")
    if len(values) > 20 or any(not _MAINTENANCE_ID.fullmatch(item) for item in values):
        raise ValueError("invalid maintenance display scope")
    return frozenset()


def maintenance_id(view, physical):
    return view.token("maintenance-ap\0" + physical) if physical is not None else None
