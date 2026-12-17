"""Bounded v1 offline-analysis package codec. No runtime, database, or network access.

The caller must authorize and project source rows before calling this module.
Plaintext requires explicit opt-out; its digest detects corruption, not authorship.
This byte codec is not a streaming exporter: larger datasets must be rejected.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import stat
import tempfile
from datetime import datetime
from pathlib import Path

MAX_PACKAGE_BYTES = 16 * 1024 * 1024
RAW_RADIO_UNIT = "raw: utilization/interference %, NF dBm"
MAX_ROWS = 200_000
MAGIC = b"AWQMDATA\x00"
FORMAT_VERSION = 1
_PREFIX = MAGIC + bytes([FORMAT_VERSION])
_SALT_BYTES, _NONCE_BYTES, _TAG_BYTES = 16, 12, 16
_DIGEST_BYTES = hashlib.sha256().digest_size
_FIELDS = {
    "wlc": "wlc_id name ip mac role group state",
    "ap_availability": "wlc_id ap_id name ip mac state",
    "radio": "wlc_id ap_id radio band channel utilization interference noise_floor",
    "hourly_quality": "wlc_id ap_id radio band channel window window_end observed valid average maximum coverage grade policy_version",
    "ap_incidents": "wlc_id ap_id event_id ended_at state count",
    "ap_hang": "wlc_id ap_id event_id ended_at state evidence_code",
    "area_quality": "area site building floor ap_count grade policy_version",
    "client_totals": "wlc_id ap_id radio count peak",
    "hourly_client_peaks": "wlc_id ap_id radio window window_end observed valid peak",
}
_INTEGERS = set("channel observed valid count ap_count peak".split())
_NUMERIC = set("utilization interference noise_floor average maximum coverage".split())
_TIMES = set("created_at requested_start requested_end actual_start actual_end cutoff".split())
_META = _TIMES | set("app_version timezone items policy_source group_source".split())
_ITEM_FIELDS = {"unit", "status", "count"}
_ADDRESS_TOKEN = re.compile(r"(?i)(?:[\da-f]{2}[:-]){5}[\da-f]{2}|(?:[\da-f]{4}\.){2}[\da-f]{4}|(?<![\w])(?:\d{1,3}\.){3}\d{1,3}(?![\w])|(?<![\w])[\da-f]{12}(?![\w])|[\da-f:.]+:[\da-f:.]*")
_MAC = re.compile(r"(?i)(?:(?:[\da-f]{2}[:-]){5}[\da-f]{2}|(?:[\da-f]{4}\.){2}[\da-f]{4}|[\da-f]{12})\Z")
_ALIAS = re.compile(r"device-(?:ip|mac)-[0-9a-f]{32}\Z")
# The file never controls the KDF cost. New parameters require a format bump.
_KDF_ROUNDS = 600_000


class PackageError(ValueError):
    """Invalid, unsupported, inaccessible, or unauthenticated analysis package."""


def _text(value):
    if (type(value) is not str or not 1 <= len(value) <= 256
            or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value)):
        raise PackageError("Invalid analysis text")
    return value


def _time(value):
    try:
        parsed = datetime.fromisoformat(_text(value))
        if parsed.utcoffset() is None:
            raise ValueError
        return parsed
    except ValueError as exc:
        raise PackageError("A timezone-aware timestamp is required") from exc


def _address(value):
    if _MAC.fullmatch(value):
        return "mac", re.sub(r"[:.-]", "", value.lower())
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return None
    return "ip", address.compressed.split("%", 1)[0]


def _clean_address(value, field, aliases, verify_masked):
    if aliases is not None:
        def alias(address):
            kind, normalized = address
            key = kind, normalized
            if key not in aliases:
                aliases[key] = "device-" + kind + "-" + os.urandom(16).hex()
            return aliases[key]

        if field in {"ip", "mac"}:
            address = _address(value)
            if address is None or address[0] != field:
                raise PackageError("Invalid device address")
            return alias(address)
        direct = _address(value)
        if direct:
            return alias(direct)
        # Mask address literals embedded in an approved label or identifier.
        def mask_match(match):
            address = _address(match[0])
            return alias(address) if address else match[0]
        return _ADDRESS_TOKEN.sub(mask_match, value)
    if field in {"ip", "mac"}:
        if verify_masked:
            if not (_ALIAS.fullmatch(value) and value.startswith("device-" + field + "-")):
                raise PackageError("Address does not match the mask declaration")
        else:
            address = _address(value)
            if address is None or address[0] != field:
                raise PackageError("Invalid device address")
    elif verify_masked and (_address(value) or any(_address(m[0]) for m in _ADDRESS_TOKEN.finditer(value))):
        raise PackageError("Address does not match the mask declaration")
    return value


def _validate(manifest, sections, *, encoding, masked, mask_aliases=None):
    expected = _META if encoding else _META | {"masked"}
    if type(manifest) is not dict or set(manifest) != expected:
        raise PackageError("Invalid analysis manifest")
    if type(sections) is not dict or not sections or set(sections) - _FIELDS.keys():
        raise PackageError("Unknown or empty analysis sections")
    item_meta = manifest["items"]
    if type(item_meta) is not dict or not sections.keys() <= item_meta.keys() or set(item_meta) - _FIELDS.keys():
        raise PackageError("Invalid section metadata")
    times = {key: _time(manifest[key]) for key in _TIMES}
    if not (times["requested_start"] <= times["actual_start"] <= times["actual_end"] <= times["requested_end"]
            and times["actual_end"] <= times["cutoff"] <= times["created_at"]
            and times["requested_start"] < times["requested_end"]):
        raise PackageError("Invalid analysis period")
    aliases = ({} if mask_aliases is None else mask_aliases) if encoding and masked else None
    verify_masked = masked and not encoding
    meta = {k: _clean_address(_text(manifest[k]), k, aliases, verify_masked) for k in _META - {"items"} - _TIMES}
    meta.update({k: manifest[k] for k in _TIMES})
    meta.update(masked=masked, items={})
    rows_total = 0
    projected = {}
    for name, entry in item_meta.items():
        if type(entry) is not dict or set(entry) != (_ITEM_FIELDS - {"count"} if encoding else _ITEM_FIELDS):
            raise PackageError("Invalid section metadata")
        rows = sections.get(name, [])
        if type(rows) is not list or rows_total + len(rows) > MAX_ROWS:
            raise PackageError("Invalid or excessive analysis rows")
        rows_total += len(rows)
        if not encoding and (type(entry["count"]) is not int or entry["count"] != len(rows)):
            raise PackageError("Section count mismatch")
        meta["items"][name] = {
            k: _clean_address(_text(entry[k]), k, aliases, verify_masked) for k in ("unit", "status")
        } | {"count": len(rows)}
        if name not in sections:
            continue
        allowed = set(_FIELDS[name].split()) | {"at"}
        output = projected[name] = []
        for row in rows:
            if type(row) is not dict or "at" not in row or set(row) - allowed:
                raise PackageError("Unsupported analysis record")
            at = _time(row["at"])
            event = name in {"ap_incidents", "ap_hang"}
            if at > times["cutoff"] or at >= times["requested_end"] or (at < times["requested_start"] and not event):
                raise PackageError("Analysis record outside the period")
            clean_row = {"at": row["at"]}
            for key, value in row.items():
                if key == "at":
                    continue
                if key == "window_end":
                    end = _time(value)
                    length = (end - at).total_seconds()
                    if (not 0 < length <= 3600 or end > times["requested_end"] or
                            row.get("window") != ("whole_hour" if length == 3600 else "partial_hour") or
                            end.timestamp() > (at.timestamp() // 3600 + 1) * 3600):
                        raise PackageError("Invalid hourly analysis window")
                elif key == "ended_at":
                    if value is not None:
                        end = _time(value)
                        if end < at or end < times["requested_start"] or end > min(times["requested_end"], times["cutoff"]):
                            raise PackageError("Invalid event end")
                elif key in _INTEGERS:
                    if value is not None and (type(value) is not int or not 0 <= value <= 2**53 - 1):
                        raise PackageError("Invalid analysis count")
                elif key in _NUMERIC:
                    if value is not None and (type(value) not in (int, float) or abs(value) > 1e12 or not math.isfinite(value)):
                        raise PackageError("Invalid analysis measurement")
                elif value is not None:
                    value = _clean_address(_text(value), key, aliases, verify_masked)
                clean_row[key] = value
            if name == "hourly_quality" and ("window_end" in row or "window" in row):
                observed, valid = row.get("observed"), row.get("valid")
                average, maximum = row.get("average"), row.get("maximum")
                if ("window_end" not in row or type(observed) is not int or type(valid) is not int
                        or not 0 <= valid <= observed or observed == 0
                        or (valid == 0 and (average is not None or maximum is not None))
                        or (valid > 0 and (average is None or maximum is None or not 0 <= average <= maximum <= 100))
                        or any(k in row for k in ("coverage", "grade", "policy_version"))):
                    raise PackageError("Invalid raw-derived hourly evidence")
            if name == "hourly_client_peaks":
                observed, valid, peak = row.get("observed"), row.get("valid"), row.get("peak")
                if (set(row)!=allowed or any(type(row[k]) is not str for k in ("wlc_id","ap_id","radio"))
                        or type(observed) is not int or type(valid) is not int
                        or observed<=0 or not 0<=valid<=observed
                        or (peak is None)!=(valid==0)
                        or _time(row["window_end"])>times["cutoff"]):
                    raise PackageError("Invalid Radio client peak evidence")
            output.append(clean_row)
    if not rows_total:
        raise PackageError("No observations to export")
    return {"manifest": meta, "sections": projected}


def _aead(password, salt):
    if type(password) is not str or not 1 <= len(password) <= 1024:
        raise PackageError("An analysis password is required")
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:
        raise PackageError("Encryption support is unavailable") from exc
    try:
        key = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _KDF_ROUNDS)
    except UnicodeError as exc:
        raise PackageError("Invalid analysis password") from exc
    return AESGCM(key)


def _packet_overhead(encrypt):
    return len(_PREFIX) + 1 + (_SALT_BYTES + _NONCE_BYTES + _TAG_BYTES if encrypt else _DIGEST_BYTES)


def _package_body_chunks(manifest, sections, encrypt, mask_addresses, mask_aliases=None):
    if type(encrypt) is not bool or type(mask_addresses) is not bool:
        raise PackageError("Protection options must be explicit booleans")
    payload = _validate(manifest, sections, encoding=True, masked=mask_addresses, mask_aliases=mask_aliases)
    remaining = MAX_PACKAGE_BYTES - _packet_overhead(encrypt)
    encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    for chunk in encoder.iterencode(payload):
        chunk = chunk.encode("utf-8")
        remaining -= len(chunk)
        if remaining < 0:
            raise PackageError("Analysis package exceeds the size limit")
        yield chunk


def measure_package(manifest, sections, *, encrypt=True, mask_addresses=True):
    """Measure v1 output bytes without encrypting, taking a password, or writing."""
    # Address aliases are ASCII of a fixed width, so randomization does not
    # change size. Encryption uses fixed salt, nonce, and authentication tag.
    return _packet_overhead(encrypt) + sum(map(len, _package_body_chunks(
        manifest,sections,encrypt,mask_addresses)))


def encode_package(manifest, sections, *, password=None, encrypt=True, mask_addresses=True, _mask_aliases=None):
    """Serialize projected records. Encryption and address masking are default-on."""
    if not encrypt and password is not None:
        raise PackageError("Password supplied for an unencrypted file")
    parts = bytearray()
    for chunk in _package_body_chunks(manifest,sections,encrypt,mask_addresses,_mask_aliases):
        parts.extend(chunk)
    if encrypt:
        salt, nonce = os.urandom(_SALT_BYTES), os.urandom(_NONCE_BYTES)
        head = _PREFIX + b"E" + salt + nonce
        return head + _aead(password, salt).encrypt(nonce, bytes(parts), head)
    head = _PREFIX + b"P"
    body = bytes(parts)
    digest = hashlib.sha256(head + body).digest()
    return head + digest + body


def _content_digest(package):
    hasher = hashlib.sha256()
    encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    for chunk in encoder.iterencode(package):
        hasher.update(chunk.encode("utf-8"))
    return hasher.digest()


def encode_verified_package(manifest, sections, *, expected_size, password=None,
                            encrypt=True, mask_addresses=True):
    """Verify the exact selected bytes in memory before handing them to transport.

    Uses one normal encode and at most one normal decode/KDF; no temp files or
    unbounded buffer. The mask map exists only within this call.
    """
    if type(expected_size) is not int or not 0 < expected_size <= MAX_PACKAGE_BYTES:
        raise PackageError("Analysis package verification failed")
    aliases = {} if mask_addresses else None
    expected = _content_digest(_validate(manifest, sections, encoding=True,
                                        masked=mask_addresses, mask_aliases=aliases))
    data = encode_package(manifest, sections, password=password, encrypt=encrypt,
                          mask_addresses=mask_addresses, _mask_aliases=aliases)
    if (type(data) is not bytes or len(data) != expected_size
            or not data.startswith(_PREFIX + (b"E" if encrypt else b"P"))):
        raise PackageError("Analysis package verification failed")
    try:
        reopened = decode_package(data, password=password)
        if not hmac.compare_digest(expected, _content_digest(reopened)):
            raise PackageError("Analysis package verification failed")
    except PackageError:
        raise PackageError("Analysis package verification failed") from None
    return data


def _unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise PackageError("Duplicate analysis key")
        obj[key] = value
    return obj


def _reject_constant(_value):
    raise PackageError("Invalid analysis number")


def decode_package(data, *, password=None):
    """Authenticate and validate before returning a package to a caller."""
    if type(data) is not bytes or len(data) > MAX_PACKAGE_BYTES:
        raise PackageError("Invalid analysis package size")
    if not data.startswith(MAGIC):
        raise PackageError("Not an AWQM analysis package")
    if not data.startswith(_PREFIX):
        raise PackageError("Unsupported analysis format version")
    offset = len(_PREFIX) + 1
    mode = data[len(_PREFIX):offset]
    if mode == b"E" and len(data) > _packet_overhead(True):
        nonce_start, body_start = offset + _SALT_BYTES, offset + _SALT_BYTES + _NONCE_BYTES
        salt, nonce = data[offset:nonce_start], data[nonce_start:body_start]
        aead = _aead(password, salt)
        from cryptography.exceptions import InvalidTag
        try:
            body = aead.decrypt(nonce, data[body_start:], data[:body_start])
        except InvalidTag:
            # Do not retain the authentication failure (or password) in application logs.
            raise PackageError("Wrong password or modified analysis package") from None
    elif mode == b"P" and len(data) > _packet_overhead(False):
        if password is not None:
            raise PackageError("Password supplied for an unencrypted file")
        body = data[offset + _DIGEST_BYTES:]
        if not hmac.compare_digest(data[offset:offset + _DIGEST_BYTES], hashlib.sha256(data[:offset] + body).digest()):
            raise PackageError("Damaged analysis package")
    else:
        raise PackageError("Invalid analysis package header")
    try:
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_keys, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise PackageError("Invalid analysis document") from exc
    if (
        type(payload) is not dict or set(payload) != {"manifest", "sections"}
        or type(payload["manifest"]) is not dict or type(payload["manifest"].get("masked")) is not bool
    ):
        raise PackageError("Invalid analysis manifest")
    return _validate(payload["manifest"], payload["sections"], encoding=False, masked=payload["manifest"]["masked"])


def read_package(path, *, password=None):
    """Open one existing regular file without mutating it."""
    try:
        path = Path(path)
        if not stat.S_ISREG(path.stat().st_mode):
            raise PackageError("Analysis path is not a regular file")
        with path.open("rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise PackageError("Analysis path is not a regular file")
            return decode_package(source.read(MAX_PACKAGE_BYTES + 1), password=password)
    except OSError:
        raise PackageError("Cannot read analysis package") from None


def write_package(path, manifest, sections, *, password=None, encrypt=True, mask_addresses=True):
    """Verify a sibling temp file, then publish with atomic no-clobber semantics.

    Filesystems without hard links fail closed rather than exposing a partial file.
    No decrypted local temp/store is created by this module.
    """
    path = Path(path)
    data = encode_package(manifest, sections, password=password, encrypt=encrypt, mask_addresses=mask_addresses)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".awqm-",
                                         suffix=".tmp", delete=False) as output:
            temp = Path(output.name)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        read_package(temp, password=password)
        os.link(temp, path)
    except FileExistsError:
        raise PackageError("Analysis destination already exists") from None
    except OSError:
        raise PackageError("Cannot save analysis package safely") from None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
