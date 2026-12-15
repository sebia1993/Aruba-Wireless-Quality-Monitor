"""Opt-in, ephemeral live Client Table investigation.

Only a separately attested Radio and client-table contract may schedule
a live AP detail read. No raw client identifiers or client history are
persisted by this component. Pseudonyms are process-local, not anonymous.
No Airtime, retry ratio, activity or root-cause claim is manufactured.
"""
from dataclasses import dataclass
import hashlib,hmac,json,secrets,time
from collections import Counter
from .service_config import safe_path
from .client import match_bss
from .analysis import client_quality
from .model import number
from .selection import Selector
from .client_correlation import ClientCorrelation
from .station_validation import station_target_binding

CHECKS=frozenset(("client_table_layout","active_association_mapping","bss_radio_mapping",
    "client_health_percent","ack_snr_db","last_phy_rate_mbps","privacy_approval","read_only_permission"))

def unambiguous_radios(radios):
    """A BSS observation identifies an AP name, band and channel, not a physical radio ID."""
    owners={}
    channels=Counter()
    identities=Counter(r.radio_id for r in radios)
    for radio in radios:
        ap=(radio.controller,radio.ap_name)
        owners.setdefault(ap,set()).add(radio.ap_id)
        channels[(*ap,radio.band,radio.channel)]+=1
    # A physical Radio ID is global. A duplicate source claim must not be
    # silently resolved by dictionary insertion order or a WLC-local filter.
    return {r.radio_id:r for r in radios if identities[r.radio_id]==1
            and len(owners[r.controller,r.ap_name])==1
            and channels[r.controller,r.ap_name,r.band,r.channel]==1}

@dataclass(frozen=True)
class ClientApproval:
    radio_tag:str
    approved_at:int
    valid_until:int
    automatic:bool
    tag:str=""
    def permits(self,tag,at,now):
        return tag==self.radio_tag and self.approved_at<=at<=now<self.valid_until

