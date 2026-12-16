"""AOS 8 client diagnostics and conservative interval evidence.

Document-shaped parsers are not field-validated on the target firmware. A
successful parse never enables real Airtime automatically.
"""
from dataclasses import dataclass, asdict
import re
from .aos8 import (
    _parse_policy_table,
    cleaned,
    norm,
    mac,
    ip,
    band,
    nullable_measurement,
    compound_fields,
    radio_power,
    channel_info,
    ParseError,
)
from .cli_response import ParseContext
from .cli_detail_tables import detail_table
from .cli_schema import missing, optional_count, required, schema_records
from .cli_tables import BSS_TABLE_POLICY
from .model import delta, number
from .analysis import retry_ratio,client_quality

def client_table(text, *, context: ParseContext | None = None):
    """The final CLI legend confirms the table boundary, not a census of all clients."""
    fields = {"mac", "essid", "bssid", "assoc_state", "tx_pkts", "rx_pkts"}
    with detail_table(text, "Client Table", fields, command="show ap debug client-table",
                      contract="aos8_debug_client_table_v2", context=context) as (rows, diag):
        return schema_records(rows, diag, _client_record,
                              identity=lambda row: (row["mac"].lower(), row["bssid"].lower()))


def _client_record(row, optional):
    client, bssid = mac(required(row["mac"])), mac(required(row["bssid"]))
    health = radio_health = None
    pair = row.get("client health (c/r)")
    if missing(pair):
        health = optional(pair)
        radio_health = optional(pair)
    else:
        token = r"(N/A|NA|Down|-|\*|\d+(?:\.\d+)?|)"
        match = re.fullmatch(token + "/" + token, pair, re.I)
        if match:
            health, radio_health = (optional(value, nullable_measurement, 0, 100) for value in match.groups())
        else:
            optional.reasons["OPTIONAL_FIELD_INVALID"] += 2
    phy = row.get("phy") or row.get("phy type") or row.get("phy_type")
    observed_phy = ({"phy": phy} if isinstance(phy, str)
                    and re.fullmatch(r"(?:802\.11(?:[abgn]|ac|ax|be)|(?:[ag]-)?(?:ht|vht|he|eht)(?:20|40|80|160|320)?)",
                                     phy, re.I | re.ASCII) else {})
    return dict(
        client_mac=client, bssid=bssid, ssid=row["essid"], assoc_state=required(row["assoc_state"]),
        **observed_phy,
        tx_packets=optional(row["tx_pkts"]) if missing(row["tx_pkts"]) else optional_count(row["tx_pkts"]),
        rx_packets=optional(row["rx_pkts"]) if missing(row["rx_pkts"]) else optional_count(row["rx_pkts"]),
        tx_retries=optional(row.get("tx_retries"), optional_count),
        tx_rate=optional(row.get("tx_rate"), nullable_measurement, 0, 100000),
        rx_rate=optional(row.get("rx_rate"), nullable_measurement, 0, 100000),
        ack_snr=optional(row.get("last_ack_snr"), nullable_measurement, -20, 100),
        rx_snr=optional(row.get("last_rx_snr"), nullable_measurement, -20, 100),
        idle_seconds=optional(row.get("idle time"), optional_count), health=health, radio_health=radio_health,
        tx_bytes=optional(row.get("tx_bytes"), optional_count), rx_bytes=optional(row.get("rx_bytes"), optional_count),
        tx_chains=optional(row.get("tx_chains")), rx_chains=optional(row.get("rx_chains")),
        tx_timestamp=optional(row.get("tx_timestamp")), rx_timestamp=optional(row.get("rx_timestamp")),
        row_count_verified=False,
    )


COUNTERS={"Frames Transmitted":"sent","Success With Retry":"retried","Tx Frames Dropped":"dropped",
          "Dropped After Retry":"retry_dropped","Missed ACKs":"missed_ack","Tx Data Frames":"tx_data",
          "Rx Data Frames":"rx_data"}
def station_stats(text):
    lines=cleaned(text).splitlines()
    if sum(norm(x)=="station stats" for x in lines)!=1:raise ParseError("Station Stats missing or ambiguous")
    out={}
    for line in lines:
        for label,key in COUNTERS.items():
            m=re.fullmatch(r"\s*"+re.escape(label)+r"\s+(\d+)\s*",line,re.I)
            if m:
                if key in out:raise ParseError("counter scope ambiguous")
                out[key]=int(m[1])
    if not {"sent","retried"}<=out.keys():raise ParseError("required station counters absent")
    if out["retried"]>out["sent"]:raise ParseError("retry counter inconsistent")
    return out

