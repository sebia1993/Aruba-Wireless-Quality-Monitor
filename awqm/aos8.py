"""AOS 8 CLI parsers for documented single-line table layout.

These parsers are tested against invented, documentation-shaped fixtures, not
captured production output. A layout mismatch fails closed.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
import ipaddress
from math import isfinite
import re
from .cli_response import PARSE_REASON_LABELS, ParseContext, ParseDiagnostics
from .cli_sanitize import PROMPT, normalize_terminal_body, sanitize_cli_output
from .cli_schema import ParseError, missing, optional_count, required, schema_records
from .cli_tables import (
    ACTIVE_DETAILS_POLICY,
    ASSOCIATION_POLICY,
    DATABASE_LONG_POLICY,
    RADIO_SUMMARY_POLICY,
    TableScanError,
    command_boundary_reason,
    parse_cli_table,
)
from .model import Radio, number
from .rf_units import RF_INTERFERENCE_PERCENT, RF_NOISE_DBM, RF_UTILIZATION_PERCENT
from .service_ap_scope import is_service_radio, wips_inventory_keys, wips_inventory_macs


ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
MAC = re.compile(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}")
FAIL = re.compile(r"(?im)^\s*(?:%\s*(?:invalid|incomplete|ambiguous|error|permission)|"
                  r"(?:%\s*)?(?:not authorized|authorization failed|unrecognized command|"
                  r"permission denied|access denied|unknown command|command not found|"
                  r"invalid command|error:))")

def cleaned(text):
    if not isinstance(text,str) or len(text)>16_000_000:
        raise ParseError("invalid output size", code="RESPONSE_INVALID")
    text=ANSI.sub("",text).replace("\r\n","\n").replace("\r","\n")
    if not text.strip():
        raise ParseError("empty response", code="RESPONSE_EMPTY")
    if FAIL.search(text):
        raise ParseError("CLI error", code="CLI_ERROR_RESPONSE")
    if re.search(r"(?im)^[ \t]*--[ \t]*more[ \t]*--[ \t]*$",text) or "\x08" in text:
        raise ParseError("incomplete paging", code="PAGING_INCOMPLETE")
    return text

def norm(s):
    return re.sub(r"\s+"," ",s.strip()).lower()

def _parse_policy_table(text, title, required, footer, *, one_of=(), policy, context=None, validate_layout=None):
    try:
        return parse_cli_table(
            text,
            title=title,
            required=required,
            footer=footer,
            one_of=one_of,
            policy=policy,
            context=context,
            validate_layout=validate_layout,
        )
    except TableScanError as exc:
        raise ParseError(
            str(exc),
            code=exc.code,
            rows=exc.diagnostics.received_row_count,
            columns=exc.diagnostics.header_column_count,
            diagnostics=exc.diagnostics,
        ) from None

def table(text, title, required, footer, *, one_of=(), policy=None, context=None):
    """Parse aligned CLI columns by separator offsets, including blank fields."""
    if policy is not None:
        return _parse_policy_table(
            text, title, required, footer, one_of=one_of, policy=policy, context=context
        ).rows
    lines=cleaned(text).splitlines()
    titles=[i for i,line in enumerate(lines) if norm(line)==norm(title)]
    if not titles:
        raise ParseError("table missing", code="TABLE_TITLE_MISSING")
    if len(titles)>1:
        raise ParseError("table ambiguous", code="TABLE_TITLE_AMBIGUOUS")
    start=titles[0]
    found=None
    header_columns=None
    for i in range(start+1,min(start+8,len(lines)-1)):
        if not re.fullmatch(r"\s*-+(?:\s+-+)+\s*",lines[i+1]):
            continue
        spans=[m.start() for m in re.finditer(r"-+",lines[i+1])]
        header_columns=len(spans)
        cols=[norm(lines[i][a:b]) for a,b in zip(spans,spans[1:]+[None])]
        if ("" not in cols and len(cols)==len(set(cols)) and set(required)<=set(cols)
                and (not one_of or len(set(cols).intersection(one_of))==1)):
            found=(i+2,spans,cols)
            break
    if not found:
        raise ParseError("required columns missing or wrapped header", code="TABLE_HEADER_UNRECOGNIZED",
                         columns=header_columns)
    pos,spans,cols=found
    rows=[]
    total=None
    ended=False
    for line in lines[pos:]:
        if not line.strip():
            continue
        count=re.fullmatch(footer,line.strip(),re.I)
        if count:
            if total is not None:
                raise ParseError("ambiguous footer", code="TABLE_FOOTER_AMBIGUOUS", rows=len(rows), columns=len(cols))
            total=int(count.group(1))
            ended=True
            continue
        if re.match(r"^\s*(?:NF:|TD:|TD/TM/TC|Flags:|Mode:|AP followed|Cluster Role:|Channel (?:flags|followed)|PHY Details:)",line,re.I):
            ended=True
        if ended:
            continue
        if re.fullmatch(r"\s*-+(?:\s+-+)*\s*",line):
            raise ParseError("unexpected separator", code="TABLE_ROW_LAYOUT", rows=len(rows), columns=len(cols))
        vals=[line[a:b].strip() for a,b in zip(spans,spans[1:]+[None])]
        row=dict(zip(cols,vals))
        if not row[cols[0]]:
            raise ParseError("invalid or wrapped data row", code="TABLE_ROW_LAYOUT", rows=len(rows), columns=len(cols))
        rows.append(row)
    if total is None:
        raise ParseError("missing footer", code="TABLE_FOOTER_MISSING", rows=len(rows), columns=len(cols))
    if total!=len(rows):
        raise ParseError("row-count mismatch", code="TABLE_ROW_COUNT_MISMATCH", rows=len(rows), columns=len(cols))
    return rows

def ip(s):
    try:
        return str(ipaddress.ip_address(s))
    except ValueError as exc:
        raise ParseError("invalid IP field") from exc

def mac(s):
    if not MAC.fullmatch(s):
        raise ParseError("invalid MAC field")
    return s.lower()

def band(s):
    s=s.strip().lower().removesuffix("ghz").rstrip()
    s={"dot11a":"5","dot11g":"2.4"}.get(s,s)
    if s not in ("2.4","5","6"):
        raise ParseError("unknown radio band")
    return s+"GHz"

def field_num(s,lo,hi):
    if s.strip().upper() in ("N/A","NA","-",""):
        return None
    try:
        v=float(s)
    except ValueError as exc:
        raise ParseError("invalid numeric field", drop_reason="INVALID_NUMERIC_CAST") from exc
    if number(v,lo,hi) is None:
        raise ParseError("out-of-range measurement", drop_reason="INVALID_NUMERIC_CAST")
    return v

def nullable_measurement(value, lo, hi):
    return None if missing(value) else field_num(value, lo, hi)


def compound_fields(value, count):
    """Separate slash-delimited measurements while keeping the N/A token intact."""
    normal = re.sub(r"(?<![^\s/])N/A(?![^\s/])", "NA", value, flags=re.I)
    parts = tuple(part.strip() for part in normal.split("/"))
    if len(parts) != count:
        raise ParseError("invalid compound measurement", drop_reason="INVALID_NUMERIC_CAST")
    return parts


def radio_power(value):
    if missing(value):
        return None
    if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", value):
        raise ParseError("invalid radio power", drop_reason="INVALID_NUMERIC_CAST")
    if not isfinite(float(value)):
        raise ParseError("out-of-range radio power", drop_reason="INVALID_NUMERIC_CAST")
    return value


def channel_info(s):
    # 80+80 blocks retain their entire raw string for later overlap analysis.
    m=re.fullmatch(r"(\d{1,3})([+\-ES]?)(?:\+\d{1,3}E)?\*?",s)
    if not m or not 1<=int(m[1])<=233:
        raise ParseError("unsupported channel")
    return int(m[1]), {"+":40,"-":40,"E":80,"S":160,"":20}[m[2]] if "E+" not in s else None

def _attach_field_diagnostics(exc, diag):
    diag.batch_complete = False
    diag.reason_code = exc.code if exc.code in PARSE_REASON_LABELS else "FIELD_INVALID"
    exc.diagnostics = diag
    if exc.rows is None:
        exc.rows = diag.received_row_count
    if exc.columns is None:
        exc.columns = diag.header_column_count
    raise exc

def radio_summary(text, *, context: ParseContext | None = None):
    required=("name","ip address","band","mode","eirp/maxeirp","nf/u/i")
    parsed=_parse_policy_table(
        text,
        "APs Radios information",
        required,
        r"Total Radios:\s*(\d+)",
        policy=RADIO_SUMMARY_POLICY,
        context=context,
    )
    return schema_records(parsed.rows, parsed.diagnostics, _radio_record)


def _radio_record(row, optional):
    mode = row["mode"]
    if not mode:
        raise ParseError("radio mode empty", drop_reason="REQUIRED_FIELD_EMPTY")
    active = bool(re.match(r"^AP[\^?]?(?:$|:)", mode))
    if not active and not re.match(r"^(?:AM|Spectrum|Disabled|Down|Off|Monitor)(?:$|[:^?])", mode, re.I):
        raise ParseError("unsupported radio mode")
    channel = width = None
    if active:
        raw_channel = mode.rsplit(":", 1)[1] if ":" in mode else None
        if missing(raw_channel):
            optional(raw_channel)
        else:
            channel, width = channel_info(raw_channel)
    triplet = row["nf/u/i"]
    if missing(triplet):
        nf, utilization, interference = (optional(triplet) for _ in range(3))
    else:
        # Treat N/A as a whole token even though the separator itself is a slash.
        token = r"(N/A|NA|Down|[+-]?(?:\d+(?:\.\d*)?|\.\d+)|-|\*|)"
        match = re.fullmatch(r"\s*" + token + r"\s*/\s*" + token + r"\s*/\s*" + token + r"\s*", triplet, re.I)
        if not match:
            raise ParseError("invalid RF triplet", drop_reason="INVALID_NUMERIC_CAST")
        nf, utilization, interference = (
            optional(value) if missing(value) else field_num(value, *bounds)
            for value, bounds in zip(match.groups(), (RF_NOISE_DBM[1], RF_UTILIZATION_PERCENT[1], RF_INTERFERENCE_PERCENT[1]))
        )
    power = row["eirp/maxeirp"]
    if not missing(power):
        for item in compound_fields(power, 2):
            optional.component(item, radio_power)
    return dict(name=required(row["name"]), group=optional.text(row.get("group")), model=optional(row.get("ap type")),
                ip=ip(required(row["ip address"])), band=band(required(row["band"])), mode=mode,
                channel=channel, width=width, service=active, noise=nf, utilization=utilization,
                interference=interference, eirp_raw=optional(power), td=optional(row.get("td")),
                tm=optional(row.get("tm")), tc=optional(row.get("tc")),
                clients=optional(row.get("clients"), optional_count), clients_reported="clients" in row)


def inventory(text, *, context: ParseContext | None = None):
    required=("name","ip address","status")
    if context is not None and context.evidence.command_key == DATABASE_LONG_POLICY.command_key:
        required += ("wired mac address",)
    parsed=_parse_policy_table(
        text,
        "AP Database",
        required,
        r"Total APs:\s*(\d+)",
        policy=DATABASE_LONG_POLICY,
        context=context,
    )
    if "wired mac address" not in parsed.columns:
        parsed.diagnostics.parser_contract = "aos8_database_base_v2"
    return schema_records(parsed.rows, parsed.diagnostics, _inventory_record)


_UPTIME_PART = re.compile(r"([0-9]{1,12})\s*([dhms])", re.I)
_UPTIME_TEXT = re.compile(
    r"[0-9]{1,12}\s*[dhms](?:(?:\s*:\s*|\s*)[0-9]{1,12}\s*[dhms]){0,3}", re.I
)
_AP_DB_STATE = re.compile(r"^(up|down)(?:\s|$)", re.I)


def parse_uptime_seconds(raw) -> int | None:
    """Parse ArubaOS 8 AP uptime strings (e.g. 'Up 12d:3h:4m:5s', '5m:12s', 'Up 45s') into integer seconds.

    Returns None when status is Down, missing, or lacks a duration (backward-compatible with
    fixtures and firmware that do not report Uptime; never raises ParseError).
    """
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s or len(s) > 128 or missing(s):
        return None
    state = _AP_DB_STATE.match(s)
    if state:
        if state[1].lower() == "down":
            return None
        s = s[state.end():].strip()
    if not _UPTIME_TEXT.fullmatch(s):
        return None
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    total = 0
    seen = set()
    for val_s, unit in _UPTIME_PART.findall(s):
        u = unit.lower()
        if u in seen:
            return None
        seen.add(u)
        total += int(val_s) * units[u]
    return total


def _inventory_record(row, optional):
    address = row["ip address"]
    wired = row.get("wired mac address")
    if missing(row["status"]) and row["status"].lower() != "down":
        raise ParseError("AP status empty", drop_reason="REQUIRED_FIELD_EMPTY")
    status = row["status"]
    state = _AP_DB_STATE.match(status)
    state_normalized = state[1].upper() if state else "UNKNOWN"
    uptime = parse_uptime_seconds(status) if state_normalized == "UP" else None
    return dict(name=required(row["name"]), group=optional.text(row.get("group")), model=optional(row.get("ap type")),
                ip=optional(address, ip), mac=optional(wired, mac), status=row["status"], flags=row.get("flags"),
                switch_ip=optional(row.get("switch ip"), ip), standby_ip=optional(row.get("standby ip"), ip),
                serial=optional(row.get("serial #")), state_normalized=state_normalized,
                db_flags=row.get("flags"), uptime_seconds=uptime,
                uptime_source="database_status" if uptime is not None else None)


def _legacy_active_bands(row, optional):
    """A band-labelled column identifies no physical radio slot."""
    bands = []
    for prefix, radio_band in (("11g", "2.4GHz"), ("11a", "5GHz")):
        column = prefix + " ch/eirp/maxeirp"
        if column not in row:
            continue
        value = row[column]
        if missing(value):
            optional(value)
            continue
        if re.match(r"^(?:AM|Spectrum|Disabled|Off|Monitor)(?:$|[:^?])", value, re.I):
            continue
        value = re.sub(r"^AP[\^?]?:(?:[\w.-]+:)?", "", value, flags=re.I)
        raw_channel, current, maximum = compound_fields(value, 3)
        eirp, max_eirp = optional.component(current, radio_power), optional.component(maximum, radio_power)
        count = optional(row.get(prefix + " clients"), optional_count)
        if missing(raw_channel):
            optional(raw_channel)
            continue
        channel, width = channel_info(raw_channel)
        bands.append(dict(band=radio_band, channel=channel, width=width,
                          clients=count, eirp=eirp, max_eirp=max_eirp))
    return bands


def _active_layout(columns, _required):
    return "cluster role" in columns or any(
        re.fullmatch(r"(?:radio [012] band ch/eirp/maxeirp/clients|11[ag] ch/eirp/maxeirp)", key)
        for key in columns
    )


def active_details(text, *, context: ParseContext | None = None):
    required=("name","ip address")
    if context is not None and context.evidence.command_key == ACTIVE_DETAILS_POLICY.command_key:
        required += ("cluster role",)
    parsed=_parse_policy_table(
        text,
        "Active AP Table",
        required,
        r"Num APs:\s*(\d+)",
        policy=ACTIVE_DETAILS_POLICY,
        context=context,
        validate_layout=_active_layout,
    )
    if parsed.footer_alias_used:
        parsed.diagnostics.parser_contract = "aos8_active_details_total_alias_v2"
    if "cluster role" not in parsed.columns:
        parsed.diagnostics.parser_contract = "aos8_active_base_v2"
    return schema_records(parsed.rows, parsed.diagnostics, _active_record)


def _active_record(row, optional):
    roles = set(filter(None, re.split(r"[,/\s]+", row.get("cluster role", ""))))
    if not roles <= {"A", "SA", "U", "SU"}:
        roles.clear()
    radios = []
    for key, value in row.items():
        slot = re.fullmatch(r"radio ([012]) band ch/eirp/maxeirp/clients", key)
        if not slot:
            continue
        if missing(value):
            optional(value)
            continue
        # AM/mesh/disabled slots are not AP service evidence.
        if not re.match(r"^AP[\^?]?:", value):
            continue
        match = re.fullmatch(r"AP[\^?]?:(2\.4|5|6)GHz(?:-[^:]+)?:(.+)", value, re.I)
        if not match:
            raise ParseError("invalid service radio field")
        raw_channel, current, maximum, raw_clients = compound_fields(match[2], 4)
        optional.component(current, radio_power)
        optional.component(maximum, radio_power)
        clients = optional(raw_clients, optional_count)
        if missing(raw_channel):
            optional(raw_channel)
            continue
        channel, width = channel_info(raw_channel)
        radios.append(dict(radio_id=int(slot[1]), band=band(match[1]), channel=channel, width=width,
                           clients=clients))
    uptime = parse_uptime_seconds(row.get("uptime"))
    return dict(name=required(row["name"]), ip=ip(required(row["ip address"])),
                roles=sorted(roles), radios=radios, group=optional.text(row.get("group")), flags=row.get("flags"),
                outer_ip=optional(row.get("outer ip"), ip), band_radios=_legacy_active_bands(row, optional),
                active_flags=row.get("flags"), uptime_seconds=uptime,
                uptime_source="active_uptime" if uptime is not None else None)


def associations(text, *, context: ParseContext | None = None):
    parsed=_parse_policy_table(
        text,
        "Association Table",
        ("name","bssid","mac","auth","assoc","essid","flags"),
        r"Num Clients:\s*(\d+)",
        policy=ASSOCIATION_POLICY,
        context=context,
    )
    return schema_records(parsed.rows, parsed.diagnostics, _association_record)


def _association_record(row, optional):
    auth, assoc = row["auth"].lower(), row["assoc"].lower()
    if auth not in ("y", "n") or assoc not in ("y", "n"):
        raise ParseError("unknown association status",
                         drop_reason="REQUIRED_FIELD_EMPTY" if missing(auth) or missing(assoc) else "INVALID_FIELD_FORMAT")
    return dict(ap_name=required(row["name"]), bssid=mac(required(row["bssid"])),
                client_mac=mac(required(row["mac"])), ssid=row["essid"],
                active="A" in row["flags"] and assoc == "y", authenticated=auth == "y",
                flags=row["flags"], association_time=optional(row.get("assoc. time")), phy=optional(row.get("phy")),
                phy_cap=optional(row.get("phy_cap")), aid=optional(row.get("aid"), optional_count),
                num_assoc=optional(row.get("num assoc"), optional_count))


def cpu_load(text, *, context: ParseContext | None = None):
    from .cli_display import TerminalOutputLimit, TerminalStructureUncertain

    diag = (
        context.diagnostics
        if context is not None
        else ParseDiagnostics(command_key="show cpuload", source_kind="legacy", field_validated=False)
    )
    diag.parser_contract = "aos8_cpuload_v1"
    if not diag.command_key:
        diag.command_key = "show cpuload"
    diag.field_validated = False
    try:
        reason = command_boundary_reason(context, ("show cpuload",))
        if reason is not None:
            raise ParseError("CPU command boundary unconfirmed", code=reason)
        if not isinstance(text,str) or len(text)>16_000_000:
            raise ParseError("invalid output size",code="RESPONSE_INVALID")
        try:
            clean=cleaned(normalize_terminal_body(text) if context is not None and context.evidence.source == "ssh" else
                          sanitize_cli_output(text,command="show cpuload"))
        except TerminalStructureUncertain:
            diag.structure = dict(diag.structure or {}, terminal_uncertain=True, collection_status="terminal_uncertain")
            raise ParseError("uncertain terminal edit", code="CAPTURE_INCOMPLETE") from None
        except TerminalOutputLimit:
            raise ParseError("terminal output size limit", code="RESPONSE_INVALID") from None
        # A command or a prompt left in the body contradicts the CPU sample's scope.
        for line in clean.splitlines():
            if PROMPT.match(line) or re.match(r"^[ \t]*show\s+", line, re.I):
                raise ParseError("foreign command in CPU response", code="CLI_RESPONSE_MIXED")
        samples = re.findall(r"(?im)^[ \t]*user\b[^\n]*$", clean)
        diag.received_row_count = len(samples)
        diag.parsed_record_count = 0 if samples else None
        diag.dropped_row_count = len(samples)
        diag.drop_reasons = {"INVALID_NUMERIC_CAST": len(samples)} if samples else {}
        percent=r"([0-9]{1,3}(?:\.[0-9]+)?|\.[0-9]+)[ \t]*%"
        matches=list(re.finditer(r"(?im)^[ \t]*user[ \t]+"+percent+r",[ \t]*system[ \t]+"+percent+
                                 r",[ \t]*idle[ \t]+"+percent+r"[ \t]*$",clean))
        if len(samples)!=1 or len(matches)!=1:
            raise ParseError("CPU sample missing or ambiguous")
        user,system,idle=(field_num(v,0,100) for v in matches[0].groups())
        if abs(user+system+idle-100)>1.1:
            raise ParseError("CPU percentages inconsistent")
    except ParseError as exc:
        diag.batch_complete = False
        diag.reason_code = exc.code if exc.code in PARSE_REASON_LABELS else "FIELD_INVALID"
        exc.diagnostics = diag
        raise
    diag.received_row_count = 1
    diag.batch_complete = True
    diag.parsed_record_count = 1
    diag.dropped_row_count = 0
    diag.drop_reasons = {}
    diag.reason_code = None
    return round(100-idle,2)

@dataclass(frozen=True)
class ControllerSnapshot:
    controller: str
    observed_at: int
    inventory: list
    active: list
    radios: list
    associations: list | None = None
    inventory_at: int | None = None
    anchor_at: int | None = None
    association_at: int | None = None
    field_tag: str | None = None
    field_until: int | None = None
    field_connection: str = ""
    field_profile: str = "safe"
    radio_interval: int = 60
    assoc_interval: int = 120
    bss_interval: int = 300
    # Internal response identity; never part of the persisted/public Radio row.
    _radio_capture_key: str | None = field(default=None, repr=False, compare=False)

def merge_radios(snapshots, site="default", max_skew=45, *, identity_only=()):
    """Only map physical radios with unique AP MAC, AAC and matching physical Radio ID.
    Callers may supply independently freshness-checked peer inventory/AAC
    tables for conflict detection. Only complete snapshots can produce radios.
    Return observations and unresolved evidence. Absence is never treated as Down.
    """
    if not snapshots:
        return [],[]
    newest=max(s.observed_at for s in snapshots)
    # Coordinator supplies individually freshness-checked snapshots.
    fresh=[s for s in snapshots if max_skew is None or newest-s.observed_at<=max_skew]
    complete_names = {s.controller for s in fresh}
    identity_sources = fresh + [s for s in identity_only if s.controller not in complete_names]
    # Cross-WLC replication of the same inventory identity is permitted.
    # Conflicting positive identity claims are not. Index once per snapshot
    # rather than scanning all APs for every Radio (large campus tables).
    inventory_by_name={}
    names_by_mac=defaultdict(set)
    ips_by_mac=defaultdict(set)
    ips_by_name=defaultdict(set)
    names_by_ip=defaultdict(set)
    local={}
    for s in identity_sources:
        by_key=defaultdict(list)
        names=Counter()
        ips=Counter()
        macs=Counter()
        for a in s.inventory:
            name,address=a["name"],a["ip"]
            key=(name,address)
            # Missing MACs still make positive name/IP claims. Count local
            # rows before considering which rows can supply a physical ID.
            if name:
                names[name]+=1
            if address:
                ips[address]+=1
            if name and address:
                ips_by_name[name].add(address)
                names_by_ip[address].add(name)
            wired=a["mac"]
            if not wired:
                continue
            inventory_by_name.setdefault(key,set()).add(wired)
            if a["name"]:
                names_by_mac[wired].add(a["name"])
            if a["ip"]:
                ips_by_mac[wired].add(a["ip"])
            by_key[key].append(wired)
            macs[wired]+=1
        local[s.controller]=(by_key,names,ips,macs,
                             Counter(a["name"] for a in s.active),
                             Counter(a["ip"] for a in s.active))
    owners={}
    for s in identity_sources:
        for a in s.active:
            if "A" in a["roles"]:
                name,address=a["name"],a["ip"]
                owners.setdefault((name,address),[]).append((s,a))
                if name and address:
                    ips_by_name[name].add(address)
                    names_by_ip[address].add(name)
    # Reject competing AAC claims for the same physical MAC across name/IP changes.
    physical_owners={}
    for key,claims in owners.items():
        for ident in inventory_by_name.get(key,set()):
            physical_owners.setdefault(ident,[]).extend((s.controller,key) for s,_ in claims)
    wips_macs=wips_inventory_macs(identity_sources)
    result=[]; unresolved=[]
    for s in fresh:
        wips_keys=wips_inventory_keys(s)
        for r in s.radios:
            if not is_service_radio(r):
                continue
            key=(r["name"],r["ip"])
            macs=inventory_by_name.get(key,set())
            # Apply the hardware exclusion to reconciled physical identities,
            # including replicated peer inventory. Do not consult the AP name
            # or the model in a Radio row. Ambiguity is still not a service row.
            if key in wips_keys or (len(macs)==1 and not macs.isdisjoint(wips_macs)):
                continue
            claims=owners.get(key,[])
            why=None
            if len(macs)!=1:
                why="inventory identity ambiguous"
            elif len(claims)!=1 or len(physical_owners.get(next(iter(macs)),()))!=1:
                why="AAC unknown or conflicting"
            elif claims[0][0].controller!=s.controller:
                # A standby/UAC observation is not a second physical radio.
                continue
            elif not key[0] or not key[1]:
                why="local AP identity missing"
            else:
                wired=next(iter(macs))
                by_key,names,ips,local_macs,active_names,active_ips=local[s.controller]
                # The AAC source itself must corroborate the target. A
                # peer inventory cannot fill a missing local identity.
                if (by_key.get(key)!=[wired] or names[key[0]]!=1
                        or ips[key[1]]!=1 or local_macs[wired]!=1
                        or active_names[key[0]]!=1 or active_ips[key[1]]!=1):
                    unresolved.append(dict(controller=s.controller,name=r["name"],
                                           reason="local AP identity ambiguous or missing",
                                           band=r["band"],channel=r["channel"],mode=r["mode"],
                                           utilization=r["utilization"],interference=r["interference"],
                                           noise=r["noise"],clients=r.get("clients"),observed_at=s.observed_at))
                    continue
                # A fresh peer can report the same wired MAC with a different
                # name or IP even without claiming AAC. Withhold until the
                # positive claims agree; a missing IP is not a conflicting IP.
                if (len(names_by_mac[wired])!=1 or len(ips_by_mac[wired])!=1
                        or len(ips_by_name[key[0]])!=1 or len(names_by_ip[key[1]])!=1):
                    unresolved.append(dict(controller=s.controller,name=r["name"],
                                           reason="cross-controller inventory identity conflict",
                                           band=r["band"],channel=r["channel"],mode=r["mode"],
                                           utilization=r["utilization"],interference=r["interference"],
                                           noise=r["noise"],clients=r.get("clients"),observed_at=s.observed_at))
                    continue
                radios=[x for x in claims[0][1]["radios"] if x["band"]==r["band"] and x["channel"]==r["channel"]]
                if len(radios)!=1:
                    why="physical radio identity ambiguous"
                else:
                    a=site+":"+next(iter(macs))
                    rid=radios[0]["radio_id"]
                    # Reject multiple summary rows that would map to the same radio below.
                    result.append(Radio(a+":"+str(rid),a,r["name"],s.controller,r["band"],r["channel"],
                                        s.observed_at,r["utilization"],r["interference"],r["noise"],
                                        r.get("clients") if r.get("clients_reported") else radios[0]["clients"],
                                        source="aos8-cli-unvalidated",
                                        client_count_basis="radio_summary" if r.get("clients_reported") else "active_fallback",
                                        epoch=f'{s.controller}:{r["band"]}:{r["mode"]}'))
            if why:
                unresolved.append(dict(controller=s.controller,name=r["name"],reason=why,
                                       band=r["band"],channel=r["channel"],mode=r["mode"],
                                       utilization=r["utilization"],interference=r["interference"],
                                       noise=r["noise"],clients=r.get("clients"),observed_at=s.observed_at))
    counts={}
    by_rid={}
    for r in result:
        counts[r.radio_id]=counts.get(r.radio_id,0)+1
        by_rid.setdefault(r.radio_id,r)
    for rid,n in counts.items():
        if n>1:
            sample=by_rid[rid]
            unresolved.append(dict(radio_id=rid,reason="duplicate physical radio",
                                   controller=sample.controller,name=sample.ap_name,
                                   band=sample.band,channel=sample.channel,
                                   utilization=sample.utilization,interference=sample.interference,
                                   noise=sample.noise,clients=sample.clients,observed_at=sample.observed_at))
    return [r for r in result if counts[r.radio_id]==1],unresolved

def merge_associations(snapshots,max_skew=45):
    if not snapshots:
        return {},{}
    newest=max(s.observed_at for s in snapshots)
    return merge_association_tables(s.associations for s in snapshots if s.associations is not None
                                    and (max_skew is None or newest-s.observed_at<=max_skew))

def merge_association_tables(tables):
    candidates={}
    for table in tables:
        for a in table:
            if a["active"]:
                candidates.setdefault(a["client_mac"],[]).append(a)
    active={}; conflicts={}
    for client,rows in candidates.items():
        if len({(r["ap_name"],r["bssid"],r["ssid"]) for r in rows})==1:
            active[client]=rows[0]
        else:
            conflicts[client]=rows
    return active,conflicts
