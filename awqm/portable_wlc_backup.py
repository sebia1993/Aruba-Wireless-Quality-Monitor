"""Portable WLC link preferences; no credential, I/O, or device reconfiguration."""

from hashlib import sha256
import hmac
import ipaddress
import json
import re

from .portable_settings_backup import MAX_BACKUP_BYTES

_ERROR = "Invalid WLC preferences backup"
_SCOPE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_FINGERPRINT = re.compile(r"SHA256:[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]")
_REFERENCE = re.compile(r"wlc-[a-f0-9]{64}")
_MAX_TARGETS = 200


def wlc_reference(key, scope, address, verified_key_fingerprint):
    """Bind to the caller's verified inventory, not its display name or slot.

    The caller must obtain the server-only key from its local installation and
    prove the address and SSH host key belong to a currently authorized WLC.
    This reference is not authorization or a substitute for runtime rechecking.
    """
    if (type(key) is not bytes or len(key) != 32 or type(scope) is not str
            or not _SCOPE.fullmatch(scope) or type(address) is not str
            or "%" in address or type(verified_key_fingerprint) is not str
            or not _FINGERPRINT.fullmatch(verified_key_fingerprint)):
        raise ValueError(_ERROR)
    try:
        canonical = str(ipaddress.ip_address(address))
    except ValueError:
        raise ValueError(_ERROR) from None
    binding = json.dumps(["awqm-wlc-backup-v1", scope, canonical, verified_key_fingerprint],
                         separators=(",", ":")).encode("ascii")
    return "wlc-" + hmac.new(key, binding, sha256).hexdigest()


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(_ERROR)
        result[key] = value
    return result


def _unsupported(_):
    raise ValueError(_ERROR)


def _records(records, *, allow_missing=False):
    if type(records) is not dict or len(records) > _MAX_TARGETS:
        raise ValueError(_ERROR)
    valid = {}
    for target, fields in records.items():
        if type(target) is not str or not _REFERENCE.fullmatch(target):
            raise ValueError(_ERROR)
        if fields is None and allow_missing:
            valid[target] = None
        elif (type(fields) is dict and fields.keys() == {"wanSlowLink"}
              and type(fields["wanSlowLink"]) is bool):
            valid[target] = dict(fields)
        else:
            raise ValueError(_ERROR)
    return valid


def decode_wlc_backup(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_BACKUP_BYTES:
        raise ValueError(_ERROR)
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                           parse_constant=_unsupported, parse_float=_unsupported)
    except (ValueError, RecursionError):
        raise ValueError(_ERROR) from None
    if (type(value) is not dict or value.keys() != {"version", "wlc"}
            or type(value["version"]) is not int or value["version"] != 1):
        raise ValueError(_ERROR)
    return _records(value["wlc"])


def encode_wlc_backup(records):
    value = {"version": 1, "wlc": _records(records)}
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")


def preview_wlc_backup(current, raw, mode):
    """Produce only a patch; absent or mismatched WLCs are never modified."""
    if mode not in ("merge", "replace"):
        raise ValueError(_ERROR)
    known = _records(current, allow_missing=True)
    proposed = decode_wlc_backup(raw)
    changes = {}
    unavailable = 0
    for reference, spec in proposed.items():
        if reference not in known:
            unavailable += 1
        elif known[reference] != spec and (known[reference] is None or mode == "replace"):
            changes[reference] = spec
    return {"changes": changes, "unavailable": unavailable}
