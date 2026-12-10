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
COUNTED_TABLE_COMMANDS = frozenset((
    "show ap radio-summary", "show ap active details", "show ap database long",
    "show ap association", "show ap bss-table",
))
MAX_COLUMNS = 96
STRUCTURE_REASONS = {
    "CAPTURE_INCOMPLETE": "응답 완결성 또는 터미널 복원 미확인",
    "AMBIGUOUS_TABLE_BLOCKS": "표 블록의 연속성 미확인",
    "AMBIGUOUS_COLUMN_BOUNDARY": "열 경계를 하나로 결정할 수 없음",
    "NO_DASH_LINE_FOUND": "열 구분선을 찾을 수 없음",
    "HEADER_MISMATCH": "필수 열 누락 또는 열 이름 불일치",
    "LINE_WRAP_SUSPECTED": "머리글 또는 데이터 행 줄바꿈 의심",
    "ZERO_DATA_ROWS": "합계에 해당하는 데이터 행 없음",
    "PROMPT_TRUNCATION_SUSPECTED": "명령 응답이 프롬프트 경계에서 끊긴 것으로 추정",
    "SCHEMA_VALIDATION_FAILED": "표에서 유효한 레코드를 변환할 수 없음",
}
_DROP_REASONS = ("INVALID_NUMERIC_CAST", "REQUIRED_FIELD_EMPTY", "INVALID_FIELD_FORMAT",
                 "INVALID_FIELD_VALUE", "DUPLICATE_RECORD", "AMBIGUOUS_COLUMN_BOUNDARY")
_NULL_REASONS = ("OPTIONAL_FIELD_ABSENT", "OPTIONAL_FIELD_EMPTY", "OPTIONAL_FIELD_SENTINEL", "OPTIONAL_FIELD_INVALID")
_COLLECTION = ("prompt_returned", "timeout", "disconnected", "cancelled", "byte_limit", "pager_limit",
               "terminal_uncertain", "boundary_unconfirmed", "local_limit")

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
def _layout_shape(layout):
    return {"columns": [_NAMES.get(name, "UNKNOWN_HEADER") for name in layout.columns[:MAX_COLUMNS]],
            "segment_count": len(layout.columns)}


def record_layout(diag, layout):
    if diag.structure is not None:
        diag.structure.update(_layout_shape(layout))


def inspect_structure(command, raw, metrics=()):
    from .cli_display import TerminalOutputLimit, TerminalStructureUncertain
    from .cli_sanitize import ANSI, PROMPT, CAPTURE_METRIC_NAMES, sanitize_cli_output, sanitization_metrics
    from .cli_tables import ArubaTableParser

    if command not in TABLE_TITLES and command != "show cpuload":
        return None
    try:
        clean = sanitize_cli_output(raw)
    except TerminalOutputLimit as exc:
        result = dict(zip(CAPTURE_METRIC_NAMES, metrics or sanitization_metrics(raw, "")))
        result.update(clean_line_count=None, clean_max_line_length=None,
                      collection_status="terminal_uncertain" if isinstance(exc, TerminalStructureUncertain) else "byte_limit")
        return result
    result = dict(zip(CAPTURE_METRIC_NAMES, metrics or sanitization_metrics(raw, clean)))
    last = raw.rstrip(" \t\r\n").rsplit("\n", 1)[-1]
    result["trailing_prompt"] = bool(len(last) <= 512 and PROMPT.fullmatch(ANSI.sub("", last).strip()))
    result.update(columns=[], segment_count=0, wrap_hint=False)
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
        _, layout = ArubaTableParser.after_title(lines, index)
    except ValueError:
        result["wrap_hint"] = any(ArubaTableParser.is_separator(line)
                                  for line in lines[index + 1:index + 9])
        return result
    result.update(_layout_shape(layout))
    return result


def _natural(value):
    return value if type(value) is int and 0 <= value <= 64_000_000 else None


def _safe_layout(value):
    names = value.get("columns")
    names = names[:MAX_COLUMNS] if isinstance(names, (list, tuple)) else ()
    known = [_NAMES.get(n.lower(), "UNKNOWN_HEADER") if isinstance(n, str) else "UNKNOWN_HEADER" for n in names]
    return {"columns": known, "unknown_header_count": known.count("UNKNOWN_HEADER"),
            "segment_count": _natural(value.get("segment_count")) or 0}


def _conversion_status(parsed, dropped, reason):
    if parsed is None:
        return "not_run"
    if dropped:
        return "partial" if parsed else "failed"
    if reason == "SCHEMA_VALIDATION_FAILED" or (reason == "FIELD_INVALID" and parsed == 0):
        return "failed"
    return "ok"