def bss_table(text, *, context: ParseContext | None = None):
    if context is not None:
        context.local_bss_totals = None
    required=("bss","ess","ip","ch/eirp/max-eirp","type","cur-cl","ap name","fm")
    parsed=_parse_policy_table(
        text,
        "Aruba AP BSS Table",
        required,
        r"Num APs:\s*(\d+)",
        one_of=("phy","band","band/ht-mode/bandwidth"),
        policy=BSS_TABLE_POLICY,
        context=context,
    )
    diag = parsed.diagnostics
    if "phy" in parsed.columns:
        diag.parser_contract = "aos8_bss_pre_8_9_v2"
    else:
        diag.parser_contract = "aos8_bss_8_9_plus_v2"
    result = schema_records(parsed.rows, diag, _bss_record)
    reported = parsed.secondary_totals.get("num_associations")
    row_sum = None
    if not diag.dropped_row_count and all(item["clients"] is not None for item in result):
        row_sum = sum(item["clients"] for item in result)
    if reported is not None:
        diag.secondary_totals_present = True
        if row_sum is not None:
            if row_sum == reported:
                diag.secondary_consistency = "matched"
            else:
                diag.secondary_consistency = "mismatched"
                diag.add_warning("BSS_SECONDARY_TOTAL_MISMATCH")
        else:
            diag.secondary_consistency = "not_comparable"
    elif not diag.secondary_totals_present:
        diag.secondary_totals_present = False
        diag.secondary_consistency = "not_present"
    if context is not None:
        # Converting optional private fields must never invalidate typed observations.
        try:
            difference = row_sum - reported if row_sum is not None and reported is not None else None
            context.local_bss_totals = {
                "consistency": diag.secondary_consistency,
                "row_sum": str(row_sum) if row_sum is not None else None,
                "reported_total": str(reported) if reported is not None else None,
                "difference": str(difference) if difference is not None else None,
            }
        except (ValueError, OverflowError):
            pass
    return result

def _bss_record(row, optional):
    bssid = mac(required(row["bss"]))
    width = None
    if "phy" in row:
        phy = required(row["phy"]).lower()
        if phy not in ("a", "a-ht", "a-vht", "dot11a", "g", "g-ht", "dot11g"):
            raise ParseError("unsupported BSS PHY")
        radio_band = "5GHz" if phy.startswith("a") or phy == "dot11a" else "2.4GHz"
    elif "band" in row:
        radio_band = band(required(row["band"]))
    else:
        parts = required(row["band/ht-mode/bandwidth"]).split("/")
        if len(parts) != 3 or parts[2] not in ("20MHz", "40MHz", "80MHz", "160MHz", "80+80MHz"):
            raise ParseError("unsupported BSS band/width")
        radio_band, width = band(parts[0]), parts[2]
    raw_channel = row["ch/eirp/max-eirp"]
    channel = None
    if missing(raw_channel):
        optional(raw_channel)
    else:
        ch, current, maximum = compound_fields(raw_channel, 3)
        optional.component(current, radio_power)
        optional.component(maximum, radio_power)
        if missing(ch):
            optional(ch)
        else:
            channel, _ = channel_info(ch)
    role_type = required(row["type"]).lower()
    if role_type not in ("ap", "am"):
        raise ParseError("unknown BSS radio type")
    return dict(bssid=bssid, ssid=row["ess"], ap_name=required(row["ap name"]), ip=ip(required(row["ip"])),
                band=radio_band, width=width, channel=channel, forward_mode=row["fm"], role=optional(row.get("cluster")),
                datazone=optional(row.get("datazone")),
                service=role_type == "ap", clients=optional(row.get("cur-cl"), optional_count))


def match_bss(bssid,ssid,bsses,radios):
    """Do not assume BSSID arithmetic or choose one of several same-band radios."""
    matches={(b["ap_name"],b["band"],b["channel"],b["ssid"]) for b in bsses
             if b["bssid"]==bssid and b["service"]}
    if len(matches)!=1:return None
    name,b,ch,s=next(iter(matches))
    if s!=ssid:return None
    ids={r.radio_id for r in radios if r.ap_name==name and r.band==b and r.channel==ch}
    return next(iter(ids)) if len(ids)==1 else None

@dataclass(frozen=True)
class Sample:
    client_mac: str
    radio_id: str
    bssid: str
    ssid: str
    epoch: str
    at: int
    tx: int | None
    rx: int | None
    health: float | None
    snr: float | None
    rate: float | None
    sent: int | None=None
    retried: int | None=None
    valid: bool=True

@dataclass(frozen=True)
class Airtime:
    value: float
    method: str
    scope: str
    start: int
    end: int
    epoch: str
    validated: bool=False

def estimate_payload(groups,duration,validated=False):
    """Byte distribution by rate, not last PHY rate. No overhead included."""
    if validated is not True or number(duration,0.001,3600) is None or not groups:return None
    seconds=0
    for size,rate in groups:
        if isinstance(size,bool) or not isinstance(size,int) or size<0 or number(rate,0.001,100000) is None:return None
        seconds+=size*8/(rate*1_000_000)
    pct=100*seconds/duration
    return pct if 0<=pct<=100 else None

