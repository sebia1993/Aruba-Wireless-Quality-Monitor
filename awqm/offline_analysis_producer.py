"""Project authorized stored Radio evidence into a new portable package.

The caller must supply a verified Radio-to-controller selection from its own
session. This module neither resolves browser tokens nor starts collection.
"""
from datetime import datetime, timezone
from hmac import digest
from math import fsum
from secrets import token_bytes

from . import __version__
from .model import number
from .offline_analysis_package import PackageError, RAW_RADIO_UNIT, encode_package
from .rf_units import RF_INTERFERENCE_PERCENT, RF_NOISE_DBM, RF_UTILIZATION_PERCENT

_BANDS = {"2.4GHz", "5GHz", "6GHz"}
_UNAVAILABLE = {
    "wlc": "controller_configuration", "ap_availability": "state",
    "hourly_quality": "hour", "ap_incidents": "incident",
    "ap_hang": "incident", "area_quality": "area",
}


def _iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="seconds")


def project_radio_package(store, authorized_owners, start, end, *, cutoff, bindings=None, salt=None, requested_end=None):
    if (type(cutoff) is not int or type(end) is not int or not 0 < end <= cutoff or
            type(authorized_owners) is not dict or not 1 <= len(authorized_owners) <= 20 or
            any(type(key) is not str or not 1 <= len(key) <= 192 or
                type(owner) is not str or not 1 <= len(owner) <= 64
                for key,owner in authorized_owners.items())):
        raise PackageError("Invalid authorized offline selection")
    requested_end=end if requested_end is None else requested_end
    if (type(start) is not int or type(requested_end) is not int or
            not 0 <= start < end == min(cutoff,requested_end) or requested_end-start > 7*86400 or
            requested_end > 253402300799):
        raise PackageError("Invalid requested offline period")
    salt = token_bytes(32) if salt is None else salt
    def alias(kind, *parts):
        # Stable only within this file. Controller scope is used unless a
        # historical physical owner binding can actually be proven.
        encoded = (part.encode("utf-8") for part in parts)
        raw = b"".join(len(part).to_bytes(4,"big")+part for part in encoded)
        return kind+"-"+digest(salt, kind.encode("ascii")+b"\0"+raw, "sha256").hex()[:24]
    radios, counts, observed = [], [], []
    limited = False
    hourly, hourly_clients = {}, {}
    for raw in store.offline_raw_radio_rows(tuple(authorized_owners),start,end):
        radio_id,owner=raw.get("radio_id"),raw.get("controller")
        if owner != authorized_owners.get(radio_id):
            limited=True
            continue
        ap_id=raw.get("ap_id")
        if bindings is not None and bindings.get(radio_id) != (ap_id,raw.get("epoch")):
            limited=True
            continue
        stamp=raw.get("observed_at")
        if (raw.get("source") != "aos8-cli-unvalidated" or raw.get("complete") is not True or
                type(ap_id) is not str or not 1 <= len(ap_id) <= 192 or
                type(stamp) is not int or not start <= stamp < end or
                raw.get("band") not in _BANDS or type(raw.get("channel")) is not int or
                not 1 <= raw["channel"] <= 233):
            limited=True
            continue
        # A selected physical identity with an exact matching epoch is already
        # proven across selected owners. Otherwise retain owner-scoped identity.
        ap_parts=(ap_id,) if bindings is not None else (owner,ap_id)
        point=dict(at=_iso(stamp),wlc_id=alias("wlc",owner),ap_id=alias("ap",*ap_parts),
                   radio=alias("radio",owner,ap_id,radio_id))
        radios.append(dict(point,band=raw["band"],channel=raw["channel"],
                           utilization=number(raw.get("utilization"),*RF_UTILIZATION_PERCENT[1]),
                           interference=number(raw.get("interference"),*RF_INTERFERENCE_PERCENT[1]),
                           noise_floor=number(raw.get("noise"),*RF_NOISE_DBM[1])))
        # Only build this derived section when the caller supplies the verified
        # physical AP and epoch binding. The released history/rollup schemas
        # do not by themselves prove both for every contributing observation.
        if bindings is not None:
            key = (stamp//3600*3600, point["wlc_id"], point["ap_id"], point["radio"],
                   raw["band"],raw["channel"])
            hourly.setdefault(key,[]).append(radios[-1]["utilization"])
        count=raw.get("clients")
        count=count if type(count) is int and 0 <= count <= 2**53-1 else None
        if count is not None:
            counts.append(dict(point,count=count))
        if bindings is not None:
            client_key=(stamp//3600*3600,point["wlc_id"],point["ap_id"],point["radio"])
            hourly_clients.setdefault(client_key,[]).append(count)
        observed.append(stamp)
    if not radios:
        raise PackageError("No confirmed raw Radio observations in this range")
    items = {name:{"unit":unit, "status":"unavailable"} for name,unit in _UNAVAILABLE.items()}
    items["radio"]={"unit":RAW_RADIO_UNIT,
                    "status":"partial_raw" if limited or len({r["radio"] for r in radios})<len(authorized_owners) else "raw"}
    items["client_totals"]={"unit":"observed clients per Radio",
                            "status":"unavailable" if not counts else "raw" if len(counts)==len(radios) else "partial_raw"}
    manifest=dict(app_version=__version__, created_at=_iso(cutoff), cutoff=_iso(cutoff),
                  timezone="UTC", requested_start=_iso(start), requested_end=_iso(requested_end),
                  actual_start=_iso(min(observed)), actual_end=_iso(max(observed)),
                  policy_source="historical policy unverified",group_source="historical group unverified",items=items)
    sections={"radio":radios}
    if counts:
        sections["client_totals"]=counts
    if hourly:
        summarized=[]
        for (bucket,wlc,ap,radio,band,channel), values in sorted(hourly.items()):
            lower,upper=max(start,bucket),min(end,bucket+3600)
            valid=[value for value in values if value is not None]
            summarized.append(dict(at=_iso(lower),window_end=_iso(upper),
                window="whole_hour" if upper-lower==3600 else "partial_hour",
                wlc_id=wlc,ap_id=ap,radio=radio,band=band,channel=channel,
                observed=len(values),valid=len(valid),
                average=fsum(valid)/len(valid) if valid else None,
                maximum=max(valid) if valid else None))
        items["hourly_quality"]={
            "unit":"utilization % per Radio/channel; derived from included raw only, not additional observations",
            "status":"derived_raw_partial" if items["radio"]["status"]=="partial_raw" or
                any(r["window"]=="partial_hour" for r in summarized) else "derived_raw",
        }
        sections["hourly_quality"]=summarized
    if hourly_clients:
        peaks=[]
        for (bucket,wlc,ap,radio), values in sorted(hourly_clients.items()):
            lower,upper=max(start,bucket),min(end,bucket+3600)
            valid=[value for value in values if value is not None]
            peaks.append(dict(at=_iso(lower),window_end=_iso(upper),
                window="whole_hour" if upper-lower==3600 else "partial_hour",
                wlc_id=wlc,ap_id=ap,radio=radio,observed=len(values),valid=len(valid),
                peak=max(valid) if valid else None))
        items["hourly_client_peaks"]={
            "unit":"clients per Radio per hour; max observed, never summed across Radios or times",
            "status":"derived_raw_partial" if items["radio"]["status"]=="partial_raw" or
                any(r["window"]=="partial_hour" or r["valid"]<r["observed"] for r in peaks) else "derived_raw",
        }
        sections["hourly_client_peaks"]=peaks
    return manifest,sections


def build_radio_package(store, authorized_owners, start, end, *, cutoff, password=None,
                        encrypt=True, mask_addresses=True, bindings=None):
    manifest,sections=project_radio_package(
        store,authorized_owners,start,end,cutoff=cutoff,bindings=bindings)
    return encode_package(manifest,sections,password=password,encrypt=encrypt,mask_addresses=mask_addresses)
