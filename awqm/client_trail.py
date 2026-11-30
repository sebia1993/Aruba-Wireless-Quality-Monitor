"""D09 single-client offline trail; reported historical events only."""
from datetime import date
import re
from .aos8 import cleaned, norm, ParseError

COMMAND = "show ap client trail-info"
MAX_ROWS = 4096
MAC = r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}"
TOKEN = r"[A-Za-z0-9_.:/@%+()-]{1,64}"
STAMP = r"([A-Z][a-z]{2})-([0-9]{2})-([0-9]{4}) ((?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9])"
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _stamp(raw):
    match = re.fullmatch(STAMP, raw, re.ASCII)
    if not match:
        raise ParseError("invalid client trail timestamp")
    month, day, year, _ = match.groups()
    try:
        date(int(year), MONTHS.index(month) + 1, int(day))
    except ValueError:
        raise ParseError("invalid client trail calendar") from None
    return raw


def client_trail(text, expected_mac):
    if (not isinstance(text, str) or len(text) > 512_000
            or not isinstance(expected_mac, str) or not re.fullmatch(MAC, expected_mac)):
        raise ParseError("invalid client trail input")
    raw = cleaned(text)
    if re.search(r"[^\x20-\x7e\t\n]", raw):
        raise ParseError("unsupported client trail characters")
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if len(lines) > MAX_ROWS + 12:
        raise ParseError("client trail row limit")
    echo = re.compile(r"(?:\([A-Za-z0-9_.-]{1,80}\)\s+)?#?\s*" +
                      re.escape(COMMAND) + r"\s+(" + MAC + r")")
    if lines and (m := echo.fullmatch(lines[0])):
        if m[1].lower() != expected_mac.lower():
            raise ParseError("client trail target mismatch")
        lines.pop(0)

    pos = 0

    def take():
        nonlocal pos
        if pos >= len(lines):
            raise ParseError("incomplete client trail")
        line = lines[pos]
        pos += 1
        return line

    def expect(header):
        if norm(take()) != header:
            raise ParseError("unsupported client trail header")

    def ruler(count):
        if not re.fullmatch(r"-+(?:\s+-+){" + str(count - 1) + "}", take()):
            raise ParseError("invalid client trail separator")

    expect("mac bssid essid ap-name vlan deauth-reason alert")
    ruler(7)
    parts = take().split()
    if (len(parts) != 7 or not re.fullmatch(MAC, parts[0])
            or parts[0].lower() != expected_mac.lower()
            or not re.fullmatch(MAC, parts[1])
            or not re.fullmatch(r"[0-9]{1,4}", parts[4])
            or not 0 <= int(parts[4]) <= 4094
            or any(not re.fullmatch(TOKEN, parts[i]) for i in (2, 3, 5, 6))):
        raise ParseError("invalid client trail target row")
    summary = dict(client_mac=parts[0].lower(), bssid=parts[1].lower(),
                   essid_raw=parts[2], ap_name_raw=parts[3], vlan_raw=parts[4],
                   deauth_reason_raw=parts[5], alert_raw=parts[6])
    groups = {}
    total = 0
    for section, key, header, columns in (
            ("deauth reason", "deauth", "reason timestamp", 2),
            ("alert", "alerts", "reason timestamp", 2),
            ("mobility trail", "mobility", "ap-name bssid essid timestamp", 4)):
        expect(section)
        expect(header)
        ruler(columns)
        rows = []
        while pos < len(lines) and norm(lines[pos]) not in ("alert", "mobility trail"):
            line = take()
            if key == "mobility":
                match = re.fullmatch("(" + TOKEN + r")\s+(" + MAC + r")\s+(" +
                                     TOKEN + r")\s+(.+)", line)
                if not match:
                    raise ParseError("invalid mobility trail row")
                ap, bssid, essid, stamp = match.groups()
                row = dict(ap_name_raw=ap, bssid=bssid.lower(), essid_raw=essid,
                           time_raw=_stamp(stamp))
            else:
                match = re.fullmatch("(" + TOKEN + r")\s+(.+)", line)
                if not match:
                    raise ParseError("invalid client trail event row")
                reason, stamp = match.groups()
                row = dict(reason_raw=reason, time_raw=_stamp(stamp))
            total += 1
            if total > MAX_ROWS:
                raise ParseError("client trail row limit")
            rows.append(row)
        if not rows:
            raise ParseError("empty or incomplete client trail section")
        groups[key] = rows
    if pos != len(lines):
        raise ParseError("unexpected client trail tail")
    return dict(command_id="D09", parser_contract="aos8-client-trail-v1",
                row_count=total, deauth_count=len(groups["deauth"]),
                alert_count=len(groups["alerts"]), mobility_count=len(groups["mobility"]),
                summary=summary, rows=groups, target_row_matched=True,
                field_validated=False, row_count_verified=False,
                source_wlc_verified=False, sample_time_verified=False,
                event_timezone_verified=False, event_identity_verified=False,
                client_state_verified=False, service_impact_verified=False)
