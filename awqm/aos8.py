"""AOS 8 CLI parsers for documented single-line table layout.

These parsers are tested against invented, documentation-shaped fixtures, not
captured production output. A layout mismatch fails closed.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass
import ipaddress
import re
from .cli_response import PARSE_REASON_LABELS, ParseContext, ParseDiagnostics
from .cli_sanitize import sanitize_cli_output
from .cli_tables import (
    ACTIVE_DETAILS_POLICY,
    ASSOCIATION_POLICY,
    DATABASE_LONG_POLICY,
    RADIO_SUMMARY_POLICY,
    TableScanError,
    parse_cli_table,
)
from .model import Radio, number


class ParseError(ValueError):
    def __init__(self, message, *, code="FIELD_INVALID", rows=None, columns=None, diagnostics=None):
        super().__init__(message)
        self.code = code
        self.rows = rows
        self.columns = columns
        self.diagnostics = diagnostics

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

def _parse_policy_table(text, title, required, footer, *, one_of=(), policy, context=None):
    try:
        return parse_cli_table(
            text,
            title=title,
            required=required,
            footer=footer,
            one_of=one_of,
            policy=policy,
            context=context,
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
        raise ParseError("invalid numeric field") from exc
    if number(v,lo,hi) is None:
        raise ParseError("out-of-range measurement")
    return v

def channel_info(s):
    # 80+80 blocks retain their entire raw string for later overlap analysis.
    m=re.fullmatch(r"(\d{1,3})([+\-ES]?)(?:\+\d{1,3}E)?\*?",s)
    if not m or not 1<=int(m[1])<=233:
        raise ParseError("unsupported channel")
    return int(m[1]), {"+":40,"-":40,"E":80,"S":160,"":20}[m[2]] if "E+" not in s else None

def _attach_field_diagnostics(exc, diag):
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
    out=[]
    try:
        for r in parsed.rows:
            mode=r["mode"]
            active=bool(re.match(r"^AP[\^?]?(?:$|:)",mode))
            if not active and not re.match(r"^(?:AM|Spectrum|Disabled|Down|Off|Monitor)(?:$|[:^?])",mode,re.I):
                raise ParseError("unsupported radio mode")
            ch=None; width=None
            if active and ":" in mode:
                ch,width=channel_info(mode.rsplit(":",1)[1])
            # N/A contains a slash itself. Parse complete tokens, not slash fragments.
            token=r"(N/A|NA|[+-]?(?:\d+(?:\.\d*)?|\.\d+)|-)"
            match=re.fullmatch(r"\s*"+token+r"\s*/\s*"+token+r"\s*/\s*"+token+r"\s*",r["nf/u/i"],re.I)
            if not match:
                raise ParseError("NF/U/I triplet missing or malformed")
            nf,u,i=(field_num(v,*limits) for v,limits in zip(match.groups(),((-130,0),(0,100),(0,100))))
            raw_clients=r.get("clients","")
            if raw_clients.upper() not in ("","-","NA","N/A") and not re.fullmatch(r"[0-9]{1,9}",raw_clients):
                raise ParseError("invalid radio client count")
            out.append(dict(name=r["name"],group=r.get("group"),model=r.get("ap type"),ip=ip(r["ip address"]),
                            band=band(r["band"]),mode=mode,channel=ch,width=width,service=active,
                            noise=nf,utilization=u,interference=i,eirp_raw=r["eirp/maxeirp"],
                            td=r.get("td"),tm=r.get("tm"),tc=r.get("tc"),
                            clients=int(raw_clients) if raw_clients.isdecimal() else None))
    except ParseError as exc:
        _attach_field_diagnostics(exc, parsed.diagnostics)
    return out

def inventory(text, *, context: ParseContext | None = None):
    required=("name","group","ap type","ip address","status","switch ip","standby ip")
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
    out=[]
    try:
        for r in parsed.rows:
            out.append(dict(name=r["name"],group=r["group"],model=r["ap type"],
                            ip=ip(r["ip address"]) if r["ip address"] not in ("N/A","-","") else None,
                            mac=mac(r["wired mac address"]) if "wired mac address" in r else None,
                            status=r["status"],flags=r.get("flags"),
                            switch_ip=r["switch ip"],standby_ip=r["standby ip"],serial=r.get("serial #")))
    except ParseError as exc:
        _attach_field_diagnostics(exc, parsed.diagnostics)
    return out

def _legacy_active_bands(row):
    """Band-labelled APs report no physical Radio ID, even for a matching channel."""
    result=[]
    for prefix,radio_band in (("11g","2.4GHz"),("11a","5GHz")):
        value=row.get(prefix+" ch/eirp/maxeirp","")
        count=row.get(prefix+" clients","")
        match=re.fullmatch(r"(?:AP[\^?]?:(?:[\w-]+:)?)?([^/:]+)/([^/]+)/([^/]+)",value)
        if match and re.fullmatch(r"[0-9]{1,9}",count):
            channel,width=channel_info(match[1])
            result.append(dict(band=radio_band,channel=channel,width=width,clients=int(count),
                               eirp=match[2],max_eirp=match[3]))
    return result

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
    )
    if parsed.footer_alias_used:
        parsed.diagnostics.parser_contract = "aos8_active_details_total_alias_v2"
    if "cluster role" not in parsed.columns:
        parsed.diagnostics.parser_contract = "aos8_active_base_v2"
    out=[]
    try:
        if ("cluster role" not in parsed.columns
                and not any(re.fullmatch(r"(?:radio [012] band ch/eirp/maxeirp/clients|11[ag] ch/eirp/maxeirp)", key)
                            for key in parsed.columns)):
            raise ParseError("active radio columns missing", code="TABLE_HEADER_UNRECOGNIZED")
        for r in parsed.rows:
            roles=set(filter(None,re.split(r"[,/\s]+",r.get("cluster role",""))))
            if not roles or not roles<={"A","SA","U","SU"}:
                # No role evidence is not AAC.
                roles=set()
            radios=[]
            for key,val in r.items():
                match=re.match(r"radio (\d+) band ",key)
                if not match or not val:
                    continue
                rm=re.fullmatch(r"AP[\^?]?:(2\.4|5|6)GHz(?:-[^:]+)?:([^/]+)/([^/]+)/([^/]+)/([0-9]{1,9})",val)
                if not rm:
                    continue
                ch,width=channel_info(rm[2])
                radios.append(dict(radio_id=int(match[1]),band=band(rm[1]),channel=ch,width=width,clients=int(rm[5])))
            out.append(dict(name=r["name"],ip=ip(r["ip address"]),roles=sorted(roles),radios=radios,
                            group=r.get("group"),flags=r.get("flags"),outer_ip=r.get("outer ip"),
                            band_radios=_legacy_active_bands(r)))
    except ParseError as exc:
        _attach_field_diagnostics(exc, parsed.diagnostics)
    return out

def associations(text, *, context: ParseContext | None = None):
    parsed=_parse_policy_table(
        text,
        "Association Table",
        ("name","bssid","mac","auth","assoc","essid","flags"),
        r"Num Clients:\s*(\d+)",
        policy=ASSOCIATION_POLICY,
        context=context,
    )
    try:
        return [dict(ap_name=r["name"],bssid=mac(r["bssid"]),client_mac=mac(r["mac"]),ssid=r["essid"],
                     active="A" in r["flags"] and r["assoc"].lower()=="y",
                     authenticated=r["auth"].lower()=="y",flags=r["flags"],
                     association_time=r.get("assoc. time"),phy=r.get("phy"),phy_cap=r.get("phy_cap"),
                     aid=int(r["aid"]) if re.fullmatch(r"[0-9]{1,9}",r.get("aid","")) else None,
                     num_assoc=int(r["num assoc"]) if re.fullmatch(r"[0-9]{1,18}",r.get("num assoc","")) else None) for r in parsed.rows]
    except ParseError as exc:
        _attach_field_diagnostics(exc, parsed.diagnostics)

def cpu_load(text, *, context: ParseContext | None = None):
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
        if context is not None and context.evidence.source == "ssh" and context.evidence.prompt_status != "matched":
            raise ParseError("SSH prompt boundary unconfirmed", code="CLI_BOUNDARY_UNCONFIRMED")
        if not isinstance(text,str) or len(text)>16_000_000:
            raise ParseError("invalid output size",code="RESPONSE_INVALID")
        clean=cleaned(sanitize_cli_output(text,command="show cpuload"))
        percent=r"([0-9]{1,3}(?:\.[0-9]+)?|\.[0-9]+)[ \t]*%"
        matches=list(re.finditer(r"(?im)^[ \t]*user\s+"+percent+r",\s*system\s+"+percent+
                                 r",\s*idle\s+"+percent+r"[ \t]*$",clean))
        if len(matches)!=1:
            raise ParseError("CPU sample missing or ambiguous")
        user,system,idle=(field_num(v,0,100) for v in matches[0].groups())
        if abs(user+system+idle-100)>1.1:
            raise ParseError("CPU percentages inconsistent")
    except ParseError as exc:
        diag.reason_code = exc.code if exc.code in PARSE_REASON_LABELS else "FIELD_INVALID"
        exc.diagnostics = diag
        raise
    diag.received_row_count = 1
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

def merge_radios(snapshots, site="default", max_skew=45):
    """Only map physical radios with unique AP MAC, AAC and matching physical Radio ID.
    Return observations and unresolved evidence. Absence is never treated as Down.
    """
    if not snapshots:
        return [],[]
    newest=max(s.observed_at for s in snapshots)
    # Coordinator supplies individually freshness-checked snapshots.
    fresh=[s for s in snapshots if max_skew is None or newest-s.observed_at<=max_skew]
    # Cross-WLC replication of the same inventory identity is permitted.
    # Conflicting positive identity claims are not. Index once per snapshot
    # rather than scanning all APs for every Radio (large campus tables).
    inventory_by_name={}
    names_by_mac=defaultdict(set)
    ips_by_mac=defaultdict(set)
    local={}
    for s in fresh:
        by_key=defaultdict(list)
        names=Counter()
        ips=Counter()
        macs=Counter()
        for a in s.inventory:
            key=(a["name"],a["ip"])
            wired=a["mac"]
            if not wired:
                continue
            inventory_by_name.setdefault(key,set()).add(wired)
            if a["name"]:
                names_by_mac[wired].add(a["name"])
            if a["ip"]:
                ips_by_mac[wired].add(a["ip"])
            by_key[key].append(wired)
            names[a["name"]]+=1
            ips[a["ip"]]+=1
            macs[wired]+=1
        local[s.controller]=(by_key,names,ips,macs,
                             Counter(a["name"] for a in s.active),
                             Counter(a["ip"] for a in s.active))
    owners={}
    for s in fresh:
        for a in s.active:
            if "A" in a["roles"]:
                owners.setdefault((a["name"],a["ip"]),[]).append((s,a))
    # Reject competing AAC claims for the same physical MAC across name/IP changes.
    physical_owners={}
    for key,claims in owners.items():
        for ident in inventory_by_name.get(key,set()):
            physical_owners.setdefault(ident,[]).extend((s.controller,key) for s,_ in claims)
    result=[]; unresolved=[]
    for s in fresh:
        for r in s.radios:
            if not r["service"]:
                continue
            key=(r["name"],r["ip"])
            macs=inventory_by_name.get(key,set())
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
                                           reason="local AP identity ambiguous or missing"))
                    continue
                # A fresh peer can report the same wired MAC with a different
                # name or IP even without claiming AAC. Withhold until the
                # positive claims agree; a missing IP is not a conflicting IP.
                if len(names_by_mac[wired])!=1 or len(ips_by_mac[wired])!=1:
                    unresolved.append(dict(controller=s.controller,name=r["name"],
                                           reason="cross-controller inventory identity conflict"))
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
                                        radios[0]["clients"],source="aos8-cli-unvalidated",
                                        epoch=f'{s.controller}:{r["band"]}:{r["mode"]}'))
            if why:
                unresolved.append(dict(controller=s.controller,name=r["name"],reason=why))
    counts={}
    for r in result:
        counts[r.radio_id]=counts.get(r.radio_id,0)+1
    for rid,n in counts.items():
        if n>1:
            unresolved.append(dict(radio_id=rid,reason="duplicate physical radio"))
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
