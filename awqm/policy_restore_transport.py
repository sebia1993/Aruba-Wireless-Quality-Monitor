"""Bounded transport for raw AWQM device-policy backup files."""
import json
import re
from threading import BoundedSemaphore

MAX_POLICY_FILE_BYTES = 8 * 1024 * 1024
POLICY_PREVIEW = "/api/v15/backup/policy-preview"
POLICY_APPLY = "/api/v15/backup/policy-apply"
POLICY_UPLOAD_ROUTES = (POLICY_PREVIEW, POLICY_APPLY)
POLICY_UPLOAD_MEDIA = "application/json"
POLICY_UPLOAD_META = "X-AWQM-Restore"
POLICY_UPLOAD_CSRF = "X-AWQM-Restore-CSRF"
UPLOAD_SLOTS = BoundedSemaphore(2)
_FIELDS = {"mode", "selected_sections", "preview_token"}
_SECTIONS = {"collection_policy", "rf_policy", "areas", "wlc_metadata"}


class PolicyBodyTooLarge(ValueError):
    pass


def _unique_object(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("duplicate restore metadata")
    return result


def upload_size(headers):
    if (headers.get_all("Content-Type", []) != [POLICY_UPLOAD_MEDIA]
            or headers.get_all("Transfer-Encoding", []) or headers.get_all("Content-Encoding", [])):
        raise ValueError("invalid upload framing")
    lengths = headers.get_all("Content-Length", [])
    if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,8}", lengths[0]):
        raise ValueError("invalid upload length")
    size = int(lengths[0])
    if size > MAX_POLICY_FILE_BYTES:
        raise PolicyBodyTooLarge("policy_file_too_large")
    if size == 0:
        raise ValueError("empty backup file")
    # Validate small metadata before reading the body.
    upload_metadata(headers)
    return size


def upload_metadata(headers):
    meta = headers.get_all(POLICY_UPLOAD_META, [])
    if len(meta) != 1 or not meta[0].isascii() or len(meta[0]) > 512:
        raise ValueError("invalid upload metadata")
    result = json.loads(meta[0], object_pairs_hook=_unique_object)
    if (type(result) is not dict or not {"mode", "selected_sections"} <= set(result) <= _FIELDS
            or result["mode"] not in ("merge", "replace")):
        raise ValueError("invalid restore options")
    sections = result["selected_sections"]
    if sections is not None and (type(sections) is not list or len(sections) > len(_SECTIONS)
            or any(type(section) is not str or section not in _SECTIONS for section in sections)
            or len(set(sections)) != len(sections)):
        raise ValueError("invalid restore selection")
    if "preview_token" in result:
        token = result["preview_token"]
        if type(token) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            raise ValueError("invalid confirmation token")
    return result


def read_upload(headers, stream):
    size = upload_size(headers)
    raw = stream.read(size)
    if len(raw) != size:
        raise ValueError("truncated policy file")
    return dict(upload_metadata(headers), raw=raw.decode("utf-8", "strict"))