def interval(previous,current):
    key=lambda s:(s.client_mac,s.radio_id,s.bssid,s.ssid,s.epoch)
    if not previous or not current or not previous.valid or not current.valid or key(previous)!=key(current):return None
    duration=current.at-previous.at
    if not 1<=duration<=180:return None
    tx=delta(previous.tx,current.tx,previous.epoch,current.epoch)
    rx=delta(previous.rx,current.rx,previous.epoch,current.epoch)
    if tx is None or rx is None:return None
    sent=delta(previous.sent,current.sent,previous.epoch,current.epoch)
    retried=delta(previous.retried,current.retried,previous.epoch,current.epoch)
    retry=retry_ratio(sent,retried)
    return dict(start=previous.at,end=current.at,active=tx+rx>0,packets=tx+rx,retry=retry)

def overlap(a,b,c,d):
    return max(0,min(b,d)-max(a,c))/max(b-a,d-c) if b>a and d>c else 0

def analyze(previous,current,radio,persistent,baseline=(),airtime=None):
    """One aligned interval; confidence remains limited, never auto-confirm.

    baseline is a tuple of (earlier comparison sample, previous sample,
    current sample) for other clients on the same Radio. Missing evidence
    stays unknown rather than being interpreted as a healthy peer.
    """
    result={"quality":None,"quality_status":"unavailable","activity":"unknown",
        "airtime":None,"airtime_method":"indirect","airtime_scope":None,
        "impact_score":None,"candidate":None,"confidence":"unavailable","verified":False,
        "peer_degraded":None,"peer_comparable":0,"retry":None,"evidence":[]}
    w=interval(previous,current)
    if not w or not current.valid:return result
    result.update(activity="active" if w["active"] else "idle",retry=w["retry"])
    if not w["active"]:
        result["evidence"].append("no_packet_increase")
        return result
    quality,status=client_quality(current.health,current.snr,w["retry"])
    result.update(quality=quality,quality_status=status)
    if (not radio or not radio.valid or radio.radio_id!=current.radio_id or
        abs(radio.observed_at-current.at)>30):
        result["evidence"].append("radio_alignment_unavailable")
        return result
    if (airtime and airtime.validated is True and airtime.method in ("measured","estimated") and
        airtime.epoch==current.epoch and overlap(w["start"],w["end"],airtime.start,airtime.end)>=.8 and
        number(airtime.value,0,100) is not None and airtime.scope in ("tx","rx","whole_interval")):
        result.update(airtime=airtime.value,airtime_method=airtime.method,airtime_scope=airtime.scope)
    seen=set();degraded=0
    for old,p,c in baseline:
        if c.client_mac==current.client_mac or c.client_mac in seen:continue
        if (c.radio_id,c.ssid,c.epoch)!=(current.radio_id,current.ssid,current.epoch):continue
        pw=interval(p,c);bw=interval(old,p)
        if not pw or not bw or not pw["active"] or not bw["active"]:continue
        if abs(c.at-current.at)>30 or overlap(w["start"],w["end"],pw["start"],pw["end"])<.8:continue
        if number(p.health,0,100) is None or number(c.health,0,100) is None:continue
        seen.add(c.client_mac)
        if p.health-c.health>=20 or (pw["retry"] is not None and bw["retry"] is not None and pw["retry"]-bw["retry"]>=15):
            degraded+=1
    result["peer_comparable"]=len(seen)
    result["peer_degraded"]=degraded if seen else None
    if not persistent or radio.utilization<75:
        result["evidence"].append("persistent_congestion_not_observed")
        return result
    result["evidence"].append("persistent_radio_congestion")
    a=result["airtime"]
    whole=result["airtime_scope"]=="whole_interval"
    if a is not None and whole:
        result["evidence"].append("validated_"+result["airtime_method"]+"_occupancy")
        if seen:
            # Only one matching interval established: 50 points for temporal concurrence.
            ar=100 if a>=30 else 50 if a>=15 else 0
            v=100 if degraded>=2 else 50 if degraded==1 else 0
            result["impact_score"]=int(.6*ar+.2*50+.2*v)
        if a>=15 and degraded>=1:
            result["candidate"]="RF01"
            result["confidence"]="medium"
            result["evidence"].append("other_clients_degraded")
    # A validated low whole-interval occupancy is contrary evidence, not
    # permission to fall back to a weaker indicator and accuse the client.
    if result["candidate"] is None and a is None and degraded>=2 and quality is not None and quality<50 and w["retry"] is not None and w["retry"]>=25:
        result.update(candidate="RF03",confidence="low")
        result["evidence"].append("active_packets_high_retry_low_quality_peer_degradation")
    return result
