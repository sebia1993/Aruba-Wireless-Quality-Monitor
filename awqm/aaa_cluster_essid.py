"""D10 offline AAA cluster ESSID parser based on HPE ArubaOS 8 CLI reference.

Official reference:
https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-aaa-cl-essid.htm
Supports the officially documented `Active Bucket Values` table and
`Counters for ESSID` output formats. The `mac <MAC>` sub-option layout is not
shown as an example in the published guide and remains unverified until field
attestation (`mac_layout_verified=False`).
"""
import ipaddress
import re
from .aos8 import cleaned, norm, ParseError

COMMAND = "show aaa cluster essid"
MAX_TEXT = 256_000
MAX_ROWS = 256
ESSID_RE = re.compile(r"[A-Za-z0-9_.:/@%+-]{1,64}", re.ASCII)
BUCKET_HEADER = "essid bucket activeuac standbyuac l2conn is_active is_standby"
ECHO = re.compile(
    r"(?:\([^()\r\n]{1,128}\)(?:\s*\[[^\[\]\r\n]{1,128}\])?(?:\s*\(config\))?\s*#\s*)?"
    r"show aaa cluster essid\s+(" + ESSID_RE.pattern + r")"
    r"(?:\s+(counters|bucketmap)(?:\s+bucket\s+([0-9]{1,3}))?)?", re.ASCII,
)


def _uint(value, maximum=2**64 - 1):
    if not re.fullmatch(r"[0-9]{1,20}", value) or int(value) > maximum:
        raise ParseError("invalid AAA cluster counter")
    return int(value)


def _ipv4(value):
    try:
        return str(ipaddress.IPv4Address(value))
    except ValueError:
        raise ParseError("invalid AAA cluster IPv4 address") from None


def aaa_cluster_essid(text, expected_essid):
    if not isinstance(expected_essid, str) or not ESSID_RE.fullmatch(expected_essid):
        raise ParseError("invalid expected ESSID")
    if not isinstance(text, str) or len(text) > MAX_TEXT:
        raise ParseError("invalid AAA cluster output size")
    raw = cleaned(text)
    if re.search(r"[^\x20-\x7e\t\n]", raw):
        raise ParseError("unsupported AAA cluster characters")
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if not lines:
        raise ParseError("empty AAA cluster output")
    echo = ECHO.fullmatch(lines[0])
    expected_layout = None
    expected_bucket = None
    if echo:
        if echo[1] != expected_essid or (echo[3] and echo[2] != "bucketmap"):
            raise ParseError("AAA cluster target or subcommand mismatch")
        expected_layout = echo[2]
        expected_bucket = _uint(echo[3], 255) if echo[3] else None
        lines.pop(0)
    if not lines:
        raise ParseError("incomplete AAA cluster output")

    # Documented format 1: Active Bucket Values table.
    if norm(lines[0]) == "active bucket values" and expected_layout in (None, "bucketmap"):
        if (len(lines) < 5 or not re.fullmatch(r"-{5,}", lines[1])
                or norm(lines[2]) != BUCKET_HEADER
                or not re.fullmatch(r"-+(?:\s+-+){6}", lines[3])):
            raise ParseError("unsupported AAA cluster bucket table layout")
        body = lines[4:]
        if not 1 <= len(body) <= MAX_ROWS:
            raise ParseError("empty or oversized AAA cluster bucket table")
        rows = []
        seen_buckets = set()
        for line in body:
            parts = line.split()
            if len(parts) != 7:
                raise ParseError("invalid AAA cluster bucket row")
            essid, bucket, active_uac, standby_uac, l2conn, is_active, is_standby = parts
            if essid != expected_essid:
                raise ParseError("AAA cluster bucket ESSID mismatch")
            b_idx = _uint(bucket, 255)
            if expected_bucket is not None and b_idx != expected_bucket:
                raise ParseError("AAA cluster bucket target mismatch")
            if b_idx in seen_buckets:
                raise ParseError("duplicate AAA cluster bucket index")
            seen_buckets.add(b_idx)
            if any(flag not in ("0", "1") for flag in (l2conn, is_active, is_standby)):
                raise ParseError("invalid AAA cluster boolean flag")
            rows.append(dict(
                essid=essid,
                bucket=b_idx,
                active_uac=_ipv4(active_uac),
                standby_uac=_ipv4(standby_uac),
                l2_conn=int(l2conn),
                is_active=int(is_active),
                is_standby=int(is_standby),
            ))
        return dict(
            command_id="D10",
            parser_contract="aos8-aaa-cluster-essid-v1",
            layout="bucketmap",
            row_count=len(rows),
            rows=rows,
            field_validated=False,
            mac_layout_verified=False,
            source_wlc_verified=False,
            sample_time_verified=False,
            service_impact_verified=False,
        )

    # Documented format 2: Counters for ESSID block.
    if lines[0].startswith("Counters for ESSID:") and expected_layout in (None, "counters"):
        reported = lines[0].split(":", 1)[1].strip()
        if reported != expected_essid:
            raise ParseError("AAA cluster counters ESSID mismatch")
        counters = {}
        last_update_time_raw = None
        for line in lines[1:]:
            m = re.fullmatch(r"([A-Za-z0-9 _-]+?)\s*\.{2,}\s*(.+)", line)
            if not m:
                raise ParseError("invalid AAA cluster counter line")
            key = norm(m[1])
            val = m[2].strip()
            if key == "last update time":
                if last_update_time_raw is not None:
                    raise ParseError("duplicate AAA cluster update time")
                last_update_time_raw = val
            elif key in ("bucketmap essid create", "total bucketmap updates", "last update reason"):
                if key in counters:
                    raise ParseError("duplicate AAA cluster counter")
                counters[key] = _uint(val)
            else:
                raise ParseError("unsupported AAA cluster counter key")
        if len(counters) != 3 or last_update_time_raw is None:
            raise ParseError("incomplete AAA cluster counters block")
        return dict(
            command_id="D10",
            parser_contract="aos8-aaa-cluster-essid-v1",
            layout="counters",
            row_count=1,
            counters=counters,
            last_update_time_raw=last_update_time_raw,
            field_validated=False,
            mac_layout_verified=False,
            source_wlc_verified=False,
            sample_time_verified=False,
            service_impact_verified=False,
        )

    raise ParseError("unsupported AAA cluster essid output layout")
