"""C08 offline cluster history; reported events are not current peer state."""
from datetime import date
import ipaddress
import re
from .aos8 import cleaned, norm, ParseError

COMMAND = "show lc-cluster history"
MAX_ROWS = 4096
LEGEND = ("HRPC", "HMPD", "LMRPD", "IDPD", "CPDPD", "CDPD")
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
ROW = re.compile(r"((Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+"
                 r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+"
                 r"([0-9]{1,2})\s+(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\s+"
                 r"([0-9]{4}))\s+(\S+)\s+(CONNECTED|DISCONNECTED)\s+([A-Z]+)", re.ASCII)


def cluster_history(text):
    if not isinstance(text, str) or len(text) > 512_000:
        raise ParseError("invalid cluster history output size")
    raw = cleaned(text)
    if re.search(r"[^\x20-\x7e\t\n]", raw):
        raise ParseError("unsupported cluster history characters")
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if lines and (lines[0] in (COMMAND, "#" + COMMAND) or re.fullmatch(
            r"\([A-Za-z0-9_.-]{1,80}\)\s+#\s*" + re.escape(COMMAND), lines[0])):
        lines.pop(0)
    if (not 13 <= len(lines) <= 12 + MAX_ROWS or norm(lines[0]) != "cluster history"
            or not re.fullmatch(r"-{5,}", lines[1])
            or not re.fullmatch(r"-+LEGEND-+", lines[2])
            or not re.fullmatch(r"-{5,}", lines[9])
            or not re.fullmatch(r"-+(?:\s+-+){3}", lines[11])):
        raise ParseError("unsupported cluster history table layout")
    for code, line in zip(LEGEND, lines[3:9]):
        if not re.fullmatch(re.escape(code) + r"\s+-\s+[A-Z][A-Z0-9 /()-]{0,79}", line):
            raise ParseError("invalid cluster history legend")
    header = norm(lines[10])
    if header not in ("time ipv4 address status reason", "time ipv6 address status reason"):
        raise ParseError("unsupported cluster history header")
    version = 4 if "ipv4" in header else 6
    rows = []
    for line in lines[12:]:
        m = ROW.fullmatch(line)
        if not m:
            raise ParseError("invalid or incomplete cluster history row")
        stamp, weekday, month, day, year, address, status, reason = m.groups()
        try:
            parsed = date(int(year), MONTHS.index(month) + 1, int(day))
            peer = ipaddress.ip_address(address)
            if (WEEKDAYS[parsed.weekday()] != weekday or peer.version != version
                    or "%" in address):
                raise ValueError
        except ValueError:
            raise ParseError("invalid cluster history timestamp or address") from None
        if reason not in LEGEND or (status == "CONNECTED") != (reason == "HRPC"):
            raise ParseError("unsupported cluster history status/reason pair")
        # Preserve the reported order and repeated rows. There is no stable event
        # ID or timezone, so neither deduplication nor UTC ordering is justified.
        rows.append(dict(time_raw=stamp, peer_address=str(peer), status_raw=status,
                         reason_raw=reason))
    return dict(command_id="C08", parser_contract="aos8-cluster-history-v1",
                address_family=version, row_count=len(rows), rows=rows,
                row_count_verified=False, field_validated=False,
                source_wlc_verified=False, sample_time_verified=False,
                event_timezone_verified=False, event_identity_verified=False,
                peer_state_verified=False, service_impact_verified=False)
