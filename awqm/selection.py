"""Bounded automatic investigation planning, not a cause classifier."""
from collections import defaultdict
import hashlib
from .ap_detail_target import binding_from_physical_id

COMMAND="show ap debug client-table"

class Selector:
    def __init__(self,per_wlc=5,per_round=2,cooldown=60,allow_attested=False):
        self.per_wlc=per_wlc;self.per_round=per_round;self.cooldown=cooldown
        self.last={};self.allow_attested=allow_attested
        self.controller_last={}
    def plan(self,rows,now,workers):
        """Only fresh persistent service Radio observations; group by physical AP."""
        visible={(r["controller"],r["ap_id"]) for r in rows}
        self.last={k:v for k,v in self.last.items() if k in visible or now-v<max(3600,self.cooldown*2)}
        ranked=defaultdict(dict)
        groups_by_controller = defaultdict(dict)
        for r in rows:
            if (r.get("source")!=("attested-radio" if self.allow_attested else "synthetic") or r.get("status")!="PERSISTENT" or
                not r.get("open_incident") or not r.get("complete") or
                not 0<=now-r["observed_at"]<=90 or r["controller"] not in workers):
                continue
            score=r.get("score")
            if score is None:continue
            if r.get("common_group"):
                try:
                    binding = binding_from_physical_id(r["ap_id"]) if self.allow_attested else None
                except ValueError:
                    continue
                # A manual reservation can target another Radio on the same AP.
                identity = (r["ap_name"], binding, r.get("context"))
                groups_by_controller[r["controller"]][identity] = r["common_group"]
            key=(score,r.get("incident_first_at") if r.get("incident_first_at") is not None else now,
                 -(r.get("clients") or 0),r["ap_id"])
            group=ranked[r["controller"]]
            old=group.get(r["ap_id"])
            if old is None or key<old[0]:group[r["ap_id"]]=(key,r)
        submitted=[]
        for controller in sorted(ranked,key=lambda name:self.controller_last.get(name,float("-inf"))):
            group=ranked[controller]
            w=workers[controller]
            # The Worker checks live CPU/time budget and target ownership again.
            jobs=[j for j in w.jobs.list(now) if j.name==COMMAND]
            active_ap={j.target for j in jobs if j.status in ("queued","running","deferred")}
            bindings={j.binding:j for j in jobs if j.binding}
            group_by_target = groups_by_controller[controller]
            if self.allow_attested:
                # Last admission survives restart in the protected AP ledger.
                for ap_id in group:
                    try:binding=binding_from_physical_id(ap_id)
                    except ValueError:continue
                    previous=bindings.get(binding)
                    if previous:
                        ident=(controller,ap_id)
                        self.last[ident]=max(self.last.get(ident,float("-inf")),previous.created)
            choices=sorted(group.values(),key=lambda x:(
                self.last.get((controller,x[1]["ap_id"]),float("-inf")),x[0]))
            used_groups=set()
            n=0
            for _,r in choices:
                if n>=self.per_round or len(active_ap)>=self.per_wlc:break
                key=(controller,r["ap_id"])
                if r["ap_name"] in active_ap or now-self.last.get(key,-1e20)<self.cooldown:continue
                common_group=r.get("common_group")
                if common_group and common_group in used_groups:continue
                rid=hashlib.sha256(f'{controller}|{r["ap_id"]}|{r["observed_at"]//60}'.encode()).hexdigest()[:32]
                try:
                    # Live selection must carry the physical identity captured
                    # by the merged Radio observation. Demo jobs stay separate.
                    kwargs={"binding":binding_from_physical_id(r["ap_id"])} if self.allow_attested else {}
                    if self.allow_attested and r.get("context"):kwargs["context"]=r["context"]
                    if self.allow_attested and hasattr(w,"admits_automatic_detail"):
                        if not w.admits_automatic_detail(r["ap_name"],kwargs["binding"]):continue
                    # Manual submissions hold the same per-WLC queue lock.
                    with w.jobs.lock:
                        current=[j for j in w.jobs.list(now) if j.name==COMMAND
                                 and j.status in ("queued","deferred","running")]
                        if len(current)>=self.per_wlc or any(j.target==r["ap_name"] for j in current):continue
                        # A manual member can enter during the worker protection check.
                        # An old job for a reused AP name cannot represent the new group.
                        if common_group and any(
                                group_by_target.get((j.target, j.binding, j.context)) == common_group
                                for j in current):
                            continue
                        j=w.submit_detail("auto-"+rid,COMMAND,r["ap_name"],ttl=180,**kwargs)
                except (RuntimeError,ValueError):continue
                active_ap.add(r["ap_name"]);self.last[key]=now;n+=1
                if common_group:used_groups.add(common_group)
                submitted.append((controller,j.job_id))
                self.controller_last[controller]=now
        return submitted
