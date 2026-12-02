"""Value-free metadata for offline validation and web diagnostic details."""
import re



TABLE_TITLES = {
    "show ap radio-summary": "aps radios information",
    "show ap database": "ap database",
    "show ap database long": "ap database",
    "show ap active": "active ap table",
    "show ap active details": "active ap table",
    "show ap bss-table": "aruba ap bss table",
    "show ap association": "association table",
    "show ap debug client-table": "client table",
    "show ap arm neighbors": "arm neighbors",
    "show ap arm neighbors bssid": "arm neighbors",
}
METRICS = ("raw_line_count", "raw_max_line_length", "clean_line_count",
           "clean_max_line_length", "pager_count", "ansi_count")
MAX_COLUMNS = 96
STRUCTURE_REASONS = {
    "NO_DASH_LINE_FOUND": "열 구분선을 찾을 수 없음",
    "HEADER_MISMATCH": "필수 열 누락 또는 열 이름 불일치",
    "LINE_WRAP_SUSPECTED": "머리글 또는 데이터 행 줄바꿈 의심",
    "ZERO_DATA_ROWS": "합계에 해당하는 데이터 행 없음",
}

# Only known column labels can cross the diagnostics boundary. Unknown device
# columns keep their position without allowing an identifier into exported JSON.
_LABELS = """Name|AP Name|Group|AP Group|AP Type|IP Address|Band|Mode|EIRP/MaxEIRP|EIRP/Max EIRP|NF/U/I|TD|TM|TC|Clients
Status|Flags|Switch IP|Standby IP|Wired MAC Address|Serial #|FQLN|Outer IP|Cluster Role|Port|Uptime|Mesh Role|Location
bss|ess|ip|phy|type|ch/EIRP/max-EIRP|cur-cl|in-t(s)|tot-t|mtu|acl-state|acl|fm|cluster|datazone|band/ht-mode/bandwidth
bssid|mac|auth|assoc|essid|phy_cap|phy-cap|AID|Num Assoc|vlan-id|profile|vlan|age|assoc. time|inactive time|AP-Wired-MAC
Assoc_State|HT_State|PS_State|UAPSD|Tx_Pkts|Rx_Pkts|PS_Qlen|Tx_Retries|Tx_Rate|Rx_Rate|Last_ACK_SNR|Last_Rx_SNR
TX_Chains|RX_Chains|Tx_Timestamp|Rx_Timestamp|MFP Status (C,R)|Idle time|Client health (C/R)|Tx_Bytes|Rx_Bytes
phy-type|Channel|SNR|Tx-power|PL (dB)|AP Flags|Last Update (Total updates)|Last Update|Total updates"""
_NAMES = {label.lower(): label for label in _LABELS.replace("\n", "|").split("|")}
for radio in ("11a", "11g", "Radio 0", "Radio 1", "Radio 2"):
    for suffix in ("Clients", "Ch/EIRP/MaxEIRP", "Band Ch/EIRP/MaxEIRP/Clients",
                   "Band", "Ch/EIRP/MaxEIRP/Clients", "Band/Ch/EIRP/MaxEIRP/Clients"):
        label = f"{radio} {suffix}"
        _NAMES[label.lower()] = label
_PATTERNS = frozenset(("EMPTY", "INTEGER", "DECIMAL", "MAC", "IPV4", "TIMESTAMP",
                       "ALPHA_NUM_DASH", "TEXT_WITH_SPACES", "MIXED"))
_END_ROW = re.compile(r"^(?:(?:total|num(?:ber)?)\b[^:]{0,80}:\s*\d+\s*$|flags\s*:|uapsd\s*:|"
                      r"phy details\s*:|nf\s*:|channel followed by|ap followed by|[- ]+$)", re.I)


def _shape(value):
    if not value:
        pattern = "EMPTY"
    elif re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", value):
        pattern = "MAC"
    elif re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", value):
        pattern = "IPV4"
    elif re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", value):
        pattern = "TIMESTAMP"
    elif re.fullmatch(r"[+-]?\d+", value):
        pattern = "INTEGER"
    elif re.fullmatch(r"[+-]?\d+\.\d+", value):
        pattern = "DECIMAL"
    elif re.fullmatch(r"[a-zA-Z0-9_-]+", value):
        pattern = "ALPHA_NUM_DASH"
    else:
        pattern = "TEXT_WITH_SPACES" if " " in value else "MIXED"
    return {"length": len(value), "empty": not value, "pattern": pattern}


