"""Normalize the existing accepted Radio snapshots per confirmed RF group."""
from collections import defaultdict
from .aos8 import merge_radios
from .cluster import PEER_ALIGNMENT
from .rf_metrics import Sample


def observations(groups, snapshots, instances, group_at, *, site="default", identity_only=()):
    """groups maps group IDs to allowed controller generations; group_at is the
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
    for gid,frames in scope.items():
        rows,unresolved=merge_radios(frames,site,max_skew=None,identity_only=peer_scope[gid])
        withheld.extend({"group":gid,"reason":r["reason"]} for r in unresolved)
        controller_snap={s.controller:s for s in frames}
        for radio in rows:
            accepted[radio.radio_id].append((gid,radio,controller_snap[radio.controller]))
    samples=[]
    for rid,claims in accepted.items():
        for gid,r,s in claims:
            if any(g!=gid and abs(other.observed_at-r.observed_at)<=PEER_ALIGNMENT
                   for g,other,_ in claims):
                withheld.append({"group":gid,"reason":"cross_group_radio_conflict"})
                continue
            instance=instances[r.controller]
            matching=[x for x in s.radios if x["service"] and x["name"]==r.ap_name
                      and x["band"]==r.band and x["channel"]==r.channel]
            if len(matching)!=1:
                withheld.append({"group":gid,"reason":"summary_sample_ambiguous"})
                continue
            summary=matching[0]
            direct=summary.get("clients_reported",False)
            at=r.observed_at
            cycle=f"{instance}:{rid}:{at}"
            common=dict(group=gid,radio=rid,controller=instance,band=r.band,channel=r.channel,epoch=r.epoch)
            samples.append(Sample(**common,metric="utilization",value=r.utilization,at=at,key=cycle,
                                  cycle=cycle,source="radio_summary"))
            if direct:
                samples.append(Sample(**common,metric="clients",value=r.clients,at=at,key=cycle,
                                      cycle=cycle,source="radio_summary"))
            elif s.anchor_at is not None and group_at(instance,s.anchor_at)==gid:
                key=f"{instance}:{rid}:{s.anchor_at}:active_details"
                # The original anchor is reused unchanged, not promoted to
                # each later summary's cycle or re-counted in averages.
                samples.append(Sample(**common,metric="clients",value=r.clients,at=s.anchor_at,key=key,
                                      cycle=f"{instance}:{rid}:{s.anchor_at}",source="active_details"))
    return samples,withheld
