"""BSSID-scoped RF neighbor investigation with optional site-specific settings.

No neighbor MAC/SSID or raw CLI is persisted or published. Neither proximity
nor a matching channel proves a cause.
"""
from dataclasses import dataclass
from datetime import datetime,timezone,timedelta
import hashlib,hmac,json,secrets,time
from collections import defaultdict
from .service_config import safe_path
from .aos8 import channel_info, ParseError
from .ap_detail_evidence import Channel, _segment
from .rf_neighbors import ChannelBlock,candidate,overlap

COMMAND="show ap arm neighbors bssid"
RADIO_SCAN_INTERVAL = 300
OBSERVED_PAIR_MAX_GAP = RADIO_SCAN_INTERVAL + 60
CHECKS=frozenset(("neighbor_layout","bssid_query_receiving_radio_scope","discovered_bssid_mapping",
    "channel_block_semantics","ota_update_timezone","device_clock_sync","discovery_semantics","read_only_permission"))

@dataclass(frozen=True)
class NeighborApproval:
    radio_tag:str
    approved_at:int
    valid_until:int
    automatic:bool
    timezone_minutes:int | None
    blocks:dict | None
    def permits(self,tag,at,now):
        return tag==self.radio_tag and self.approved_at<=at<=now<self.valid_until
    def block(self,band,raw,width=None):
        if not isinstance(raw,str):return None
        if self.blocks is None:
            # Derive only contiguous, unambiguous AOS 8 channels. Cross-check
            # the independently acquired BSS width against the Radio suffix.
            raw = raw.rstrip("*")
            try:
                primary, size = channel_info(raw)
            except ParseError:
                return None
            if not size or width != size:
                return None
            suffix = raw[-1] if raw.endswith(("+","-")) else None
            span = _segment(Channel(band, primary, size, suffix))
            if not span:
                return None
            if band == "2.4GHz":
                channels = (primary,) if size == 20 else tuple(sorted((primary, primary + (4 if suffix == "+" else -4))))
            else:
                base = 5000 if band == "5GHz" else 5950
                channels = tuple((mhz-base)//5 for mhz in range(span[0]+10,span[1],20))
            block = ChannelBlock(band, primary, channels, True)
            return block if block.span() is not None else None
        b=self.blocks.get((band,raw.rstrip("*")))
        if b is None or width is not None and width!=20*len(b.subchannels):return None
        return b
    def timestamp(self,raw):
        if raw is None:return None
        try:
            if self.timezone_minutes is None:
                # Local wall time is a convention, not proof of clock sync.
                return int(datetime.strptime(raw,"%Y-%m-%d %H:%M:%S").timestamp())
            return int(datetime.strptime(raw,"%Y-%m-%d %H:%M:%S").replace(
                tzinfo=timezone(timedelta(minutes=self.timezone_minutes))).timestamp())
        except (TypeError,ValueError,OverflowError,OSError):return None

def load_neighbor_approvals(cfg,radio_approvals,now=None):
    p=safe_path(cfg.root,"config/neighbor-validation.json")
    if not p.exists():return {}
    if p.stat().st_size>128000:raise ValueError("neighbor approval too large")
    d=json.loads(p.read_text(encoding="utf-8"))
    if d=={"version":1,"enabled":False}:return {}
    if not isinstance(d,dict) or set(d)!={"version","enabled","site","contract","controllers"} or d["version"]!=1 or d["enabled"] is not True or d["site"]!=cfg.site or d["contract"]!="aos8-bssid-neighbors-v1":
        raise ValueError("invalid neighbor validation manifest")
    now=int(time.time()) if now is None else now
    rows=d["controllers"]
    if not isinstance(rows,list) or not 1<=len(rows)<=len(radio_approvals):raise ValueError("invalid neighbor targets")
    out={}
    for r in rows:
        keys={"controller","radio_tag","approved_at","valid_until","automatic","timezone_minutes","blocks","reviewed_by","checks"}
        if not isinstance(r,dict) or set(r)!=keys:raise ValueError("invalid neighbor approval")
        a=radio_approvals.get(r["controller"])
        if not a or r["controller"] in out or r["radio_tag"]!=a.tag:raise ValueError("neighbor approval must reference exact Radio approval")
        if type(r["approved_at"]) is not int or type(r["valid_until"]) is not int or not a.approved_at<=r["approved_at"]<=now or not r["approved_at"]<r["valid_until"]<=a.valid_until:
            raise ValueError("invalid neighbor approval lifetime")
        if type(r["automatic"]) is not bool or type(r["timezone_minutes"]) is not int or not -720<=r["timezone_minutes"]<=840:
            raise ValueError("invalid neighbor configuration")
        if not isinstance(r["reviewed_by"],str) or not 1<=len(r["reviewed_by"])<=128 or any(ord(c)<32 for c in r["reviewed_by"]):
            raise ValueError("reviewer reference required")
        if not isinstance(r["checks"],dict) or set(r["checks"])!=CHECKS or any(v is not True for v in r["checks"].values()):
            raise ValueError("all neighbor checks required")
        if not isinstance(r["blocks"],list) or not 1<=len(r["blocks"])<=256:raise ValueError("explicit verified channel blocks required")
        blocks={}
        for x in r["blocks"]:
            if not isinstance(x,dict) or set(x)!={"band","raw","subchannels"} or x["band"] not in ("2.4GHz","5GHz","6GHz") or not isinstance(x["raw"],str) or not isinstance(x["subchannels"],list):
                raise ValueError("invalid channel block")
            raw=x["raw"].rstrip("*")
            ch,width=channel_info(raw)
            b=ChannelBlock(x["band"],ch,tuple(x["subchannels"]),True)
            if b.span() is None or width!=len(b.subchannels)*20 or (x["band"],raw) in blocks:
                raise ValueError("ambiguous or unsupported channel block")
            if raw.endswith("+") and b.subchannels!=(ch,ch+4) or raw.endswith("-") and b.subchannels!=(ch-4,ch):
                raise ValueError("inconsistent 40 MHz secondary channel")
            blocks[(x["band"],raw)]=b
        out[r["controller"]]=NeighborApproval(a.tag,r["approved_at"],r["valid_until"],r["automatic"],r["timezone_minutes"],blocks)
    return out

def width_value(raw):
    if raw in ("20MHz","40MHz","80MHz","160MHz"):return int(raw[:-3])
    return None

class LiveNeighbors:
    def __init__(self,approvals,incidents=None,key=None):
        self.approvals=dict(approvals);self.incidents=incidents
        self.key=key or secrets.token_bytes(32);self.rows={};self.last={};self.last_round={};self.views={}
        self.invalidation_reasons={};self.clear_history={}
        self._observed_prior = {}
    def token(self,bssid):
        return hmac.new(self.key,bssid.encode("ascii"),hashlib.sha256).hexdigest()[:24]
    def attested(self,r,s,now,auto=False):
        a=self.approvals.get(r.controller)
        return bool(a and (not auto or a.automatic) and s and r.valid and
            s.field_tag and now<(s.field_until or 0) and 0<=now-r.observed_at<=90 and
            a.permits(s.field_tag,r.observed_at,now))
    def eligible(self,r,s,q,now,auto=False):
        return bool(self.attested(r,s,now,auto) and q and q.get("observed_at")==r.observed_at and q.get("status")=="PERSISTENT")
    def index(self,radios,snapshots,frames,now):
        current={s.controller:s for s in snapshots}
        by=defaultdict(list)
        for r in radios:
            by[(r.controller,r.ap_name,r.band,r.channel)].append(r)
        possible=defaultdict(list)
        for name,(saved,reading) in frames.items():
            s=current.get(name)
            if not s or not saved or not reading or s.field_connection!=saved.field_connection or not 0<=now-reading.observed_at<=330:
                continue
            anchored={(a["name"],a["ip"]) for a in s.active if "A" in a["roles"]}
            for b in reading.data:
                if not b["service"] or (b["ap_name"],b["ip"]) not in anchored:continue
                matches=by[(name,b["ap_name"],b["band"],b["channel"])]
                if len(matches)!=1:continue
                r=matches[0];a=self.approvals.get(name);raw=r.epoch.rsplit(":",1)[-1]
                width=width_value(b["width"])
                block=a.block(r.band,raw,width) if a and width is not None else None
                possible[b["bssid"]].append((r,s,block))
        # A duplicate BSSID observation is only usable if the same unique
        # physical Radio/context owns it; conflicting duplicates are rejected.
        out={}
        for b,rows in possible.items():
            if len({(r.radio_id,s.field_connection,block) for r,s,block in rows})==1:out[b]=rows[0]
        return out
    def plan(self,index,quality,now,workers):
        self.last={k:v for k,v in self.last.items() if 0<=now-v<=3600}
        by=defaultdict(dict)
        for b,(r,s,block) in index.items():
            if block is None or not self.eligible(r,s,quality.get(r.radio_id),now,True):continue
            if now-self.last.get(r.radio_id,-1e20)<RADIO_SCAN_INTERVAL or now-self.last_round.get(r.controller,-1e20)<60:continue
            group=by[r.controller];rank=(quality[r.radio_id]["score"],-(r.clients or 0),r.radio_id,b)
            if r.ap_id not in group or rank<group[r.ap_id][0]:group[r.ap_id]=(rank,b,r)
        planned=[]
        for name,aps in by.items():
            w=workers.get(name)
            if not w or COMMAND in getattr(w,"detail_disabled",set()):continue
            active=[j for j in w.jobs.list(now) if j.name==COMMAND and j.status in ("queued","deferred","running")]
            active_ap={index[j.target][0].ap_id for j in active if j.target in index}
            remaining=min(2,max(0,5-len(active)))
            if not remaining:continue
            for _,b,r in sorted(aps.values(),key=lambda x:x[0]):
                if not remaining:break
                if r.ap_id in active_ap:continue
                try:j=w.submit_detail("neighbor-"+self.token(b)+"-"+str(now//60),COMMAND,b,ttl=120)
                except (RuntimeError,ValueError):continue
                self.last[r.radio_id]=now;self.last_round[name]=now;remaining-=1;active_ap.add(r.ap_id)
                planned.append(j.job_id)
        return planned

    def _observed_pair(self, reading, index, selected, now):
        """Match two positive, aligned disjoint scans without extending a live view."""
        first, source, block = index[reading.target]
        previous = self._observed_prior.pop(first.radio_id, None)
        at = reading.observed_at
        if (not selected or len(selected) != len(reading.data) or not source.field_connection
                or first.channel != block.primary or abs(at - first.observed_at) > 30
                or any(row["relation"] != "disjoint" or not row["target_id"] for row in selected)):
            return None
        peers = []
        for row in reading.data:
            peer, snapshot, channel = index[row["bssid"]]
            stamp = self.approvals[first.controller].timestamp(row["last_update_raw"])
            if (peer.ap_id == first.ap_id or not snapshot.field_connection
                    or row["discovery"] != "active" or row["band"] != peer.band
                    or row["primary_channel"] != peer.channel or channel.primary != peer.channel
                    or row["width_candidate"] != 20 * len(channel.subchannels)
                    or stamp is None or not 0 <= now - stamp <= 90
                    or max(at, stamp, first.observed_at, peer.observed_at)
                    - min(at, stamp, first.observed_at, peer.observed_at) > 30):
                return None
            peers.append((self.token(row["bssid"]), peer.radio_id, peer.controller, peer.epoch,
                          snapshot.field_connection, snapshot.field_tag))
        scope = (first.controller, first.epoch, source.field_connection, source.field_tag,
                 self.token(reading.target), sorted(peers))
        # Keep only a timestamp and a digest of the scan context across the five-minute gap.
        digest = hashlib.sha256(json.dumps(scope).encode()).digest()
        self._observed_prior[first.radio_id] = at, digest
        if len(self._observed_prior) > 100:
            del self._observed_prior[next(iter(self._observed_prior))]
        if previous and previous[1] == digest and 1 <= at - previous[0] <= OBSERVED_PAIR_MAX_GAP:
            return previous[0], at
        return None

    def ingest(self,reading,controller,snapshot,index,quality,now):
        source=index.get(reading.target)
        if not source:return
        first,s,block=source
        if first.controller!=controller:return
        self.rows.pop(first.radio_id,None)
        self.invalidation_reasons.pop(first.radio_id,None)
        if (reading.status!="success" or not snapshot or snapshot.field_connection!=s.field_connection
            or not 0<=now-reading.observed_at<=30 or block is None or not self.eligible(first,s,quality.get(first.radio_id),now)):
            self.clear_history.pop((first.radio_id,s.field_connection),None)
            self._observed_prior.pop(first.radio_id, None)
            return
        a=self.approvals[controller]
        values=[]
        peer_claims={}
        for n in reading.data:
            second=index.get(n["bssid"]);stamp=a.timestamp(n["last_update_raw"])
            result={"relation":"unknown","overlap_mhz":None,"candidate":None,"confidence":"unavailable",
                    "reason":"neighbor_not_mapped_or_attested"}
            name=None;target_at=None;target_id=None;target_context=None;target_until=None
            if second:
                r,other,b=second
                if r.radio_id==first.radio_id:continue
                name=r.ap_name;target_at=r.observed_at
                # A different reported raw channel suffix is contrary evidence.
                if b and self.attested(r,other,now) and n["channel_raw"].rstrip("*")==r.epoch.rsplit(":",1)[-1].rstrip("*"):
                    target_id=r.radio_id;target_context=other.field_connection
                    target_until=min(other.field_until,self.approvals[r.controller].valid_until)
                    automatic = a.blocks is None or self.approvals[r.controller].blocks is None
                    result=candidate(first,r,block,b,n,now,neighbor_at=stamp,mapping_verified=True,
                                     field_validated=not automatic, observed=automatic,
                                     first_persistent=True,second_persistent=self.eligible(r,other,quality.get(r.radio_id),now))
                    q=quality.get(r.radio_id,{})
                    if (result["candidate"] in ("RF05","RF06") and q.get("incident_id")
                        and type(q.get("valid_until")) is int and now<q["valid_until"]):
                        peer_claims[r.radio_id]=(r,other.field_tag+"|"+other.field_connection+"|"+r.epoch,
                                                  q["incident_id"],min(target_until,q["valid_until"]))
            values.append({"neighbor_id":self.token(n["bssid"]),"ap_name":name,"band":n["band"],"channel":n["primary_channel"],
                           "width":n["width_candidate"],"snr":n["snr"],"discovery":n["discovery"],"neighbor_at":stamp,
                           "target_radio_at":target_at,"target_id":target_id,"target_context":target_context,"target_until":target_until,
                           **{k:result[k] for k in ("relation","overlap_mhz","candidate","confidence","reason")}})
        # Retain strongest/candidate observations only, with explicit cap.
        values.sort(key=lambda x:(x["candidate"] is None,-(x["snr"] if x["snr"] is not None else -100),x["neighbor_id"]))
        selected=values[:100]
        truncated=len(values)>100
        self.rows[first.radio_id]={"radio_at":first.observed_at,"context":s.field_connection,
            "observed_at":reading.observed_at,"until":min(a.valid_until,s.field_until),"rows":selected,"truncated":truncated}
        self.rows[first.radio_id]["observed_pair"] = self._observed_pair(reading, index, selected, now)
        clear_key=(first.radio_id,s.field_connection)
        is_clear=(a.blocks is not None and not truncated and all(
            x.get("candidate") not in ("RF05","RF06")
            and x.get("relation")=="disjoint"
            and x.get("reason") not in ("neighbor_not_mapped_or_attested","target_context_changed",
                                        "target_attestation_expired","stale_neighbor_evidence",
                                        "target_congestion_not_current")
            for x in selected))
        if is_clear:
            prev=self.clear_history.get(clear_key)
            if prev is not None and 1<=reading.observed_at-prev[1]<=180:
                self.clear_history[clear_key]=(prev[1],reading.observed_at)
            else:
                self.clear_history[clear_key]=(reading.observed_at,reading.observed_at)
        else:
            self.clear_history.pop(clear_key,None)
        if len(self.clear_history)>100:
            keep_c=sorted(self.clear_history,key=lambda k:self.clear_history[k][1],reverse=True)[:100]
            self.clear_history={k:self.clear_history[k] for k in keep_c}
        candidates=[x for x in selected if x["candidate"] in ("RF05","RF06")][:20]
        matches=[{k:x[k] for k in ("ap_name","band","channel","width","snr","discovery","neighbor_at","target_radio_at","relation","overlap_mhz","candidate","confidence")}
                 for x in candidates]
        if matches and self.incidents:
            source_context=s.field_tag+"|"+s.field_connection+"|"+first.epoch
            self.incidents.record_neighbors(first,quality[first.radio_id],reading.observed_at,matches,
                source_context=source_context,peer_claims=[peer_claims.get(x["target_id"]) for x in candidates])
        if len(self.rows)>100:
            keep=sorted(self.rows,key=lambda k:self.rows[k]["observed_at"],reverse=True)[:100]
            self.rows={k:self.rows[k] for k in keep}
    def current_matches_for(self,radio_id):
        """Return currently valid RF05/RF06 neighbor match dicts from the latest published view."""
        view=self.views.get(radio_id)
        if not isinstance(view,dict):
            return ()
        fields=("ap_name","band","channel","width","snr","discovery","neighbor_at",
                "target_radio_at","relation","overlap_mhz","candidate","confidence")
        return tuple({k:x[k] for k in fields} for x in view.get("rows",())
                     if isinstance(x,dict) and x.get("candidate") in ("RF05","RF06"))[:20]
    def invalidation_for(self,radio,snapshot):
        """Return recorded invalidation reason for this exact Radio observation/context if view dropped."""
        if snapshot is None or not getattr(snapshot,"field_connection",None):
            return None
        info=self.invalidation_reasons.get(radio.radio_id)
        if info and info[0]==radio.observed_at and info[1]==snapshot.field_connection:
            return info[2]
        return None
    def validated_rf07_window(self,radio,snapshot,now,*,observed=False):
        """Return (start, end) of consecutive verified non-truncated clear scans, never fabricating overlap."""
        if snapshot is None or not getattr(snapshot,"field_connection",None):
            return None
        view=self.views.get(radio.radio_id)
        if (not isinstance(view,dict) or view.get("truncated") is not False
                or view.get("radio_at")!=radio.observed_at or view.get("context")!=snapshot.field_connection
                or now>=view.get("until",0) or not 0<=now-view.get("observed_at",-1)<=180):
            return None
        rows=view.get("rows",())
        if any(not isinstance(x,dict) or x.get("candidate") in ("RF05","RF06")
               or x.get("relation")!="disjoint"
               or x.get("reason") in ("neighbor_not_mapped_or_attested","target_context_changed",
                                      "target_attestation_expired","stale_neighbor_evidence",
                                      "target_congestion_not_current")
               for x in rows):
            return None
        if observed or self.approvals[radio.controller].blocks is None:
            pair = self.rows.get(radio.radio_id, {}).get("observed_pair")
            if (not pair or not rows or pair[1] != view["observed_at"]
                    or not self.attested(radio, snapshot, now)
                    or any(not 0 <= now - row["neighbor_at"] <= 90 for row in rows)):
                return None
            return pair
        hist=self.clear_history.get((radio.radio_id,snapshot.field_connection))
        if not hist or hist[1]!=view["observed_at"] or not 1<=hist[1]-hist[0]<=180:
            return None
        return hist
    def publish(self,radios,snapshots,quality,now,*,reconcile_incidents=True):
        rs={r.radio_id:r for r in radios};by={s.controller:s for s in snapshots}
        self._observed_prior = {rid: prior for rid, prior in self._observed_prior.items()
                                if 0 <= now - prior[0] <= OBSERVED_PAIR_MAX_GAP}
        kept_rows={}
        for k,v in self.rows.items():
            if 0<=now-v["observed_at"]<=180 and now<v["until"]:
                kept_rows[k]=v
            else:
                self.invalidation_reasons[k]=(v["radio_at"],v["context"],"expired_or_stale")
                self.clear_history.pop((k,v["context"]),None)
        self.rows=kept_rows
        self.views={}
        for rid,v in self.rows.items():
            r=rs.get(rid);s=by.get(r.controller) if r else None
            if not r or not s:continue
            if s.field_connection!=v["context"]:
                self.invalidation_reasons[rid]=(r.observed_at,s.field_connection,"context_mismatch")
                self.clear_history.pop((rid,v["context"]),None)
                self._observed_prior.pop(rid, None)
                continue
            if r.observed_at!=v["radio_at"]:
                continue
            if not self.eligible(r,s,quality.get(rid),now):
                self.invalidation_reasons[rid]=(r.observed_at,s.field_connection,"expired_or_stale")
                self.clear_history.pop((rid,v["context"]),None)
                continue
            shown=[]
            invalidated_row=False
            for item in v["rows"]:
                x=dict(item);target=rs.get(x.get("target_id"));other=by.get(target.controller) if target else None
                if x.get("target_id") and (not target or not other or target.observed_at!=x["target_radio_at"] or
                    other.field_connection!=x["target_context"] or not self.attested(target,other,now)):
                    x.update(candidate=None,confidence="unavailable",relation="unknown",overlap_mhz=None,
                             reason="target_context_changed")
                    invalidated_row=True
                elif x.get("target_until") is not None and now>=x["target_until"]:
                    x.update(candidate=None,confidence="unavailable",relation="unknown",overlap_mhz=None,
                             reason="target_attestation_expired")
                    invalidated_row=True
                elif x["candidate"] and (x.get("neighbor_at") is None or x.get("target_radio_at") is None
                    or not 0<=now-x["neighbor_at"]<=90 or not 0<=now-x["target_radio_at"]<=90):
                    x.update(candidate=None,confidence="unavailable",reason="stale_neighbor_evidence")
                    invalidated_row=True
                elif x["candidate"] and not self.eligible(target,other,quality.get(target.radio_id),now):
                    x.update(candidate=None,confidence="unavailable",reason="target_congestion_not_current")
                    invalidated_row=True
                shown.append(x)
            if invalidated_row or v["truncated"] or any(x.get("candidate") in ("RF05","RF06") for x in shown):
                self.clear_history.pop((rid,v["context"]),None)
            self.invalidation_reasons.pop(rid,None)
            self.views[rid]={**{k:v[k] for k in ("radio_at","context","observed_at","until","truncated")},"rows":shown}
        if len(self.invalidation_reasons)>100:
            for k in list(self.invalidation_reasons)[:-100]:
                del self.invalidation_reasons[k]
        if reconcile_incidents and self.incidents:
            for r in radios:
                q=quality.get(r.radio_id);s=by.get(r.controller)
                if not q or q.get("status")!="PERSISTENT" or not q.get("incident_id") or not s or not s.field_tag or not s.field_connection:
                    continue
                active_matches=self.current_matches_for(r.radio_id)
                rf07_reason="neighbor_evidence_unverified"
                view=self.views.get(r.radio_id)
                if view is not None:
                    if view.get("truncated"):
                        rf07_reason="neighbor_evidence_incomplete"
                    elif any(row.get("reason") in ("stale_neighbor_evidence","target_attestation_expired") for row in view.get("rows",())):
                        rf07_reason="neighbor_observation_expired"
                    elif view.get("rows"):
                        rf07_reason="neighbor_explanation_unclear"
                else:
                    inv=self.invalidation_for(r,s)
                    if inv=="expired_or_stale":
                        rf07_reason="neighbor_observation_expired"
                    elif inv=="context_mismatch":
                        rf07_reason="neighbor_context_mismatch"
                source_context=s.field_tag+"|"+s.field_connection+"|"+r.epoch
                self.incidents.reconcile_neighbors(
                    r,q,source_context,now,active_matches=active_matches,
                    rf07_retracted_reason=rf07_reason)
        return self.views
    def clear(self):
        self.rows.clear();self.views={};self.invalidation_reasons.clear();self.clear_history.clear()
        self._observed_prior.clear()