def public_structure(diag):
    """Reconstruct allowlisted fields even for a cached or untrusted snapshot."""
    from .cli_sanitize import CAPTURE_METRIC_NAMES

    value = diag.structure
    if not isinstance(value, dict):
        if diag.command_key not in TABLE_TITLES and diag.command_key != "show cpuload":
            return None
        value = {}
    reason = diag.reason_code
    rows = _natural(diag.received_row_count)
    declared = _natural(diag.declared_row_count)
    out = {key: _natural(value.get(key)) for key in CAPTURE_METRIC_NAMES}
    for key in ("nul_byte_count", "invalid_utf8_byte_count"):
        if (count := _natural(value.get(key))) is not None:
            out[key] = count
    if (received := _natural(diag.received_bytes)) is not None:
        out["raw_bytes"] = received
    non_ascii, tabs = out["non_ascii_line_count"], out["tab_line_count"]
    out["has_non_ascii_or_tab"] = None if None in (non_ascii, tabs) else bool(non_ascii or tabs)
    ansi, cursors = out["ansi_count"], out["cursor_ansi_count"]
    out["format_ansi_count"] = max(0, ansi - cursors) if None not in (ansi, cursors) else None
    out["trailing_prompt"] = value.get("trailing_prompt") is True
    out["prompt_truncation_suspected"] = value.get("prompt_truncation_suspected") is True
    out.update(_safe_layout(value))
    out["wrap_hint"] = value.get("wrap_hint") is True
    collection = value.get("collection_status")
    if collection not in _COLLECTION:
        collection = "prompt_returned" if diag.source_kind == "ssh" and diag.prompt_status == "matched" else "unconfirmed"
    out["collection_status"] = collection
    parsed = _natural(diag.parsed_record_count)
    dropped = _natural(diag.dropped_row_count)
    raw_rows = _natural(diag.raw_row_count)
    missing = []
    if isinstance(diag.missing_columns, (tuple, list)):
        for label in diag.missing_columns[:MAX_COLUMNS]:
            known = _NAMES.get(label.lower()) if isinstance(label, str) else None
            if known is not None and known not in missing:
                missing.append(known)
    counts = diag.drop_reasons if isinstance(diag.drop_reasons, dict) else {}
    out["stage1"] = {
        "status": ("not_applicable" if diag.command_key == "show cpuload" else
                   "not_run" if diag.dash_block_count is None else "inspected"),
        "dash_block_count": _natural(diag.dash_block_count), "missing_columns": missing,
        "raw_row_count": raw_rows, "boundary_collision_count": _natural(diag.boundary_collision_count),
    }
    if diag.command_key in COUNTED_TABLE_COMMANDS:
        attributed = (diag.source_kind in ("ssh", "synthetic") and diag.prompt_status == "matched"
                      and diag.echo_status != "mismatch"
                      and reason not in ("CLI_RESPONSE_MIXED", "CLI_BOUNDARY_UNCONFIRMED"))
        count = _natural(diag.full_response_footer_count) if attributed else None
        out["stage1"]["full_response_footer_count"] = count
        out["stage1"]["stopped_header_number"] = (
            (_natural(diag.stopped_header_number) or None) if count is not None else None
        )
    nulls = diag.optional_null_reasons if isinstance(diag.optional_null_reasons, dict) else {}
    out["stage2"] = {
        "optional_null_reasons": {k: nulls[k] for k in _NULL_REASONS if _natural(nulls.get(k))},
        "batch_complete": diag.batch_complete if type(diag.batch_complete) is bool else None,
        "parsed_record_count": parsed, "dropped_row_count": dropped,
        "drop_reasons": {code: counts[code] for code in _DROP_REASONS if _natural(counts.get(code))},
        "status": _conversion_status(parsed, dropped, reason),
    }
    out["parsed_rows"] = parsed if parsed is not None else rows
    cause = None
    if (reason == "PROMPT_TRUNCATION_SUSPECTED" or out["prompt_truncation_suspected"]
        or (reason == "TABLE_FOOTER_MISSING" and (out["trailing_prompt"]
            or (diag.source_kind == "ssh" and diag.prompt_status == "matched")))):
        cause = "PROMPT_TRUNCATION_SUSPECTED"
    elif reason == "SCHEMA_VALIDATION_FAILED" or (reason == "FIELD_INVALID" and dropped and parsed == 0):
        cause = "SCHEMA_VALIDATION_FAILED"
    elif reason == "FIELD_INVALID" and diag.command_key == "show cpuload" and rows == 0:
        cause = "ZERO_DATA_ROWS"
    elif reason == "TABLE_TITLE_MISSING" and diag.dash_block_count == 0:
        cause = "NO_DASH_LINE_FOUND"
    elif reason in ("TABLE_HEADER_UNRECOGNIZED", "TABLE_HEADER_MISMATCH"):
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
    if reason in STRUCTURE_REASONS:
        cause = reason
    elif collection == "terminal_uncertain" or reason in ("PAGING_INCOMPLETE", "CLI_BOUNDARY_UNCONFIRMED") and not cause:
        cause = "CAPTURE_INCOMPLETE"
    elif reason == "TABLE_FOOTER_MISSING" and not cause:
        cause = "CAPTURE_INCOMPLETE"
    out["reason_code"] = cause
    from .cli_observation import public_trace
    out["trace"] = public_trace(diag, out)
    return out