def inspect_structure(command, raw, metrics=()):
    from .cli_sanitize import sanitize_cli_output, sanitization_metrics
    from .cli_tables import ArubaTableParser

    if command not in TABLE_TITLES and command != "show cpuload":
        return None
    clean = sanitize_cli_output(raw)
    result = dict(zip(METRICS, metrics or sanitization_metrics(raw, clean)))
    result.update(columns=[], dash_starts=[], first_row=[], segment_count=0, wrap_hint=False)
    if command not in TABLE_TITLES:
        return result
    # A bounded prefix covers the legend, header and first row, even for a
    # large inventory. The command parser still checks the complete response.
    lines = clean[:262144].split("\n", 1024)[:1024]
    title = TABLE_TITLES[command]
    index = next((i for i, line in enumerate(lines)
                  if re.sub(r"\s+", " ", line.strip()).lower() == title), None)
    if index is None:
        return result
    try:
        end, layout = ArubaTableParser.after_title(lines, index)
    except ValueError:
        result["wrap_hint"] = any(ArubaTableParser.is_separator(line)
                                  for line in lines[index + 1:index + 9])
        return result
    result["segment_count"] = len(layout.starts)
    result["dash_starts"] = list(layout.starts[:MAX_COLUMNS])
    result["columns"] = [_NAMES.get(name, "UNKNOWN") for name in layout.columns[:MAX_COLUMNS]]
    line = next((line for line in lines[end + 1:] if line.strip()), "")
    if line and not _END_ROW.match(line.strip()):
        result["first_row"] = [_shape(value) for value in layout.cells(line)[:MAX_COLUMNS]]
    return result


def _natural(value):
    return value if type(value) is int and 0 <= value <= 64_000_000 else None


def public_structure(value, reason=None, rows=None, declared=None):
    """Reconstruct allowlisted fields even for a cached or untrusted snapshot."""
    if not isinstance(value, dict):
        return None
    out = {key: _natural(value.get(key)) for key in METRICS}
    names = value.get("columns")
    out["columns"] = [_NAMES.get(n.lower(), "UNKNOWN") if isinstance(n, str) else "UNKNOWN"
                      for n in names[:MAX_COLUMNS]] if isinstance(names, (list, tuple)) else []
    offsets = value.get("dash_starts")
    out["dash_starts"] = (
        [n for n in offsets[:MAX_COLUMNS] if _natural(n) is not None]
        if isinstance(offsets, (list, tuple)) else []
    )
    # Render approved column names at the detected positions. Never copy a raw
    # header from the device or trust a cached header string on export.
    header = ""
    for name, offset in zip(out["columns"], out["dash_starts"]):
        header = header.ljust(min(offset, 2048)) + name
    out["header_line"] = header
    out["segment_count"] = _natural(value.get("segment_count")) or 0
    out["wrap_hint"] = value.get("wrap_hint") is True
    out["first_row"] = []
    cells = value.get("first_row")
    if isinstance(cells, (list, tuple)):
        for cell in cells[:len(out["columns"])]:
            if not isinstance(cell, dict):
                continue
            size = _natural(cell.get("length"))
            pattern = cell.get("pattern")
            if size is not None and isinstance(pattern, str) and pattern in _PATTERNS:
                out["first_row"].append({"length": size, "empty": size == 0, "pattern": pattern})
    out["parsed_rows"] = _natural(rows)
    cause = None
    if reason in ("TABLE_HEADER_UNRECOGNIZED", "TABLE_HEADER_MISMATCH"):
        if out["wrap_hint"]:
            cause = "LINE_WRAP_SUSPECTED"
        else:
            cause = "HEADER_MISMATCH" if out["segment_count"] else "NO_DASH_LINE_FOUND"
    elif reason == "TABLE_ROW_LAYOUT":
        cause = "LINE_WRAP_SUSPECTED"
    elif reason == "TABLE_ROW_COUNT_MISMATCH":
        if rows == 0 and declared:
            cause = "ZERO_DATA_ROWS"
        elif rows is not None and declared is not None and rows > declared:
            cause = "LINE_WRAP_SUSPECTED"
    out["reason_code"] = cause
    return out
