"""Convert local parsed Aruba rows to an opaque AP detail vocabulary.

The required binding map is supplied by the live integration only after
physical AP, controller, BSS and association epochs have been independently
cross-checked. Presence in either single CLI table is insufficient.
"""
from collections.abc import Mapping
from dataclasses import dataclass, field
import hmac
import json
import re

from .aos8 import mac
from .ap_detail_evidence import AP, Channel, Neighbor, RFFrame, Sample


@dataclass(frozen=True)
class ClientBinding:
    radio: str
    association_epoch: str
    kind: str = "unknown"
    realm_account: str | None = None
    expected_state: str = "associated"
    ssid: str | None = field(default=None,repr=False)


@dataclass(frozen=True)
class Bindings:
    ap: AP
    controller: str
    source_epoch: str
    received_at: int
    identity_at: int
    stations: Mapping
    direction: str | None
    identity_max_skew: int


def _token(secret, area, *parts):
    if type(secret) is not bytes or len(secret)<32:
        raise ValueError("a process-scoped key of at least 32 bytes is required")
    payload=json.dumps([area,*parts],ensure_ascii=False,separators=(",",":")).encode()
    return hmac.digest(secret,payload,"sha256").hex()[:32]


def projection(rows, binding, secret):
    """Map only explicit conventions. The desktop AP convention is not site calibration."""
    if not (binding.controller and binding.source_epoch
            and type(binding.received_at) is type(binding.identity_at) is type(binding.identity_max_skew) is int
            and binding.received_at>=0 and binding.identity_at>=0
            and 0<=abs(binding.received_at-binding.identity_at)<=binding.identity_max_skew<=60
            and len(rows)<=1000 and len(binding.stations)<=1000):
        return (),False
    out=[]
    valid=True
    ap=binding.ap
    for row in rows:
        try:
            client,bss=mac(row.get("client_mac","")),mac(row.get("bssid",""))
        except (TypeError, ValueError, AttributeError):
            valid=False
            continue
        match=binding.stations.get((client,bss))
        if (type(match) is not ClientBinding or not match.radio or not match.association_epoch
                or str(row.get("assoc_state","")).casefold()!=match.expected_state.casefold()):
            valid=False
            continue
        direction=binding.direction
        calibrated=direction in {"tx_down","rx_down"}
        down,up=(row.get("tx_bytes"),row.get("rx_bytes")) if direction in {"tx_down","aos8_ap"} else (
            (row.get("rx_bytes"),row.get("tx_bytes")) if direction=="rx_down" else (None,None))
        kind = match.kind if match.kind in {"personal","shared","machine"} else "unknown"
        account = (_token(secret,"identity",ap.group,match.realm_account)
                   if kind=="personal" and match.realm_account else None)
        if kind=="personal" and account is None:
            kind="unknown"
        out.append(Sample(
            ap, match.radio, _token(secret,"bss",ap.group,bss), _token(secret,"station",ap.group,client),
            _token(secret,"association",ap.group,bss,client,match.association_epoch),
            _token(secret,"counter-source",ap.group,binding.controller,binding.source_epoch,direction),
            binding.received_at,down,up,bytes_verified=calibrated,ap_byte_counters=direction=="aos8_ap",
            account_kind=kind,account_key=account,
            tx_packets=row.get("tx_packets"),rx_packets=row.get("rx_packets"),tx_retries=row.get("tx_retries"),
            tx_phy_mbps=row.get("tx_rate"),rx_phy_mbps=row.get("rx_rate"),ssid=match.ssid))
    return tuple(out),valid


_RADIO=re.compile(r"(2\.4GHz|5GHz|6GHz)/([0-9]{1,3})([+ES-]?)/(20|40|80|160|320)MHz/[A-Za-z0-9-]{1,12}")
def monitor_rows(rows, frame: RFFrame, secret, managed, *, seen_times):
    """D06 normalizer; a row's opaque tick pair is not an absolute observation time."""
    if len(rows)>4096 or len(managed)>50_000:
        raise ValueError("invalid monitor or inventory row count")
    observed=[]
    managed_keys=frozenset(_token(secret,"site-bssid",mac(bss)) for bss in managed)
    for row in rows:
        bss=mac(row["bssid"])
        width,second=None,None
        parsed=_RADIO.fullmatch(row.get("radio_raw",""))
        if parsed and parsed[1]==row.get("band") and int(parsed[2])==row.get("channel"):
            width=int(parsed[4])
            second=parsed[3] if parsed[3] in {"+","-"} else None
        ch=Channel(row.get("band"),row.get("channel"),width,second)
        detected=seen_times.get(bss)
        observed.append(Neighbor(frame.ap,frame.radio,_token(secret,"site-bssid",bss),
                                 detected if type(detected) is int else None,ch,row.get("curr_snr_raw")))
    return tuple(observed),managed_keys
