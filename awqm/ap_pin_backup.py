"""Strict physical AP pin backup format: no names, device IDs or live grants."""
import json
import re

ROUTE = "/api/settings/ap-pin-backup"
FILENAME = "AWQM-ap-pins.json"
MAX_AP_PINS = 20
_ERROR = "Invalid AP pin backup"
_REF = re.compile(r"[a-f0-9]{64}")


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(_ERROR)
        result[key] = value
    return result


def _checked(refs):
    if (type(refs) not in (list,tuple) or len(refs)>MAX_AP_PINS
            or any(type(ref) is not str or not _REF.fullmatch(ref) for ref in refs)
            or len(set(refs))!=len(refs)):
        raise ValueError(_ERROR)
    return tuple(sorted(refs))


def encode_pin_backup(refs):
    return json.dumps({"version":1,"apPins":_checked(refs)},separators=(",",":")).encode("ascii")


def decode_pin_backup(raw):
    if type(raw) is not bytes or not 0<len(raw)<=4096:
        raise ValueError(_ERROR)
    try:
        doc=json.loads(raw.decode("utf-8"),object_pairs_hook=_unique)
    except (ValueError,RecursionError):
        raise ValueError(_ERROR) from None
    if (type(doc) is not dict or doc.keys()!={"version","apPins"}
            or type(doc["version"]) is not int or doc["version"]!=1):
        raise ValueError(_ERROR)
    return _checked(doc["apPins"])