def load_client_approvals(cfg,radio_approvals,now=None):
    p=safe_path(cfg.root,"config/client-validation.json")
    if not p.exists():return {}
    if p.stat().st_size>64000:raise ValueError("client approval too large")
    d=json.loads(p.read_text(encoding="utf-8"))
    if d=={"version":1,"enabled":False}:return {}
    if not isinstance(d,dict) or set(d)!={"version","enabled","site","contract","controllers"} or d["version"]!=1 or d["enabled"] is not True or d["site"]!=cfg.site or d["contract"]!="aos8-client-table-v1":
        raise ValueError("invalid client validation manifest")
    now=int(time.time()) if now is None else now
    rows=d["controllers"]
    if not isinstance(rows,list) or not 1<=len(rows)<=len(radio_approvals):raise ValueError("invalid client targets")
    out={}
    for r in rows:
        if not isinstance(r,dict) or set(r)!={"controller","radio_tag","approved_at","valid_until","automatic","reviewed_by","checks"}:
            raise ValueError("invalid client approval")
        a=radio_approvals.get(r["controller"])
        if not a or r["controller"] in out or r["radio_tag"]!=a.tag:
            raise ValueError("client approval must reference exact Radio approval")
        if type(r["approved_at"]) is not int or type(r["valid_until"]) is not int or not a.approved_at<=r["approved_at"]<=now or not r["approved_at"]<r["valid_until"]<=a.valid_until:
            raise ValueError("invalid client approval lifetime")
        if type(r["automatic"]) is not bool:raise ValueError("invalid automatic flag")
        if not isinstance(r["reviewed_by"],str) or not 1<=len(r["reviewed_by"])<=128 or any(ord(c)<32 for c in r["reviewed_by"]):
            raise ValueError("reviewer reference required")
        if not isinstance(r["checks"],dict) or set(r["checks"])!=CHECKS or any(v is not True for v in r["checks"].values()):
            raise ValueError("all client checks required")
        tag=hashlib.sha256(json.dumps({"site":cfg.site,"contract":"aos8-client-table-v1","record":r},sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        out[r["controller"]]=ClientApproval(a.tag,r["approved_at"],r["valid_until"],r["automatic"],tag)
    return out

class LiveClients:
    def __init__(self,approvals,key=None,max_rows=5000,station_approvals=None,correlation_approvals=None):
        self.approvals=dict(approvals);self.key=key or secrets.token_bytes(32)
        self.selector=Selector(cooldown=180)
        self.max_rows=max_rows;self.rows={};self.views=[];self.last_plan={}
        self.station_approvals=dict(station_approvals or {});self.station={};self.station_plan={}
        self.correlation=ClientCorrelation(correlation_approvals or {},max_rows)
        self.aggregate_written={}
        self.rate_history={}
    def token(self,kind,value):
        return hmac.new(self.key,(kind+"|"+value).encode(),hashlib.sha256).hexdigest()[:32]
    @staticmethod
    def _client_approval_context(approval):
        return (approval.radio_tag,approval.approved_at,approval.valid_until,
                approval.automatic,approval.tag)

    def _client_matches(self,row,now):
        approval=self.approvals.get(row["controller"])
        return bool(approval and row.get("client_approval")==self._client_approval_context(approval)
                    and approval.permits(approval.radio_tag,row["observed_at"],now)
                    and now<row["valid_until"])

    def eligible(self,r,s,q,now,automatic=False):
        a=self.approvals.get(r.controller)
        radio_max=max(90,int(getattr(s,"radio_interval",60)*1.5)) if s else 90
        return bool(a and (not automatic or a.automatic) and s and s.controller==r.controller and q and r.valid and
            q.get("observed_at")==r.observed_at and q.get("status")=="PERSISTENT" and
            s.field_tag and now<(s.field_until or 0) and 0<=now-r.observed_at<=radio_max and
            a.permits(s.field_tag,r.observed_at,now))
    def plan(self,radios,snapshots,quality,now,workers,cluster=None):
        by={s.controller:s for s in snapshots}
        groups={}
        for node in (cluster or {}).get("nodes",()):
            review=node.get("load_review",{})
            common=review.get("common_incident_review",{})
            if (review.get("status")!="review_candidate" or common.get("status")!="review_pairs"
                or now>=common.get("valid_until",0)):continue
            for group in common.get("group_review",{}).get("groups",()):
                members=tuple(group["incident_ids"])
                for member in members:groups[node["controller"],member,review["radio_at"]]=members
        rows=[]
        grants={name:({}, {}) for name,w in workers.items() if hasattr(w,"detail_grants")}
        for r in unambiguous_radios(radios).values():
            s=by.get(r.controller);q=quality.get(r.radio_id)
            if (r.source!="aos8-cli-unvalidated" or not self.eligible(r,s,q,now)
                or r.observed_at!=s.observed_at or r.utilization<75):continue
            context=None
            if r.controller in grants:
                if not q.get("incident_id") or not s.field_connection:continue
                identity=(r.radio_id,r.epoch,s.field_tag,s.field_connection,
                          self.approvals[r.controller].tag,q["incident_id"])
                context=hashlib.sha256(json.dumps(identity).encode()).hexdigest()
                index,evidence=grants[r.controller]
                index[r.radio_id]=context
                evidence[r.ap_name,context]=(r.observed_at,s.field_connection)
            if not self.approvals[r.controller].automatic or now-self.last_plan.get(r.controller,-1e20)<60:continue
            rows.append(dict(source="aos8-observed-radio" if s.field_tag.startswith("auto:") else "attested-radio",status="PERSISTENT",open_incident=True,complete=r.complete,
                observed_at=r.observed_at,controller=r.controller,score=q["score"],clients=r.clients,
                incident_first_at=q.get("incident_first_at"),
                common_group=groups.get((r.controller,q.get("incident_id"),r.observed_at)),
                context=context,
                ap_id=r.ap_id,ap_name=r.ap_name))
        # A selection round is no more frequent than once per minute per WLC.
        # The worker still checks the current metadata and CPU/time budget.
        for name,frame in grants.items():workers[name].detail_grants=frame
        planned=self.selector.plan(rows,now,workers)
        for controller,_ in planned:self.last_plan[controller]=now
        return planned
    def _forget_station(self,ident):
        self.station.pop(ident,None);self.correlation.forget(ident);self.rate_history.pop(ident,None)
    def invalidate_ap(self,controller,target):
        removed=[k for k,r in self.rows.items() if r["controller"]==controller and r["ap_name"]==target]
        for ident in removed:
            self.rows.pop(ident,None);self._forget_station(ident)
    def ingest(self,reading,controller,snapshot,assoc,bss,radios,quality,clients,now):
        if reading.command=="show ap debug client-stats":
            result=self.ingest_station(reading,controller,snapshot,assoc,bss,radios,quality,clients,now)
            if not result and reading.target:self._forget_station(self.token("client",reading.target))
            return result
        if reading.command!="show ap debug client-table" or not reading.target:return 0
        def invalid():
            self.invalidate_ap(controller,reading.target);return 0
        radio_max=max(90,int(getattr(snapshot,"radio_interval",60)*1.5)) if snapshot else 90
        assoc_iv=getattr(snapshot,"assoc_interval",120) if snapshot else 120
        assoc_max=90 if assoc_iv<=120 else max(90,int(assoc_iv)+30)
        bss_max=max(330,int(getattr(snapshot,"bss_interval",300))+30) if snapshot else 330
        if (reading.status!="success" or not snapshot or not assoc or not bss or
            reading.generation!=assoc.generation or reading.generation!=bss.generation or
            not 0<=now-reading.observed_at<=radio_max or not 0<=reading.observed_at-assoc.observed_at<=assoc_max or
            not 0<=reading.observed_at-bss.observed_at<=bss_max):
            return invalid()
        if not isinstance(reading.data,list) or len(reading.data)>2000:return invalid()
        a=self.approvals.get(controller)
        if not a or not snapshot.field_tag or now>=(snapshot.field_until or 0) or not a.permits(snapshot.field_tag,reading.observed_at,now):return invalid()
        relevant=[r for r in radios if r.controller==controller and r.ap_name==reading.target]
        current={rid:r for rid,r in unambiguous_radios(radios).items()
                 if r.controller==controller and r.ap_name==reading.target}
        if not current:return invalid()
        local={}
        for d in assoc.data:
            if d["active"]:local.setdefault(d["client_mac"],[]).append(d)
        counts=Counter(d['client_mac'] for d in reading.data);new=[]
        for d in reading.data:
            mac=d["client_mac"];claim=clients.get(mac);matches=local.get(mac,[])
            if len(matches)!=1 or not claim:continue
            if not all(claim[k]==matches[0][k] for k in ("ap_name","bssid","ssid")):continue
            if claim["ap_name"]!=reading.target or claim["bssid"]!=d["bssid"] or claim["ssid"]!=d["ssid"]:continue
            rid=match_bss(d["bssid"],d["ssid"],bss.data,relevant)
            r=current.get(rid)
            if not r or abs(r.observed_at-reading.observed_at)>radio_max or not self.eligible(r,snapshot,quality.get(rid),now):continue
            # Duplicate client identity in different rows is ambiguous, even
            # if one row can be mapped. Do not choose whichever was last.
            if counts[mac]!=1:continue
            ident=self.token("client",mac)
            score,status=client_quality(d["health"],d["ack_snr"],None)
            new.append((ident,dict(id=ident,radio_id=rid,ap_name=r.ap_name,controller=controller,band=r.band,
                observed_at=reading.observed_at,health=d["health"],snr=d["ack_snr"],last_phy_rate=d["tx_rate"],
                quality_score=score,quality_status=status,airtime=None,retry=None,candidate=None,
                scope="aos8_observed_client_table" if a.tag.startswith("auto:") else "locally_attested_client_table",
                valid_until=min(a.valid_until,snapshot.field_until),
                context=snapshot.field_connection,client_approval=self._client_approval_context(a),radio_epoch=r.epoch,network=self.token("network",d["ssid"]),association=self.token("association",json.dumps([d["bssid"],d["ssid"]])))))
        # No raw MAC, BSSID or SSID is retained by the client ledger.
        # A new detail observation replaces this AP's previous view. Missing
        # entries are not interpreted as disconnection or proof of recovery.
        previous={k for k,v in self.rows.items() if v["controller"]==controller and v["ap_name"]==reading.target}
        for ident,row in new:
            previous.discard(ident)
            old=self.rows.get(ident)
            row_ctx=(row["controller"],row["context"],row["association"],row["radio_id"],row["radio_epoch"],row["client_approval"])
            if not old or (old["controller"],old["context"],old["association"],old["radio_id"],old["radio_epoch"],old["client_approval"])!=row_ctx:
                self._forget_station(ident)
            self.rows[ident]=row
            if row["last_phy_rate"] is not None:
                hist_entry=self.rate_history.get(ident)
                if hist_entry is None or hist_entry[0]!=row_ctx:
                    self.rate_history[ident]=(row_ctx,[(row["observed_at"],row["last_phy_rate"])])
                else:
                    pts=[(t,v) for t,v in hist_entry[1] if 0<=row["observed_at"]-t<=900 and t<row["observed_at"]]
                    pts.append((row["observed_at"],row["last_phy_rate"]))
                    self.rate_history[ident]=(row_ctx,pts[-8:])
        for ident in previous:
            self.rows.pop(ident)
            self._forget_station(ident)
        if len(self.rows)>self.max_rows:
            keep=sorted(self.rows,key=lambda k:self.rows[k]["observed_at"],reverse=True)[:self.max_rows]
            keep_set=set(keep)
            self.rows={k:self.rows[k] for k in keep}
            self.rate_history={k:v for k,v in self.rate_history.items() if k in keep_set}
        return len(new)
    @staticmethod
    def _station_approval_context(approval):
        # Internal provenance only; never expose tags or approval metadata.
        return (approval.client_tag,approval.tag,approval.approved_at,approval.valid_until)

    def _station_matches(self,station,row,now):
        approval=self.station_approvals.get(row["controller"])
        client=self.approvals.get(row["controller"])
        return bool(approval and client and client.automatic and self._client_matches(row,now) and
            station["approval"]==self._station_approval_context(approval) and
            approval.permits(client.tag,station["bracket_start"],now) and
            station["controller"]==row["controller"] and
            station["context"]==row["context"] and
            station["association"]==row["association"] and
            station["radio_epoch"]==row["radio_epoch"] and
            station["radio_id"]==row["radio_id"] and
            0<=now-station["at"]<=180 and now<station["until"])

    def publish(self,radios,snapshots,quality,clients,now):
        by={s.controller:s for s in snapshots}
        rs=unambiguous_radios(radios)
        claims={self.token("client",m):v for m,v in clients.items()}
        views=[];comparison={}
        self.rows={k:r for k,r in self.rows.items() if 0<=now-r["observed_at"]<=180 and self._client_matches(r,now)}
        for ident,row in self.rows.items():
            s=by.get(row["controller"]);r=rs.get(row["radio_id"]);a=claims.get(ident)
            if not s or not r or not a or r.controller!=row["controller"] or s.field_connection!=row["context"] or r.epoch!=row["radio_epoch"] or not self.eligible(r,s,quality.get(r.radio_id),now):continue
            if a["ap_name"]!=row["ap_name"] or self.token("association",json.dumps([a["bssid"],a["ssid"]]))!=row["association"]:continue
            # API consumers receive only the explicit display allowlist.
            item={k:row[k] for k in ("id","ap_name","controller","band","observed_at","health","snr",
                "last_phy_rate","quality_score","quality_status","airtime","retry","candidate","scope","valid_until")}
            station=self.station.get(ident);approval=self.station_approvals.get(row["controller"])
            item.update(station_retry=None,station_start=None,station_end=None,station_tx_activity="unknown",station_until=None)
            if station and self._station_matches(station,row,now) and now-station["at"]<=90:
                item.update(station_retry=station["ratio"],station_start=station["start"],station_end=station["at"],
                            station_tx_activity=station["activity"],station_until=station["until"])
                ca=self.correlation.approvals.get(row["controller"])
                if ca and station["start"] is not None:
                    comparison[ident]={"controller":row["controller"],"radio_id":row["radio_id"],"radio_epoch":r.epoch,
                        "network":row["network"],"station_tag":approval.tag,"sequence":station["sequence"],
                        "start":station["start"],"end":station["at"],"activity":station["activity"],
                        "retry":station["ratio"],"health":row["health"],"score":row["quality_score"],
                        "last_phy_rate":row["last_phy_rate"],
                        "link_at":row["observed_at"],"radio_at":r.observed_at,"persistent":True,
                        "utilization":r.utilization,"until":min(row["valid_until"],station["until"],s.field_until,ca.valid_until)}
            views.append(item)
        # Remove stale/context-invalid station observations. No raw identifiers or
        # station counters are ever written to disk by this component.
        visible={v["id"] for v in views}
        self.rows={k:v for k,v in self.rows.items() if k in visible}
        self.rate_history={k:v for k,v in self.rate_history.items() if k in visible}
        for ident,station in list(self.station.items()):
            if ident not in visible or not self._station_matches(station,self.rows[ident],now):
                self._forget_station(ident)
        self.station_plan={k:v for k,v in self.station_plan.items() if 0<=now-v<=180}
        candidates=self.correlation.evaluate(comparison,now)
        for row in views:
            row.update(candidates.get(row["id"],{"candidate":None,"confidence":"unavailable",
                "peer_comparable":None,"peer_degraded":None,"candidate_until":None,"candidate_scope":None}))
        self.views=sorted(views,key=lambda r:(r["quality_score"] is None,r["quality_score"] or 0,r["id"]))
        return self.views
    def persist_correlations(self,incidents,radios,snapshots,quality,now):
        """Persist only aggregate RF03 evidence, never a client-level row.
        The first accepted summary per Radio observation is immutable.
        Use the summary policy in force at observation time.
        """
        if not any(a.persist_aggregate and a.approved_at<=now<a.valid_until for a in self.correlation.approvals.values()):return 0
        rs=unambiguous_radios(radios)
        by={s.controller:s for s in snapshots}
        self.aggregate_written={k:v for k,v in self.aggregate_written.items() if k in rs and v[0]==rs[k].observed_at}
        groups={}
        for row in self.views:
            if row.get("candidate")!="RF03" or row.get("confidence")!="low" or now>=(row.get("candidate_until") or 0):continue
            internal=self.rows.get(row["id"])
            if not internal or not self._client_matches(internal,now):continue
            r=rs.get(internal["radio_id"]);s=by.get(row["controller"])
            a=self.correlation.approvals.get(row["controller"]);station=self.station_approvals.get(row["controller"])
            if (not r or not s or r.controller!=row["controller"] or not a or not station
                    or not self.correlation.may_persist(row["id"],a)):
                continue
            if not a.permits(station.tag,row["station_start"],now) or not self.eligible(r,s,quality.get(r.radio_id),now):
                continue
            if self.aggregate_written.get(r.radio_id)==(r.observed_at,s.field_connection,r.epoch):continue
            groups.setdefault(r.radio_id,[]).append(row)
        saved=0
        for rid,rows in groups.items():
            r=rs[rid];s=by[r.controller];q=quality[rid]
            # The durable payload contains no individual station identifiers,
            # SSID/BSSID, link/counter values or reversible pseudonyms.
            summary={"candidate_count":len(rows),"min_comparable":min(x["peer_comparable"] for x in rows),
                "min_degraded":min(x["peer_degraded"] for x in rows),
                "interval_end":max(x["station_end"] for x in rows)}
            context=s.field_tag+"|"+s.field_connection+"|"+r.epoch
            if incidents.record_client_summary(r,q,context,now,summary):
                saved+=1
            self.aggregate_written[rid]=(r.observed_at,s.field_connection,r.epoch)
        return saved
    def clear(self):
        self.rows.clear();self.station.clear();self.station_plan.clear();self.correlation.clear();self.aggregate_written.clear();self.rate_history.clear();self.views=[]

    def validated_cause_cohorts(self,radio,snapshot,quality,now):
        """Return bounded, privacy-minimized same-Radio client cohorts for attested cause evaluation.

        Reuses ClientApproval, StationApproval, CorrelationApproval, continuous bracket checks,
        5-15 minute peer baselines, and ClientCorrelation._common_window. Only clients sharing
        one aligned observation window (<=30s end delta, >=80% overlap) and full comparability
        participate in each target's comparison group and auxiliary frame share. Never produces
        numeric Airtime and never exposes raw MAC/BSSID/SSID.
        """
        from .client import overlap
        from .client_correlation import _common_window
        if not self.eligible(radio,snapshot,quality,now):
            return []
        ca=self.correlation.approvals.get(radio.controller)
        sa=self.station_approvals.get(radio.controller)
        if not ca or not sa:
            return []
        by_network={}
        for ident,row in self.rows.items():
            if (row["controller"]!=radio.controller or row["radio_id"]!=radio.radio_id
                    or row["radio_epoch"]!=radio.epoch or row["context"]!=snapshot.field_connection
                    or row.get("health") is None
                    or not self._client_matches(row,now)):
                continue
            st=self.station.get(ident)
            if (not st or not self._station_matches(st,row,now) or st["start"] is None
                    or not st.get("previous_counters")):
                continue
            start,end=st["start"],st["at"]
            if (not 30<=end-start<=180 or not 0<=now-end<=90
                    or abs(row["observed_at"]-end)>30 or abs(radio.observed_at-end)>30):
                continue
            if not all(ca.permits(sa.tag,at,now) for at in (start,end,row["observed_at"],radio.observed_at)):
                continue
            until=min(row["valid_until"],st["until"],snapshot.field_until,ca.valid_until)
            if now>=until:
                continue
            by_network.setdefault(row["network"],[]).append((ident,row,st,until))
        cohorts=[]
        for net,members in sorted(by_network.items()):
            if len(members)>32:
                continue
            for ident,row,st,until in members:
                start,end=st["start"],st["at"]
                target_win={"start":start,"end":end}
                sent_prev=st["previous_counters"]["sent"]
                sent_curr=st["counters"]["sent"]
                sent_delta=sent_curr-sent_prev
                active_tx=bool(st["activity"]=="successful_tx_observed" and sent_delta>0)
                peer_records=[]
                peer_windows=[]
                peer_baselines=[]
                aligned_peer_deltas=[]
                total_comparable=0
                misaligned_comparable=0
                for other,orow,ost,ountil in members:
                    if other==ident or ost["activity"]!="successful_tx_observed":
                        continue
                    odelta=ost["counters"]["sent"]-ost["previous_counters"]["sent"]
                    if odelta<=0:
                        continue
                    ostart,oend=ost["start"],ost["at"]
                    hist_entry=self.correlation.history.get(other)
                    expected_ctx=(ost["sequence"],orow["controller"],orow["radio_id"],
                                  orow["radio_epoch"],orow["network"],sa.tag,ca)
                    if not hist_entry or hist_entry[0]!=expected_ctx:
                        continue
                    baseline=[b for b in hist_entry[1]
                              if 300<=oend-b["end"]<=900 and b["end"]<=ostart and now<b["until"]]
                    if not baseline:
                        continue
                    base=baseline[-1]
                    if orow["health"] is None or base["health"] is None:
                        continue
                    total_comparable+=1
                    if abs(end-oend)>30 or overlap(start,end,ostart,oend)<0.8:
                        misaligned_comparable+=1
                        continue
                    retry_inc=None
                    if ost["ratio"] is not None and base["retry"] is not None:
                        retry_inc=ost["ratio"]-base["retry"]
                    peer_records.append({
                        "active":True,"comparable":True,
                        "health_drop_pp":base["health"]-orow["health"],
                        "retry_increase_pp":retry_inc,
                    })
                    peer_windows.append({"start":ostart,"end":oend})
                    peer_baselines.append(base)
                    aligned_peer_deltas.append(odelta)
                cohort_aligned=False
                cohort_reason="insufficient_comparable_peers"
                cohort_overlap=None
                valid_peers=[]
                indirect_frame_share=None
                aligned_cohort_size=0
                indirect_dominant_tx=False
                rf02_aligned_activity_ok=False
                if len(peer_records)>=2:
                    all_wins=[target_win]+peer_windows
                    if _common_window(all_wins) and _common_window(peer_baselines):
                        longest=max(w["end"]-w["start"] for w in all_wins)
                        cohort_overlap=(min(w["end"] for w in all_wins)-max(w["start"] for w in all_wins))/longest
                        valid_peers=peer_records
                        cohort_aligned=True
                        cohort_reason="aligned"
                        aligned_cohort_size=1+len(valid_peers)
                        if active_tx:
                            aligned_peer_sum=sum(aligned_peer_deltas)
                            aligned_sent_total=sent_delta+aligned_peer_sum
                            indirect_frame_share=100.0*sent_delta/aligned_sent_total
                            # Qualitative dominance within the aligned comparison cohort only
                            # (strictly highest transmitter and >=2x aligned peer mean; never numeric Airtime).
                            indirect_dominant_tx=bool(
                                sent_delta>max(aligned_peer_deltas)
                                and sent_delta*len(aligned_peer_deltas)>=2*aligned_peer_sum
                            )
                            # Qualitative aligned activity for RF02 (at/above aligned comparison group mean).
                            rf02_aligned_activity_ok=bool(sent_delta*aligned_cohort_size>=aligned_sent_total)
                    else:
                        cohort_reason="unaligned_comparison_window"
                elif total_comparable>=2 and misaligned_comparable>0:
                    cohort_reason="unaligned_comparison_window"
                elif len(peer_records)==1:
                    valid_peers=peer_records
                row_ctx=(row["controller"],row["context"],row["association"],row["radio_id"],row["radio_epoch"],row["client_approval"])
                rate_pts=[]
                rh=self.rate_history.get(ident)
                if rh and rh[0]==row_ctx:
                    recent=[pt for pt in rh[1] if 0<=end-pt[0]<=360]
                    if len(recent)>=2 and 1<=recent[-1][0]-recent[-2][0]<=180:
                        rate_pts=(recent[-2][1],recent[-1][1])
                cohorts.append({
                    "client_token":ident,
                    "radio_id":radio.radio_id,
                    "start":start,"end":end,
                    "active_traffic":active_tx,
                    "sent_prev":sent_prev,"sent_curr":sent_curr,"sent_delta":sent_delta,
                    "cohort_aligned":cohort_aligned,
                    "cohort_reason":cohort_reason,
                    "aligned_cohort_size":aligned_cohort_size,
                    "indirect_frame_share":indirect_frame_share,
                    "indirect_dominant_tx":indirect_dominant_tx,
                    "rf02_aligned_activity_ok":rf02_aligned_activity_ok,
                    "recent_phy_rates":rate_pts,
                    "cohort_overlap":cohort_overlap,
                    "peers":valid_peers,
                    "until":until,
                })
        return cohorts

    def ingest_station(self,reading,controller,snapshot,assoc,bss,radios,quality,clients,now):
        from .station_validation import continuous,successful_retry
        if reading.status!="success" or not reading.target or not snapshot or not assoc or not bss or reading.generation!=assoc.generation or reading.generation!=bss.generation:
            return 0
        if not 0<=now-reading.observed_at<=30 or not 0<=reading.observed_at-assoc.observed_at<=90 or not 0<=reading.observed_at-bss.observed_at<=330:
            return 0
        approval=self.station_approvals.get(controller);client=self.approvals.get(controller)
        if not approval or not client or not client.automatic or not approval.permits(client.tag,reading.observed_at,now):return 0
        ident=self.token("client",reading.target or "")
        row=self.rows.get(ident);claim=clients.get(reading.target)
        if not row or not claim or row["controller"]!=controller or row["context"]!=snapshot.field_connection or not self._client_matches(row,now):return 0
        local=[x for x in assoc.data if x["active"] and x["client_mac"]==reading.target]
        if len(local)!=1 or any(local[0][k]!=claim[k] for k in ("ap_name","bssid","ssid")):return 0
        relevant=[x for x in radios if x.controller==controller and x.ap_name==claim["ap_name"]]
        r=unambiguous_radios(radios).get(row["radio_id"])
        if not r or r.controller!=controller or r.ap_name!=claim["ap_name"] or r.epoch!=row["radio_epoch"] or not self.eligible(r,snapshot,quality.get(r.radio_id),now):return 0
        if match_bss(claim["bssid"],claim["ssid"],bss.data,relevant)!=r.radio_id:return 0
        before,after=reading.data["before"],reading.data["after"]
        association=self.token("association",json.dumps([claim["bssid"],claim["ssid"]]))
        if ((after.ap,after.bssid,after.ssid)!=(claim["ap_name"],claim["bssid"],claim["ssid"]) or
            association!=row["association"] or row["ap_name"]!=after.ap or not continuous(before,after,10) or
            not 0<=reading.observed_at-after.at<=10 or
            not approval.permits(client.tag,before.at,now) or
            not client.permits(snapshot.field_tag,before.at,now)):
            self._forget_station(ident);return 0
        # Store only a pseudonymized stamp and temporary counters, no BSSID/SSID.
        stamp_token=self.token("station-association",json.dumps([after.ap,after.bssid,after.ssid,after.aid,after.count]))
        current=reading.data["counters"]
        if any(type(current[k]) is not int or not 0<=current[k]<=2**63-1 for k in ("sent","retried")) or current["retried"]>current["sent"]:
            self._forget_station(ident);return 0
        old=self.station.get(ident);ratio=None;start=None;activity="unknown";sequence=secrets.token_hex(16);prev_counters=None
        if old and reading.observed_at<=old["at"]:return 0
        if old and self._station_matches(old,row,now) and old["stamp"]==stamp_token:
            dt=reading.observed_at-old["at"]
            # Both sides of the new observation bracket must continue the
            # previous bracket. A plausible end stamp alone is insufficient.
            before_gap=before.at-old["bracket_end"]
            after_gap=after.at-old["bracket_end"]
            if (30<=dt<=180 and 0<before_gap<=after_gap<=180 and
                before.age>=old["age"] and abs(before.age-old["age"]-before_gap)<=3 and
                after.age>=old["age"] and abs(after.age-old["age"]-after_gap)<=3):
                sent=current["sent"]-old["counters"]["sent"]
                retried=current["retried"]-old["counters"]["retried"]
                if 0<=retried<=sent:
                    sequence=old["sequence"]
                    start=old["at"]
                    activity="successful_tx_observed" if sent>0 else "no_successful_tx_increase"
                    ratio=successful_retry(old["counters"],current,stamp_token,stamp_token)
                    prev_counters={"sent":old["counters"]["sent"],"retried":old["counters"]["retried"]}
        if old and sequence!=old["sequence"]:self.correlation.forget(ident)
        self.station[ident]={"sequence":sequence,"radio_id":r.radio_id,"radio_epoch":row["radio_epoch"],"at":reading.observed_at,"start":start,"ratio":ratio,"activity":activity,
            "until":min(row["valid_until"],approval.valid_until,snapshot.field_until),"context":row["context"],
            "controller":controller,"approval":self._station_approval_context(approval),
            "bracket_start":before.at,"bracket_end":after.at,
            "association":association,"stamp":stamp_token,"age":after.age,
            "previous_counters":prev_counters,
            "counters":{"sent":current["sent"],"retried":current["retried"]}}
        return 1

    def plan_station(self,clients,now,workers):
        # Keep existing 3-target controller cap and 45s cooldown. When the
        # extra comparison approval exists, prefer a same-Radio/network
        # cohort (one poor link + two deterministic peers) rather than
        # selecting only poor links across unrelated APs.
        candidates={};cohorts={};bindings={}
        claims={self.token("client",m):m for m in clients}
        for row in self.views:
            ident=row["id"];controller=row["controller"]
            approval=self.station_approvals.get(controller);a=self.approvals.get(controller)
            if not approval or not a or not a.automatic or not approval.permits(a.tag,row["observed_at"],now):continue
            if row["quality_score"] is None or ident not in claims:continue
            internal=self.rows.get(ident)
            if internal is None or not self._client_matches(internal,now) or internal["observed_at"]!=row["observed_at"]:continue
            if not 0<=now-internal["observed_at"]<=180 or not internal["context"]:continue
            claim=clients[claims[ident]]
            if (claim["ap_name"]!=internal["ap_name"] or
                    self.token("association",json.dumps([claim["bssid"],claim["ssid"]]))!=internal["association"]):
                continue
            bindings[ident]=station_target_binding(controller,a,approval,claim,internal["context"])
            ca=self.correlation.approvals.get(controller)
            if ca and ca.permits(approval.tag,row["observed_at"],now):
                group=(controller,internal["radio_id"],internal["radio_epoch"],internal["network"],internal["context"])
                cohorts.setdefault(group,[]).append(row)
            if row["quality_score"]<50:candidates.setdefault(controller,[]).append(row)
        planned=[]
        for controller,poor in candidates.items():
            w=workers.get(controller)
            if not w or "show ap debug client-stats" in getattr(w,"detail_disabled",set()):continue
            if hasattr(w.jobs,"purge_station"):w.jobs.purge_station(now)
            active=[j for j in w.jobs.list(now) if j.name=="show ap debug client-stats" and j.status in ("queued","deferred","running")]
            slots=max(0,3-len(active))
            if not slots:continue
            # Choose a deterministic, bounded same-network cohort if one
            # exists. Peer selection is independent of its current retry.
            ranked=sorted(poor,key=lambda x:(x["quality_score"],x["id"]))
            selected=None
            for target in ranked:
                x=self.rows[target["id"]]
                group=cohorts.get((controller,x["radio_id"],x["radio_epoch"],x["network"],x["context"]),[])
                peers=sorted((r for r in group if r["id"]!=target["id"]),key=lambda r:r["id"])
                if len(peers)>=2:
                    selected=[target,*peers[:2]];break
            if selected is None:selected=ranked
            for row in selected:
                if not slots:break
                ident=row["id"];target=claims[ident]
                if now-self.station_plan.get(ident,-1e20)<45 or any(j.target==target for j in active):continue
                try:
                    j=w.submit_detail("station-"+ident+"-"+str(now//45),"show ap debug client-stats",target,ttl=60,binding=bindings[ident])
                except (RuntimeError,ValueError):continue
                self.station_plan[ident]=now;planned.append(j.job_id);slots-=1
        return planned
