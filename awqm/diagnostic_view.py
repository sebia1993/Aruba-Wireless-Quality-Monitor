"""Bounded, read-only view of field-unvalidated Radio observations.

The writer publishes snapshots; browser refresh does not trigger SSH. Radio
identifiers contain wired MACs internally and are replaced by opaque tokens.
No client MAC, username, SSID or raw CLI data is included in this interface.
"""
import hashlib,hmac,secrets,re,sqlite3,ipaddress
from copy import deepcopy
from threading import RLock
from .analysis import explain_radio_metrics
from .field_validation import approval_status
from .model import number
from .reporting import csv_report,html_report,WINDOWS,timestamp
from .search_filters import ATTENTION_RISK_STATES, validate_filters, matches
from .cluster_transition_archive import history_page as cl02_history_page
from .selected_history import (COMMAND_IDS, MAX_DISCLOSURE_DAYS, MAX_TIMESTAMP,
                               receipt_summary, validate_disclosure_days)

# The live merger assigns site:wired-MAC and appends the physical Radio ID.
# Never group legacy or malformed identities by display name or IP.
_AP_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}:(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", re.ASCII)
# Retain the established dashboard band order for dual-band APs. This is
# presentation order only, not Radio identity, capability or quality ranking.
_BAND_ORDER = {"5GHz": 0, "2.4GHz": 1, "6GHz": 2}
_POLICY_STATES = frozenset(("NORMAL", "WATCH", "DETECTED", "PERSISTENT",
                            "RECOVERING", "RESOLVED", "UNKNOWN"))
_RISK_ORDER = {"PERSISTENT":0, "DETECTED":1, "WATCH":2, "RECOVERING":3, "UNKNOWN":4, "NORMAL":5, "RESOLVED":5}
_RF_METRICS = (("utilization", 0, 100), ("interference", 0, 100), ("noise", -130, 0))


def _rf_assessment(row, complete, counts, evidence, checked_at, published_at, stale):
    """Explain this stored sample at read time without advancing its policy state."""
    now = int(checked_at)
    status = approval_status(evidence, now, not stale)
    if not evidence and row.get("approval_until") and not stale:
        # Pre-existing publishers can supply an actual ledger evaluation without
        # a separate current identity receipt. Its own deadline still applies.
        status = "verified" if now < row["approval_until"] else "expired"
    result = dict(mode="withheld", score=None, reason=None, fields=[], dominant=None,
                  risk_evidence=None, checked_at=checked_at, valid_until=None, approval_status=status)
    max_age = 360 if evidence.get("sample_max_age") == 360 else 90
    attested = (status == "verified" and _quality_visible(row, stale, now)
                and row.get("quality_score") is not None)
    if stale or row["freshness"] != "observed" or not 0 <= now - row["observed_at"] <= max_age:
        result["reason"] = "stale"
    elif row["radio_slot"] is None and not attested:
        result["reason"] = "identity_unconfirmed"
    else:
        missing = [key for key, _, _ in _RF_METRICS if row[key] is None]
        invalid = [key for key, low, high in _RF_METRICS
                   if row[key] is not None and number(row[key], low, high) is None]
        if missing:
            result.update(reason="metrics_missing", fields=missing)
        elif invalid:
            result.update(reason="metrics_invalid", fields=invalid)
        elif not complete:
            result["reason"] = "incomplete"
        else:
            score, dominant = explain_radio_metrics(row["utilization"], row["interference"], row["noise"])
            deadline = min(published_at + 21, row["observed_at"] + max_age + 1)
            # Manifest expiry is exclusive; identity age and sample age include
            # their final second. Bound all displayed reasons to that evidence.
            if type(evidence.get("valid_until")) is int and now < evidence["valid_until"]:
                deadline = min(deadline, evidence["valid_until"])
            if type(evidence.get("identity_until")) is int and now <= evidence["identity_until"]:
                deadline = min(deadline, evidence["identity_until"] + 1)
            result.update(mode="reference", score=score, dominant=dominant, valid_until=deadline)
            if attested:
                result.update(mode="attested", score=row["quality_score"],
                              valid_until=min(deadline, row["approval_until"]))
                if row["risk_status"] in _POLICY_STATES and row["risk_status"] != "UNKNOWN":
                    result["risk_evidence"] = dict(state=row["risk_status"],
                                                   consecutive_bad=counts[0], consecutive_good=counts[1])
    return result

def _quality_visible(row, stale, now):
    return (not stale and row["freshness"]=="observed"
            and (row.get("approval_until") or 0)>now)

def _physical_ap(row):
    ap, radio = row.get("ap_id"), row.get("radio_id")
    if (isinstance(ap,str) and _AP_ID.fullmatch(ap) and isinstance(radio,str)
            and radio.startswith(ap+":") and re.fullmatch(r"[0-9]+",radio[len(ap)+1:],re.ASCII)):
        return ap
    return None


def _ap_summary(members, stale, now):
    """Summarize only the Radio rows included by this request, before AP pagination."""
    controllers = sorted({row["controller"] for row in members})
    bands = sorted({row["band"] for row in members})
    observed = sum(not stale and row["freshness"] == "observed" for row in members)
    stamps = {row["observed_at"] for row in members}
    counts = [row["clients"] for row in members]
    comparable = (observed == len(members) and len(controllers) == 1 and len(stamps) == 1
                  and 0 <= now - members[0]["observed_at"] <= 90 and None not in counts)
    total_clients = sum(counts) if comparable else None
    if total_clients is not None and total_clients > 2**53-1:
        total_clients = None
    states = [row["risk_status"] if _quality_visible(row, stale, now) else "UNKNOWN" for row in members]
    state = min(states, key=lambda key:_RISK_ORDER.get(key, 4))
    return {"radio_count":len(members), "observed_radio_count":observed, "controllers":controllers,
            "bands":bands, "risk_status":state, "client_sum":total_clients}

class DiagnosticView:
    def __init__(self,store,clock,key=None,incidents=None,association_history=None,
                 selected_history=None, selected_controllers=(),
                 selected_disclosure_days=MAX_DISCLOSURE_DAYS):
        if store.mode!="diagnostic":raise ValueError("diagnostic store required")
        self.store=store;self.clock=clock;self.key=key or secrets.token_bytes(32)
        self.lock=RLock();self.rows=[];self.index={};self.meta={};self.incidents=incidents;self.association_history=association_history;self.client_rows=[];self.client_enabled=False;self.neighbor_views={};self.neighbor_enabled=False
        self.publication_revision=0;self.ap_index={};self.inventory_filters={}
        self.rf_approvals={}
        if selected_history is not None and selected_history.store is not store:
            raise ValueError("selected history store mismatch")
        self.selected_history=selected_history
        self.selected_controllers=frozenset(selected_controllers)
        self.selected_disclosure_days=validate_disclosure_days(selected_disclosure_days)
    def token(self,radio_id):
        return hmac.new(self.key,radio_id.encode("utf-8"),hashlib.sha256).hexdigest()[:32]
    def resolve_radio(self,token):
        with self.lock:
            radio_id=self.index.get(token)
            if radio_id is None:return None
            row=next((r for r in self.rows if r["id"]==token),None)
            label=f"{row['ap_name']} · {row['band']}" if row else token[:16]
            return radio_id,label
    def radio_present(self,radio_id):
        with self.lock:
            return self.token(radio_id) in self.index
    def publish(self,result,current=(),available=True,quality=None,client_views=(),client_enabled=False,neighbor_views=None,neighbor_enabled=False,anchor_views=None,inventory_claims=None):
        now=int(self.clock())
        with self.lock:
            self.inventory_filters={}
            self.rf_approvals=dict(result.get("rf_approvals") or {})
            if available:
                snapshot=self.store.snapshot()
                if snapshot["pending_writes"]:
                    # A multi-file write has not completed. Do not publish a new
                    # coherent view or treat prior observations as current.
                    self.rows=[dict(r,freshness="stale_or_unconfirmed") for r in self.rows]
                    available=False
                current=set(current) if available else set()
                rows=[];index={};ap_index={}
                for r in snapshot["radios"]:
                    if r["source"]!="aos8-cli-unvalidated":continue
                    token=self.token(r["radio_id"])
                    index[token]=r["radio_id"]
                    physical=_physical_ap(r)
                    if physical is not None:ap_index[token]=physical
                    live=(r["radio_id"],r["observed_at"]) in current
                    q=(quality or {}).get(r["radio_id"],{})
                    approved=bool(live and q.get("observed_at")==r["observed_at"] and now<q.get("valid_until",0))
                    if approved and physical and inventory_claims:
                        key=(r["controller"],physical.split(":",1)[1],r["ap_name"],r["band"],r["channel"],r["observed_at"])
                        claim=inventory_claims.get(key)
                        if claim and claim[3]==q.get("approval") and now<claim[2]:
                            addr,group,until,_=claim
                            self.inventory_filters[token]=(self.token("inventory-ip\0"+addr),
                                self.token("inventory-group\0"+group) if group else None,min(until,q["valid_until"]))
                    clients = r.get("clients")
                    rows.append(dict(id=token,ap_name=r["ap_name"],controller=r["controller"],band=r["band"],
                        radio_slot=r["radio_id"][len(physical)+1:] if physical else None,
                        clients=clients if type(clients) is int and 0 <= clients <= 2**53-1 else None,
                        channel=r["channel"],utilization=r["utilization"],interference=r["interference"],
                        noise=r["noise"],observed_at=r["observed_at"],
                        freshness="observed" if live else "stale_or_unconfirmed",
                        quality="local_operator_attested" if approved else "unvalidated",
                        quality_score=q.get("score") if approved else None,
                        _rf_complete=r["complete"], _rf_counts=(q.get("consecutive_bad"),q.get("consecutive_good")),
                        risk_status=q.get("status") if approved else "UNKNOWN",
                        approval=q.get("approval") if approved else None,
                        approval_until=q.get("valid_until") if approved else None,
                        incident_id=q.get("incident_id") if approved else None,
                        ap_anchor=deepcopy((anchor_views or {}).get(r["radio_id"])) if live else None))
                if available:
                    # Public list/search ordering must not depend on the private
                    # identity format or a name-to-physical-ID migration.
                    # Keep a deterministic tie-breaker for duplicate AP names
                    # and multiple Radio observations; never merge them.
                    rows.sort(key=lambda r:(r["ap_name"].casefold(),r["controller"].casefold(),
                                            _BAND_ORDER.get(r["band"],3),r["band"],
                                            str(r["channel"]),r["id"]))
                    self.rows=rows;self.index=index;self.ap_index=ap_index
            else:
                self.rows=[dict(r,freshness="stale_or_unconfirmed") for r in self.rows]
            self.neighbor_enabled=bool(neighbor_enabled)
            self.neighbor_views=dict(neighbor_views or {}) if available else {}
            self.client_enabled=bool(client_enabled)
            self.client_rows=[dict(r) for r in client_views] if available else []
            self.meta={"published_at":now,"field_validated":False,"mode":"diagnostic",
                "coherent_controllers":result.get("coherent_controllers"),
                "expected_controllers":result.get("expected_controllers"),
                "mapped_radios":result.get("mapped_radios"),
                "active_clients":result.get("active_clients"),
                "association_coverage":result.get("association_coverage"),
                "unresolved_radios":result.get("unresolved_radios"),
                "client_conflicts":result.get("client_conflicts"),
                "storage_error":result.get("storage_error"),"cluster":result.get("cluster") if available else None,
                "paused":bool(result.get("paused")),"operations":result.get("operations"),
                "available":bool(available),"quality_scope":"locally_attested_radio_only"}
            self.publication_revision+=1
    def notification(self):
        with self.lock:
            at=self.meta.get("published_at");now=int(self.clock())
            return {"type":"publication","revision":self.publication_revision,
                    "available":bool(self.meta.get("available") and at is not None and 0<=now-at<=20)}
    def page(self,query="",page=1,size=100,*,token=None,ap_radio_token=None,controller="",band="",freshness="",risk_status="",inventory_ip="",ap_group="",
             channel="",sort="name",grain="radio",export=False):
        validate_filters(controller,band)
        if not isinstance(freshness,str) or freshness not in ("","observed","stale_or_unconfirmed"):
            raise ValueError("invalid Radio freshness filter")
        if not isinstance(risk_status,str) or (risk_status not in ("", "attention") and risk_status not in _POLICY_STATES):
            raise ValueError("invalid Radio policy status filter")
        if channel and (not isinstance(channel,str) or not re.fullmatch(r"[1-9][0-9]{0,2}",channel) or int(channel)>255):
            raise ValueError("invalid channel")
        if sort not in ("name","risk","utilization","interference","recent") or grain not in ("radio","ap"):
            raise ValueError("invalid observation order or grouping")
        if not isinstance(query,str) or len(query)>128 or not 1<=page<=10000 or not 1<=size<=(5000 if export else 100):
            raise ValueError("invalid query")
        query=query.casefold()
        ip_token=self.token("inventory-ip\0"+str(ipaddress.ip_address(inventory_ip))) if inventory_ip else None
        if not isinstance(ap_group,str) or len(ap_group)>128 or any(ord(c)<32 for c in ap_group):
            raise ValueError("invalid AP group")
        group_token=self.token("inventory-group\0"+ap_group) if ap_group else None
        with self.lock:
            meta=dict(self.meta);meta.pop("operations",None)
            checked_at=self.clock()
            now=int(checked_at)
            stale=not meta.get("available") or not 0<=now-meta.get("published_at",0)<=20
            if ap_radio_token is not None:
                physical=self.ap_index.get(ap_radio_token)
                rows=[r for r in self.rows if physical is not None and self.ap_index.get(r["id"])==physical]
            elif token is None:
                rows=[r for r in self.rows if any(query in str(r[k]).casefold() for k in ("ap_name","controller","band","channel","id"))]
            else:
                rows=[r for r in self.rows if r["id"]==token]
            rows=[r for r in rows if matches(r,controller,band)]
            if channel:
                rows=[r for r in rows if str(r["channel"])==channel]
            if ip_token or group_token:
                eligible={token for token,(ip,group,until) in self.inventory_filters.items()
                          if not stale and now<until and (not ip_token or ip_token==ip)
                          and (not group_token or group_token==group)}
                rows=[r for r in rows if r["id"] in eligible]
            if freshness:
                # Match the same public freshness that will be returned, not
                # the cached value from an expired coordinator publication.
                # Filter before counts and pagination; do not infer AP Down.
                rows=[r for r in rows if
                      ("stale_or_unconfirmed" if stale else r["freshness"])==freshness]
            if risk_status:
                # Match the same expiry-masked state as the public response,
                # not a retained internal score or historical Incident state.
                wanted = ATTENTION_RISK_STATES if risk_status=="attention" else {risk_status}
                rows=[r for r in rows if
                      (r["risk_status"] if _quality_visible(r,stale,now) else "UNKNOWN") in wanted]
            if sort=="risk":
                rows.sort(key=lambda r:_RISK_ORDER.get(r["risk_status"] if _quality_visible(r,stale,now) else "UNKNOWN",4))
            elif sort!="name":
                metric="observed_at" if sort=="recent" else sort
                rows.sort(key=lambda r: (r[metric] is None, -(r[metric] or 0)))
            if grain=="ap":
                # Only the physical identity recorded at collection can group Radios.
                # The public row carries an opaque Radio anchor, never the hardware ID.
                groups={}
                for row in rows:
                    physical=self.ap_index.get(row["id"])
                    if physical:
                        groups.setdefault(physical,[]).append(row)
                rows=[group[0] for group in groups.values()]
            data=[]
            for r in rows[(page-1)*size:page*size]:
                x=dict(r)
                complete=x.pop("_rf_complete")
                counts=x.pop("_rf_counts")
                if not export:
                    x["rf_assessment"]=_rf_assessment(r,complete,counts,self.rf_approvals.get(r["controller"],{}),
                                                      checked_at,meta.get("published_at",0),stale or meta.get("paused"))
                if grain=="ap":
                    x["ap_summary"]=_ap_summary(groups[self.ap_index[r["id"]]],stale,now)
                if stale:x["freshness"]="stale_or_unconfirmed"
                anchor=x.pop("ap_anchor",None)
                if not stale and x["freshness"]=="observed" and anchor:
                    observations=[{k:v for k,v in a.items() if k!="valid_until"} for a in anchor["observations"]
                        if now<a["valid_until"] and 0<=now-a["observed_at"]<=600]
                    x["ap_anchor"]={**anchor,"observations":observations} if observations else None
                else:x["ap_anchor"]=None
                if not _quality_visible(r,stale,now):
                    x.update(quality="unvalidated",quality_score=None,risk_status="UNKNOWN",approval=None,approval_until=None,incident_id=None)
                data.append(x)
            if stale:
                for k in ("coherent_controllers","mapped_radios","active_clients","unresolved_radios","client_conflicts"):meta[k]=None
                meta["available"]=False;meta["cluster"]=None
            elif meta.get("cluster"):
                # Do not expose expired resource attestation metadata, even
                # between coordinator publications.
                meta["cluster"]=deepcopy(meta["cluster"])
                transition=meta["cluster"].get("transition_review")
                if transition and transition.get("status") in ("transition_observation","comparison_observation"):
                    until=transition.pop("valid_until",None)
                    if (meta.get("paused") or until is None or now>=until
                        or not 0<=now-transition["current_start"]<=90):
                        meta["cluster"]["transition_review"]={"status":"not_evaluated","reason":"stale_or_paused"}
                for node in meta["cluster"].get("nodes",[]):
                    review=node.get("load_review")
                    if review and review.get("status") in ("review_candidate","recovery_observation"):
                        until=review.pop("valid_until",None)
                        if meta.get("paused") or until is None or now>=until or any(not 0<=now-review[k]<=90 for k in ("cpu_at","datapath_at","radio_at")):
                            node["load_review"]={"status":"not_evaluated","reason":"stale_or_paused"}
                        elif review.get("common_incident_review",{}).get("status")=="review_pairs":
                            common=review["common_incident_review"]
                            common_until=common.pop("valid_until",None)
                            if common_until is None or now>=common_until or any(
                                    not 0<=now-p["window_start"]<=90 for p in common["pairs"]):
                                review["common_incident_review"]={"status":"not_evaluated","reason":"stale_or_paused"}
                    for item in node.get("ap_anchors",{}).values():
                        until=item.pop("valid_until",None)
                        if item.get("status")=="observed" and (until is None or now>=until or not 0<=now-item["observed_at"]<=600):
                            item.update(status="stale",total=None,matched=None,unmatched=None)
                    for label,resource in node.get("resources",{}).items():
                        until=resource.pop("valid_until",None)
                        if resource.get("status")=="observed" and (until is None or now>=until
                            or not 0<=now-resource["observed_at"]<=(360 if label=="memory" else 240)):
                            resource.update(status="stale",data=None)
            return {**meta,"rows":data,"total":len(rows),"page":page,"size":size,"inventory_radios":len(self.rows)}
    def physical_interest_target(self, anchor):
        """Return a private identity only for a Radio with a validated AP mapping."""
        with self.lock:
            return self.ap_index.get(anchor)

    def physical_interest_anchors(self, fingerprints, ap_fingerprint):
        """Resolve saved APs against one cached publication, including sibling Radio changes."""
        anchors = {}
        with self.lock:
            current = bool(self.meta.get("available") and 0 <= int(self.clock())-self.meta["published_at"] <= 20)
            seen = {}
            for row in self.rows:
                physical = self.ap_index.get(row["id"])
                if physical is None:
                    continue
                if physical not in seen:
                    seen[physical] = ap_fingerprint(physical)
                fingerprint = seen[physical]
                if fingerprint in fingerprints:
                    observed = current and row["freshness"] == "observed"
                    if fingerprint not in anchors or (observed and not anchors[fingerprint][2]):
                        anchors[fingerprint] = (row["id"], row["ap_name"], observed)
        return anchors

    def ap_radios(self,token,page=1,size=20,*,ap_fingerprint=None):
        """Resolve an opaque Radio token to stored physical AP identity.

        Reuse freshness/attestation masking, including stale retained rows.
        This lists known Radio observations only, not AP availability or inventory.
        """
        if not isinstance(token,str) or not re.fullmatch(r"[0-9a-f]{32}",token):
            raise ValueError("invalid Radio")
        with self.lock:
            result=self.page(page=page,size=size,ap_radio_token=token)
            physical=self.ap_index.get(token)
            # Domain-separated, process-scoped opaque group key; not an
            # address, inventory identifier or additional lookup capability.
            identity=ap_fingerprint(physical) if physical is not None and ap_fingerprint else physical
            group_id=self.token("physical-ap\x00"+identity) if identity is not None else None
            return {**{k:result.get(k) for k in ("available","published_at","rows","total","page","size")},
                    "identity_available":physical is not None,"group_id":group_id}
    def operation_status(self):
        with self.lock:
            now=int(self.clock())
            published=self.meta.get("published_at")
            current=published is not None and 0<=now-published<=20
            return {"published_at":published,"current":current,
                    "state":self.meta.get("operations") if current else None}
    def manual_target(self,token):
        # Deliberately return only an attested current persistent congestion
        # target. Never use a free-form device address, CLI or client MAC.
        from .manual_jobs import ReservationRejected,bind_ap
        with self.lock:
            now=int(self.clock())
            if not self.meta.get("available") or self.meta.get("paused") or not 0<=now-self.meta.get("published_at",0)<=20:
                raise ReservationRejected("observation_unavailable")
            row=next((r for r in self.rows if r["id"]==token),None)
            if (not row or row["freshness"]!="observed" or row["quality"]!="local_operator_attested"
                or row["risk_status"]!="PERSISTENT" or (row.get("approval_until") or 0)<=now
                or not 0<=now-row["observed_at"]<=90 or row["utilization"] is None or row["utilization"]<75):
                raise ReservationRejected("current_attested_congestion_required")
            rid=self.index.get(token,"")
            # Internal IDs are site:wired-MAC:physical-Radio. Only a digest
            # leaves this method; the HTTP receipt omits even that digest.
            try:mac=rid.split(":",1)[1].rsplit(":",1)[0]
            except IndexError:raise ReservationRejected("physical_ap_identity_unavailable") from None
            return {**{k:row[k] for k in ("controller","ap_name","observed_at")},"binding":bind_ap(mac)}
    def cluster_transition_history(self,start,end,page=1,size=20):
        return cl02_history_page(self.store,int(self.clock()),start,end,page,size)

    def selected_history_capacity(self):
        """Admin-only caller; unavailable is distinct from empty or disabled."""
        archive=self.selected_history
        if archive is None:
            return {"enabled":False,"available":False}
        if not self.store.lock.acquire(blocking=False):
            return {"enabled":True,"available":False}
        try:
            now=int(self.clock())
            if not 0 <= now <= MAX_TIMESTAMP:
                raise ValueError("selected history clock unavailable")
            days=validate_disclosure_days(self.selected_disclosure_days)
            floor=max(0,now-days*86400)
            return {"enabled":True,"available":True,"disclosure_days":days,
                    **archive.capacity(floor)}
        except (ValueError,TypeError,OverflowError,RuntimeError,OSError,sqlite3.Error):
            return {"enabled":True,"available":False}
        finally:
            self.store.lock.release()

    def selected_history_page(self,controller,command_id,start,end,limit=20,after=None):
        # HTTP handler authorizes and audits before invoking this internal
        # read model. No operation changes, queue admission or SSH.
        if self.selected_history is None:
            return {"enabled":False,"rows":[],"next_cursor":None}
        if controller not in self.selected_controllers or command_id not in COMMAND_IDS:
            raise ValueError("invalid selected history scope")
        if not self.store.lock.acquire(blocking=False):
            raise RuntimeError("storage busy")
        try:
            # A restored backup or a manually crafted old query must not
            # reopen expired receipt history. Re-evaluate on every page.
            try:
                now=int(self.clock())
            except (TypeError, ValueError, OverflowError):
                raise RuntimeError("selected history clock unavailable") from None
            if not 0 <= now <= MAX_TIMESTAMP:
                raise RuntimeError("selected history clock unavailable")
            days=validate_disclosure_days(self.selected_disclosure_days)
            floor=max(0,now-days*86400)
            page,cursor=self.selected_history.query(controller,COMMAND_IDS[command_id],
                                                    start,end,limit=limit,after=after,not_before=floor)
        finally:
            self.store.lock.release()
        return {"enabled":True,"controller":controller,"command_id":command_id,
                "time_basis":"receipt_time","snapshot":False,
                "disclosure_days":days,"disclosure_floor":floor,"disclosure_limited":start<floor,
                "rows":[receipt_summary(row,self.token) for row in page],
                "next_cursor":None if cursor is None else
                    {"received_at":cursor[0],"receipt_id":cursor[1]}}
    def association_page(self,ident,page,**filters):
        if self.association_history is None:return {"enabled":False,"rows":[],"total":0,"page":page,"size":50}
        return self.association_history.page(int(self.clock()),ident,page,**filters)
    def history(self,token,start,end,resolution="raw"):
        if (not isinstance(token,str) or len(token)!=32 or resolution not in WINDOWS
            or type(start) is not int or type(end) is not int or not 0<=start<end or end-start>WINDOWS[resolution]):
            raise ValueError("invalid history request")
        with self.lock:rid=self.index.get(token)
        if rid is None:raise ValueError("unknown Radio")
        # Covers a full ordinary 30-day/365-day series without unbounded
        # export. Multiple configuration epochs per bucket can hit the cap.
        limit=2000 if resolution=="raw" else 9000
        if not self.store.lock.acquire(blocking=False):raise RuntimeError("storage busy")
        try:
            if self.store.pending_count():raise RuntimeError("storage pending")
            samples=self.store.history(rid,start,end,resolution,limit+1)
        finally:self.store.lock.release()
        if any(r.get("source")!="aos8-cli-unvalidated" for r in samples):raise ValueError("invalid diagnostic provenance")
        if resolution=="raw":
            fields=("ap_name","controller","band","channel","observed_at","observed_at_kst","utilization","interference","noise","context_id","source")
            time_field="observed_at"
        else:
            fields=("band","channel","bucket","bucket_kst","observed","valid","risky","utilization_avg","utilization_min","utilization_max","interference_avg","noise_avg","context_id","source")
            time_field="bucket"
        rows=[]
        # Request-local cache only: long series often have one epoch for
        # thousands of rows. Preserve the exact existing keyed projection.
        context_ids={}
        for sample in samples[:limit]:
            row={k:sample.get(k) for k in fields}
            row[time_field+"_kst"]=timestamp(sample[time_field])
            epoch=str(sample.get("epoch",""))
            if epoch not in context_ids:
                context_ids[epoch]=self.token("history-context:"+epoch)[:16]
            row["context_id"]=context_ids[epoch]
            rows.append(row)
        return {"mode":"diagnostic","field_validated":False,"radio_id":token,"start":start,"end":end,"resolution":resolution,
                "count":len(rows),"limit":limit,"truncated":len(samples)>limit,"fields":list(fields),"rows":rows,
                "coverage":{"first_at":rows[0][time_field] if rows else None,"last_at":rows[-1][time_field] if rows else None,
                            "observed_samples":len(rows) if resolution=="raw" else sum(r["observed"] for r in rows),
                            "valid_samples":None if resolution=="raw" else sum(r["valid"] for r in rows),
                            "complete_days_only":resolution!="raw"},
                "note":"Field-unvalidated observations. Aggregates cover completed, non-invalidated closed days only; missing intervals are not zero or service recovery. Risk counts are threshold-matching samples, not incident counts, durations or confirmed impact."}
    
    def current_incidents(self):
        with self.lock:
            now=int(self.clock())
            if not self.meta.get("available") or not 0<=now-self.meta.get("published_at",0)<=20:return set()
            return {r["incident_id"] for r in self.rows if r.get("incident_id") and r["freshness"]=="observed"
                    and (r.get("approval_until") or 0)>now and r.get("risk_status")!="UNKNOWN"}

    def incident_list(self,page,status,start,end,query="",size=50,*,controller="",band=""):
        validate_filters(controller,band)
        if not isinstance(query,str) or len(query)>128 or not 1<=size<=100:
            raise ValueError("invalid incident search")
        if self.incidents is None:
            return {"rows":[],"total":0,"page":page,"size":size,"scope":"no_current_attestation","service_impact":"unverified"}
        return self.incidents.list(page,status,start,end,size=size,current=self.current_incidents(),query=query,
                                   controller=controller,band=band)

    def incidents_as_of(self,at,page,status,size=50):
        now=int(self.clock())
        if (type(at) is not int or not max(0,now-365*86400)<=at<=now
                or not 1<=page<=10000 or not 1<=size<=100 or status not in ("all","open","closed")):
            raise ValueError("invalid incident cutoff or page")
        if self.incidents is None:
            return {"as_of":at,"rows":[],"total":0,"page":page,"size":size,
                    "scope":"ledger_unavailable","service_impact":"unverified"}
        return self.incidents.list_as_of(at,page=page,status=status,size=size)

    def incident_detail(self,ident):
        if self.incidents is None:raise ValueError("incident ledger unavailable")
        detail=self.incidents.detail(ident)
        detail["current_observation"]=ident in self.current_incidents() and detail["ended_at"] is None
        detail["display_state"]="UNCONFIRMED" if detail["ended_at"] is None and not detail["current_observation"] else detail["state"]
        return detail

    def incident_review(self,ident,revision,request_id,user,verdict,reason,candidate):
        if self.incidents is None:raise ValueError("incident ledger unavailable")
        return self.incidents.review(ident,revision,request_id,user,verdict,reason,candidate)

    def clients_page(self,query="",page=1,size=100,*,token=None,controller="",band=""):
        validate_filters(controller,band)
        if not isinstance(query,str) or len(query)>128 or type(page) is not int or not 1<=page<=10000 or not 1<=size<=100:
            raise ValueError("invalid client page")
        with self.lock:
            now=int(self.clock())
            fresh=bool(self.meta.get("available") and 0<=now-self.meta.get("published_at",0)<=20)
            fields=("id","ap_name","controller","band","observed_at","health","snr","last_phy_rate","quality_score","quality_status","airtime","retry","candidate","scope","station_retry","station_start","station_end","station_tx_activity","confidence","peer_comparable","peer_degraded","candidate_scope")
            needle = query.casefold()
            matched = [r for r in self.client_rows if self.client_enabled and fresh
                       and 0 <= now-r["observed_at"] <= 180 and now < r.get("valid_until", 0)
                       and (token is None or r["id"] == token)
                       and matches(r,controller,band)
                       and (not needle or any(needle in str(r[k]).casefold() for k in ("ap_name","id","controller","band")))]
            if token is not None and len(matched) != 1:
                matched = []
            # Apply the separate station attestation expiry at read time as
            # well, even between coordinator publications.
            rows = []
            expires = self.meta.get("published_at", now) + 21
            for row in matched[(page-1)*size:page*size]:
                item = {k:row.get(k) for k in fields}
                expires = min(expires, row["valid_until"], row["observed_at"] + 181)
                if now >= (row.get("candidate_until") or 0):
                    item.update(candidate=None,confidence="unavailable",peer_comparable=None,peer_degraded=None,candidate_scope=None)
                if item.get("station_end") is None or not 0<=now-item["station_end"]<=90 or now >= (row.get("station_until") or 0):
                    item.update(station_retry=None,station_start=None,station_end=None,station_tx_activity="unknown",candidate=None,confidence="unavailable",peer_comparable=None,peer_degraded=None,candidate_scope=None)
                else:
                    expires = min(expires, row["station_until"], item["station_end"] + 91)
                    if item.get("candidate"):
                        expires = min(expires, row["candidate_until"])
                rows.append(item)
            return {"rows":rows,"total":len(matched),"page":page,"size":size,
                "refresh_after":max(0,expires-now) if rows else 0,
                "enabled":self.client_enabled,"available":fresh,"scope":"local_operator_attested_ephemeral_detail",
                "persistent_storage":False,"airtime_validated":False,"cause_confirmed":False}

    def neighbors(self,token):
        if not isinstance(token,str) or len(token)!=32:raise ValueError("invalid Radio")
        with self.lock:
            rid=self.index.get(token)
            if rid is None:raise ValueError("unknown Radio")
            now=int(self.clock());n=self.neighbor_views.get(rid)
            fresh=bool(self.meta.get("available") and 0<=now-self.meta.get("published_at",0)<=20)
            if not fresh or not n or not 0<=now-n["radio_at"]<=90 or not 0<=now-n["observed_at"]<=180 or now>=n["until"]:
                return {"enabled":self.neighbor_enabled,"available":False,"rows":[],"service_impact":"unverified"}
            fields=("neighbor_id","ap_name","band","channel","width","snr","discovery","neighbor_at",
                "target_radio_at","relation","overlap_mhz","candidate","confidence","reason")
            rows=[]
            for item in n["rows"]:
                r={k:item[k] for k in fields}
                if item.get("target_until") is not None and now>=item["target_until"]:
                    r.update(candidate=None,confidence="unavailable",relation="unknown",overlap_mhz=None,reason="target_attestation_expired")
                elif r["candidate"] and (r["neighbor_at"] is None or r["target_radio_at"] is None
                    or not 0<=now-r["neighbor_at"]<=90 or not 0<=now-r["target_radio_at"]<=90):
                    r.update(candidate=None,confidence="unavailable",reason="stale_neighbor_evidence")
                rows.append(r)
            return {"enabled":self.neighbor_enabled,"available":True,"rows":rows,
                    "observed_at":n["observed_at"],"truncated":n["truncated"],"service_impact":"unverified"}
