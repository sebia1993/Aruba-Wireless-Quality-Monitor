"""Normalize the existing accepted Radio snapshots per confirmed RF group."""
from collections import defaultdict
from .aos8 import merge_radios
from .cluster import PEER_ALIGNMENT
from .model import number
from .rf_metrics import Sample
from .service_ap_scope import is_service_radio


def observations_with_catalog(groups, snapshots, instances, group_at, *, site="default", identity_only=(), interference_samples=None):
    """Normalize accepted Radio snapshots per confirmed RF group plus physical Radio catalog.

    groups maps group IDs to allowed controller generations; group_at is the
    time-aware membership lookup. Untrusted or unclassified rows are withheld.
    Does not alter the existing aggregate or multiply SSH commands.
    """
    groups_by_instance={}
    for gid,members in groups.items():
        for member in members:
            if member in groups_by_instance:
                raise ValueError("controller generation is in more than one group")
            groups_by_instance[member]=gid

    def by_group(s):
        instance=instances.get(s.controller)
        gid=groups_by_instance.get(instance)
        if gid and group_at(instance,s.observed_at)==gid:
            return gid

    scope=defaultdict(list)
    peer_scope=defaultdict(list)
    for s in snapshots:
        if (gid:=by_group(s)):
            scope[gid].append(s)
    for s in identity_only:
        if (gid:=by_group(s)):
            peer_scope[gid].append(s)
    accepted=defaultdict(list)
    withheld=[]
    indexed_radios={}
    for gid,frames in scope.items():
        rows,unresolved=merge_radios(frames,site,max_skew=None,identity_only=peer_scope[gid])
        withheld.extend({"group":gid,"reason":r["reason"]} for r in unresolved)
        controller_snap={}
        for s in frames:
            controller_snap[s.controller]=s
            if id(s) not in indexed_radios:
                by_key=defaultdict(list)
                for x in s.radios:
                    if is_service_radio(x):
                        by_key[(x["name"],x["band"],x["channel"])].append(x)
                indexed_radios[id(s)]=by_key
        for radio in rows:
            accepted[radio.radio_id].append((gid,radio,controller_snap[radio.controller]))
    samples=[]
    catalog=[]
    for rid,claims in accepted.items():
        for gid,r,s in claims:
            if any(g!=gid and abs(other.observed_at-r.observed_at)<=PEER_ALIGNMENT
                   for g,other,_ in claims):
                withheld.append({"group":gid,"reason":"cross_group_radio_conflict"})
                continue
            instance=instances[r.controller]
            matching=indexed_radios[id(s)].get((r.ap_name,r.band,r.channel),())
            if len(matching)!=1:
                withheld.append({"group":gid,"reason":"summary_sample_ambiguous"})
                continue
            summary=matching[0]
            direct=summary.get("clients_reported",False)
            at=r.observed_at
            cycle=f"{instance}:{rid}:{at}"
            expected_interval=180 if getattr(s,"field_profile",None)=="safe" else 60
            common=dict(group=gid,radio=rid,controller=instance,band=r.band,channel=r.channel,
                        epoch=r.epoch,expected_interval=expected_interval)
            samples.append(Sample(**common,metric="utilization",value=r.utilization,at=at,key=cycle,
                                  cycle=cycle,source="radio_summary"))
            interference = number(r.interference, 0, 100)
            if interference_samples is not None and interference is not None:
                interference_samples.append((rid, cycle, interference, gid, r.band, at))
            if direct:
                samples.append(Sample(**common,metric="clients",value=r.clients,at=at,key=cycle,
                                      cycle=cycle,source="radio_summary"))
            elif s.anchor_at is not None and group_at(instance,s.anchor_at)==gid:
                key=f"{instance}:{rid}:{s.anchor_at}:active_details"
                # The original anchor is reused unchanged, not promoted to
                # each later summary's cycle or re-counted in averages.
                samples.append(Sample(**common,metric="clients",value=r.clients,at=s.anchor_at,key=key,
                                      cycle=f"{instance}:{rid}:{s.anchor_at}",source="active_details"))
            slot_tail=rid.rsplit(":",1)[-1]
            radio_slot=int(slot_tail) if slot_tail.isdigit() else None
            catalog.append((gid,rid,r.ap_id,r.ap_name,radio_slot,instance,at))
    return samples,withheld,catalog


def observations(groups, snapshots, instances, group_at, *, site="default", identity_only=()):
    """groups maps group IDs to allowed controller generations; group_at is the
    time-aware membership lookup. Untrusted or unclassified rows are withheld.
    Does not alter the existing aggregate or multiply SSH commands.
    """
    samples,withheld,_=observations_with_catalog(
        groups,snapshots,instances,group_at,site=site,identity_only=identity_only)
    return samples,withheld
