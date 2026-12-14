"""Strict AP location alias backup. This module does not authorize or write."""
import json
import re

from .portable_settings_backup import MAX_BACKUP_BYTES

MAX_AP_ALIASES_PER_USER = 300
_ERROR = "Invalid AP alias backup"
_REFERENCE = re.compile(r"[a-f0-9]{64}")
_ALIAS = re.compile(r"[A-Za-z0-9가-힣ㄱ-ㅎㅏ-ㅣ][A-Za-z0-9가-힣ㄱ-ㅎㅏ-ㅣ _-]{0,59}")
_PRIVATE = re.compile(r"password|passwd|passphrase|secret|credential|token|apikey|비밀번호|인증정보|인증키|토큰")


def alias_label(value, *, allow_clear=False):
    if type(value) is not str or len(value) > 64 or not all(ch.isprintable() for ch in value):
        raise ValueError(_ERROR)
    label = value.strip()
    if allow_clear and value == "":
        return ""
    if _ALIAS.fullmatch(label) is None or _PRIVATE.search(re.sub(r"[ _-]", "", label.casefold())):
        raise ValueError(_ERROR)
    return label


def _fields(value):
    if type(value) is not dict or len(value) > MAX_AP_ALIASES_PER_USER:
        raise ValueError(_ERROR)
    for key, label in value.items():
        if type(key) is not str or not _REFERENCE.fullmatch(key) or alias_label(label) != label:
            raise ValueError(_ERROR)
    return dict(value)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(_ERROR)
        result[key] = value
    return result


def _unsupported(_):
    raise ValueError(_ERROR)


def decode_alias_backup(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_BACKUP_BYTES:
        raise ValueError(_ERROR)
    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                         parse_constant=_unsupported, parse_float=_unsupported)
    except (ValueError, RecursionError):
        raise ValueError(_ERROR) from None
    if (type(doc) is not dict or doc.keys() != {"version","aliases"}
            or type(doc["version"]) is not int or doc["version"] != 1):
        raise ValueError(_ERROR)
    return _fields(doc["aliases"])


def encode_alias_backup(aliases):
    raw = json.dumps({"version":1,"aliases":_fields(aliases)}, ensure_ascii=False,
                     sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_BACKUP_BYTES:
        raise ValueError(_ERROR)
    return raw
