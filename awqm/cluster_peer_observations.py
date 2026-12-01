"""C09/C11 offline observations from documented AOS 8 table layouts.

Counters and reported labels are not rates, current peer state, outage
evidence or verified L2 connectivity. No live commands are admitted here.
The documented heartbeat example is a legacy layout; AOS 8.7+ changed
the command and actual 8.10 MD support/layout must be checked separately.
"""
import ipaddress
import re
from .aos8 import cleaned, norm, ParseError

HEARTBEAT = "show lc-cluster heartbeat counters"
VLAN_PROBE = "show lc-cluster vlan-probe status"
HB_FIELDS = ("RES", "RSR", "MIS", "HMPD", "LMRPD", "IDPD", "CPDPD", "CDPD", "LMHINT")
VLAN_FIELDS = ("REQ-SENT", "REQ-FAIL", "ACK-SENT", "ACK-FAIL", "REQ-RCVD", "ACK-RCVD", "VLAN_FAIL")
LEGEND = ("RES", "RSR", "MIS", "HMPD", "LMRPD", "IDPD", "CPDPD", "CDPD", "LMHINT", "LTOD")
MAX_ROWS = 32

def _table(text, command, title, header, columns):
    if not isinstance(text, str) or len(text) > 128_000:
        raise ParseError("invalid cluster peer output size")
    lines = [line.strip() for line in cleaned(text).splitlines() if line.strip()]
    if lines and lines[0] in (command, "#" + command):
        lines.pop(0)
    if (not 5 <= len(lines) <= 4 + MAX_ROWS + len(LEGEND) + 2
            or norm(lines[0]) != norm(title)
            or not re.fullmatch(r"-{5,}", lines[1])
            or norm(lines[2]) != norm(header)
            or not re.fullmatch(r"-+(?:\s+-+){" + str(columns-1) + "}", lines[3])):
        raise ParseError("unsupported cluster peer table layout")
    return lines[4:]

def _address(token):
    try:
        return str(ipaddress.IPv4Address(token))
    except ValueError:
        raise ParseError("invalid IPv4 peer address") from None

def _counter(token):
    if not re.fullmatch(r"[0-9]{1,20}", token) or int(token) > 2**64-1:
        raise ParseError("invalid cluster peer counter")
    return int(token)

def _report(cid, contract, rows):
    addresses = {r["peer_address"] for r in rows}
    if not 1 <= len(rows) <= MAX_ROWS or len(addresses) != len(rows):
        raise ParseError("empty, duplicate or oversized cluster peer table")
    return dict(command_id=cid, parser_contract=contract, rows=rows,
                row_count=len(rows), row_count_verified=False,
                field_validated=False, sample_time_verified=False,
                source_wlc_verified=False, peer_state_verified=False)

def heartbeat_counters(text):
    body = _table(text, HEARTBEAT, "Cluster Heartbeat Counters",
                  "IPv4 Address " + " ".join(HB_FIELDS) + " LTOD", 11)
    # Require the documented legend boundary; neither it nor a missing
    # peer row constitutes a count footer. Never parse legend as data.
    markers = [i for i, line in enumerate(body)
               if re.fullmatch(r"-+PREAMBLE-+", line, re.I)]
    if len(markers) != 1:
        raise ParseError("heartbeat legend boundary missing or ambiguous")
    split = markers[0]
    tail = body[split+1:]
    if tail and re.fullmatch(r"-{5,}", tail[-1]):
        tail = tail[:-1]
    seen = []
    for line in tail:
        m = re.fullmatch(r"([A-Z]+)\s+-\s+[A-Z][A-Z0-9 /()-]{0,79}", line, re.ASCII)
        if not m or m[1] not in LEGEND or m[1] in seen:
            raise ParseError("invalid heartbeat legend")
        seen.append(m[1])
    if seen[:6] != list(LEGEND[:6]):
        raise ParseError("incomplete heartbeat legend")
    rows = []
    for line in body[:split]:
        parts = line.split(maxsplit=10)
        if len(parts) not in (10, 11):
            raise ParseError("incomplete heartbeat row")
        address = _address(parts[0])
        counts = dict(zip(HB_FIELDS, map(_counter, parts[1:10])))
        stamp = parts[10] if len(parts) == 11 else None
        if stamp is not None and not re.fullmatch(
                r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+"
                r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+"
                r"(?:[1-9]|0[1-9]|[12][0-9]|3[01])\s+"
                r"(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\s+[0-9]{4}", stamp):
            raise ParseError("unsupported heartbeat LTOD field")
        # LTOD is a raw device-reported time string, never converted to UTC.
        rows.append(dict(peer_address=address, counters=counts, ltod_raw=stamp))
    return _report("C09", "aos8-cluster-heartbeat-legacy-v1", rows)

def vlan_probe_status(text):
    body = _table(text, VLAN_PROBE, "Cluster VLAN Probe Status",
                  "Type IPv4 Address " + " ".join(VLAN_FIELDS) + " CONN-TYPE START/STOP", 11)
    rows = []
    for line in body:
        m = re.fullmatch(r"peer\s+(\S+)\s+"
                         + r"\s+".join([r"([0-9]{1,20})"] * len(VLAN_FIELDS))
                         + r"\s+(L2 Conn|L3 Conn|N/A)\s+([0-9]{1,20})\s*/\s*([0-9]{1,20})",
                         line, re.ASCII)
        if not m:
            raise ParseError("unsupported or incomplete VLAN probe row")
        address, *rest = m.groups()
        counts = dict(zip(VLAN_FIELDS, map(_counter, rest[:7])))
        label, start, stop = rest[7:]
        rows.append(dict(peer_address=_address(address), counters=counts,
                         connection_label_raw=None if label == "N/A" else label,
                         start_raw=_counter(start), stop_raw=_counter(stop)))
    return _report("C11", "aos8-cluster-vlan-probe-v1", rows)
