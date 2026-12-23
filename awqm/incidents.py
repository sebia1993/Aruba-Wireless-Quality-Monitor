"""Context-matched RF observation incidents, not service-outage declarations.

The same core write transaction stores the quality transition and evidence.
No live client cause is inferred. Reviews are append-only, bounded, idempotent
and tied to the exact evidence revision reviewed.
"""
import json,re,sqlite3,uuid,time
from dataclasses import asdict
from itertools import chain
from types import SimpleNamespace
from contextlib import closing, contextmanager
from .search_filters import validate_filters

POLICY="balanced-radio-v1"
PRIOR_OBSERVATION_DAYS=30
REPEAT_OBSERVATION_SECONDS=1800
REVIEW_VERDICTS=frozenset(("supported","not_supported","inconclusive"))
REASONS=frozenset(("radio_evidence","other_evidence","insufficient_evidence","conflicting_evidence"))
IDENT=re.compile(r"^[0-9a-f]{32}$")
REQUEST=re.compile(r"^[A-Za-z0-9_.:-]{1,96}$")
USER=re.compile(r"^[A-Za-z0-9_.@\\-]{1,128}$")
NORMALIZED_CANDIDATE_CODES=frozenset(("RF01","RF02","RF07","RF08","AP01","AP02"))
SNAPSHOT_QUERY_SECONDS = 2.0

# Context loss closes an incident without advancing its last Radio sample.
_OVERLAP = "COALESCE(ended_at,last_at)>=? AND first_at<?"

# Both interval and point-in-time reads use the same revision chain. Later
# revisions may carry earlier evidence, including a future-dated predecessor.
_HISTORY = """
    history AS (
        SELECT e.incident_id, e.revision, e.at, e.state,
               MAX(e.at) OVER timeline AS available_at,
               COUNT(*) OVER timeline AS recorded_count,
               MIN(CASE WHEN e.state='PERSISTENT' THEN e.at END)
                   OVER timeline AS persistent_at
        FROM rf_incident_events e JOIN selected i ON i.incident_id=e.incident_id
        WINDOW timeline AS (
            PARTITION BY e.incident_id ORDER BY e.revision
            ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
        )
    ), latest AS (
        SELECT incident_id, MAX(revision) AS revision FROM history
        WHERE available_at<=(SELECT cutoff FROM bounds) AND recorded_count=revision GROUP BY incident_id
    )
"""

_REVIEW = """
    LEFT JOIN rf_incident_reviews r ON r.rowid=(
        SELECT rv.rowid FROM rf_incident_reviews rv
        JOIN history h ON h.incident_id=rv.incident_id AND h.revision=rv.evidence_rev
        WHERE rv.incident_id=p.incident_id AND rv.evidence_rev<=p.revision
              AND h.available_at<=rv.at AND rv.at<=(SELECT cutoff FROM bounds)
        ORDER BY rv.at DESC, rv.rowid DESC LIMIT 1
    )
"""


def _window_rows(db, clause, params, *, end, limit, offset=0, status="all", index=False):
    """Project both RF tables at end-1, before ordering and pagination.

    Keep the last actual sample when known. If it is newer than the window,
    only a retained event can attest an earlier time. Missing revisions must
    not cause a fallback to a newer state, verdict or evidence payload.
    """
    # The cross-source index needs private identity but no evidence payload.
    # Only an unchanged, initial open header entirely within the cutoff may
    # stand alone when the event log is absent.
    projection = "i.radio_id" if index else """
        CASE WHEN p.revision IS NOT NULL THEN COALESCE(e.evidence, i.evidence) END,
        substr(i.context,1,5)='auto:',
        i.last_at<=(SELECT cutoff FROM bounds) AND i.ended_at IS NULL AND i.evidence_rev=p.revision"""
    sql = f"""
        WITH bounds AS (SELECT ? AS cutoff, ? AS status), selected AS (
            SELECT incident_id, first_at, last_at, ended_at, persistent_at, evidence_rev
            FROM rf_incidents WHERE {clause}
        ), {_HISTORY}, period AS (
            SELECT s.incident_id,
                   CASE WHEN s.last_at<=cutoff AND (h.revision=s.evidence_rev OR s.evidence_rev=1)
                        THEN s.last_at ELSE COALESCE(h.at,s.first_at) END AS last_at,
                   CASE WHEN h.state IN ('RESOLVED','TRANSIENT','CONTEXT_LOST') THEN h.at END AS ended_at,
                   CASE WHEN h.revision IS NOT NULL THEN h.persistent_at
                        WHEN s.persistent_at<=cutoff THEN s.persistent_at END AS persistent_at,
                   CASE WHEN h.revision=s.evidence_rev OR EXISTS (
                       SELECT 1 FROM rf_incident_events n WHERE n.incident_id=s.incident_id
                          AND n.revision=h.revision+1 AND n.at>cutoff
                   ) THEN h.revision
                   WHEN s.evidence_rev=1 AND s.last_at<=cutoff AND s.ended_at IS NULL
                        AND NOT EXISTS (SELECT 1 FROM rf_incident_events e WHERE e.incident_id=s.incident_id)
                   THEN 1 END AS revision
            FROM selected s CROSS JOIN bounds LEFT JOIN latest l USING(incident_id)
            LEFT JOIN history h ON h.incident_id=s.incident_id AND h.revision=l.revision
        ), filtered AS (
            SELECT period.* FROM period CROSS JOIN bounds
            WHERE status='all' OR (ended_at IS NOT NULL)=(status='closed')
        ), paged AS (
            SELECT * FROM filtered ORDER BY COALESCE(ended_at,last_at) DESC,incident_id LIMIT ? OFFSET ?
        )
        SELECT total.n, i.incident_id, i.ap_name, i.controller, i.band, i.first_at, p.last_at,
               CASE WHEN p.revision IS NOT NULL THEN p.persistent_at END,
               p.ended_at, CASE WHEN p.revision IS NULL THEN 'UNCONFIRMED' ELSE COALESCE(e.state,i.state) END,
               p.revision, {projection}, r.verdict, r.reason, r.candidate, r.at, r.evidence_rev
        FROM (SELECT COUNT(*) AS n FROM filtered) total
        LEFT JOIN paged p ON 1=1
        LEFT JOIN rf_incidents i ON i.incident_id=p.incident_id
        LEFT JOIN rf_incident_events e ON e.incident_id=p.incident_id AND e.revision=p.revision
        {_REVIEW}
        ORDER BY COALESCE(p.ended_at,p.last_at) DESC,p.incident_id
    """
    fields = ("incident_id", "ap_name", "controller", "band", "first_at", "last_at",
              "persistent_at", "ended_at", "state", "revision")
    fields += ("radio_id",) if index else ("evidence", "automatic", "live")
    cursor = db.execute(sql, (end-1, status, *params, limit, offset))
    first = cursor.fetchone()
    if first[1] is None:  # Preserve totals for an empty or out-of-range page.
        return first[0], ()
    return first[0], (_window_item(fields, row) for row in chain((first,), cursor))


def _window_item(fields, row):
    item = dict(zip(fields, row[1:]))
    if item["revision"] is None:
        item["history_unavailable"] = True
    review = row[-5:]
    item["review"] = (dict(zip(("verdict", "reason", "candidate", "at", "revision"), review))
                      if review[0] is not None else None)
    item["review_current"] = bool(item["review"] and review[-1] == item["revision"])
    return item

def evidence_for(r,state,score):
    candidates=[]
    if r.valid and r.utilization>=75:
        candidates.append({"code":"RF04","label":"Radio congestion observed",
            "confidence":"medium" if state.status=="PERSISTENT" else "low",
            "basis":["utilization_at_or_above_75"],"limit":"Specific contributing client and service impact unknown"})
    if r.valid and (r.interference>=30 or r.noise>-80):
        candidates.append({"code":"UNKNOWN","label":"RF interference/noise source unconfirmed",
            "confidence":"low","basis":[k for k,b in (("interference_at_or_above_30",r.interference>=30),
                         ("noise_above_minus_80",r.noise>-80)) if b],
            "limit":"External, co-channel, overlapping-channel and other sources not distinguished"})
    if not candidates:
        candidates.append({"code":"UNKNOWN","label":"Insufficient cause evidence",
            "confidence":"unavailable","basis":[],"limit":"No client/neighbor cause established"})
    return {"observed_at":r.observed_at,"utilization":r.utilization,"interference":r.interference,
            "noise":r.noise,"channel":r.channel,"band":r.band,"complete":r.complete,
            "quality_score":score,"policy":POLICY,"risk_status":state.status,
            "candidates":candidates,"service_impact":"unverified"}

class Incidents:
    def __init__(self,store,clock=time.time,*,initialize=True):
        if store.mode!="diagnostic":raise ValueError("diagnostic store required")
        self.store=store;self.clock=clock
        if not initialize:
            return
        with store.lock,store._db(store.root/"core.db") as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS rf_incidents(
              incident_id TEXT PRIMARY KEY, radio_id TEXT NOT NULL, context TEXT NOT NULL,
              ap_name TEXT NOT NULL, controller TEXT NOT NULL, band TEXT NOT NULL,
              first_at INTEGER NOT NULL, last_at INTEGER NOT NULL,
              persistent_at INTEGER, ended_at INTEGER, state TEXT NOT NULL,
              evidence_rev INTEGER NOT NULL, evidence TEXT NOT NULL);
            CREATE UNIQUE INDEX IF NOT EXISTS rf_incident_open_context
              ON rf_incidents(radio_id,context) WHERE ended_at IS NULL;
            CREATE INDEX IF NOT EXISTS rf_incident_recent ON rf_incidents(last_at DESC,incident_id);
            CREATE INDEX IF NOT EXISTS rf_incident_first ON rf_incidents(first_at);
            CREATE INDEX IF NOT EXISTS rf_incident_prior_resolved
              ON rf_incidents(radio_id,context,controller,band,ended_at DESC,incident_id)
              WHERE state='RESOLVED' AND persistent_at IS NOT NULL;
            CREATE TABLE IF NOT EXISTS rf_incident_events(
              incident_id TEXT NOT NULL, revision INTEGER NOT NULL, at INTEGER NOT NULL,
              state TEXT NOT NULL, evidence TEXT NOT NULL,
              PRIMARY KEY(incident_id,revision));
            CREATE TABLE IF NOT EXISTS rf_incident_reviews(
              request_id TEXT PRIMARY KEY, incident_id TEXT NOT NULL, evidence_rev INTEGER NOT NULL,
              username TEXT NOT NULL, at INTEGER NOT NULL, verdict TEXT NOT NULL,
              reason TEXT NOT NULL, candidate TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS rf_review_incident ON rf_incident_reviews(incident_id,at DESC);
            """)
    @contextmanager
    def transaction(self, *, wait=0):
        # Same serialized writer lock as telemetry. A list read can tolerate
        # brief overlap with another read; a lengthy writer still returns 503.
        # Review and detail retain their existing immediate-failure policy.
        if not self.store.lock.acquire(timeout=wait):raise RuntimeError("storage busy")
        try:
            with self.store._db(self.store.root/"core.db") as c:yield c
        finally:self.store.lock.release()
    def observe(self,c,r,context,state,score):
        """Called inside the quality-ledger transaction, only for new observations."""
        t=r.observed_at
        evidence=evidence_for(r,state,score)
        payload=json.dumps(evidence,sort_keys=True,allow_nan=False)
        # An old open context must not be called recovered after a failover,
        # channel change, service restart or new attestation.
        previous=c.execute("""SELECT incident_id,evidence_rev,evidence FROM rf_incidents
            WHERE radio_id=? AND context<>? AND ended_at IS NULL""",(r.radio_id,context)).fetchall()
        for ident,rev,old in previous:
            ev=json.loads(old);ev["reason"]="observation_context_changed"
            data=json.dumps(ev,sort_keys=True,allow_nan=False)
            c.execute("""UPDATE rf_incidents SET state='CONTEXT_LOST',ended_at=?,evidence_rev=?,evidence=?
                WHERE incident_id=?""",(t,rev+1,data,ident))
            c.execute("INSERT INTO rf_incident_events VALUES(?,?,?,?,?)",(ident,rev+1,t,"CONTEXT_LOST",data))
        old=c.execute("""SELECT incident_id,last_at,persistent_at,state,evidence_rev,evidence
            FROM rf_incidents WHERE radio_id=? AND context=? AND ended_at IS NULL""",
            (r.radio_id,context)).fetchone()
        if old is None:
            if state.status not in ("DETECTED","PERSISTENT"):return None
            ident=uuid.uuid4().hex
            persistent=t if state.status=="PERSISTENT" else None
            c.execute("INSERT INTO rf_incidents VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (ident,r.radio_id,context,r.ap_name,r.controller,r.band,t,t,persistent,None,state.status,1,payload))
            # Mark an independently observed new risk, not a second service
            # outage. Freeze the relationship at creation, never backfill it
            # from later history or replace the original incident.
            prior=self._prior_resolved_observation(c,ident,t)
            repeat=None
            if prior and prior["gap_seconds"]<=REPEAT_OBSERVATION_SECONDS:
                changed=c.execute("""SELECT 1 FROM radio_quality_events
                    WHERE radio_id=? AND observed_at>? AND observed_at<=?
                    AND context<>? LIMIT 1""",(r.radio_id,prior["ended_at"],t,context)).fetchone()
                if not changed:
                    repeat={"prior_incident_id":prior["incident_id"],
                            "prior_ended_at":prior["ended_at"],
                            "gap_seconds":prior["gap_seconds"],
                            "relation":"repeat_rf_observation",
                            "service_impact":"unverified"}
            evidence["repeat_observation"]=repeat
            payload=json.dumps(evidence,sort_keys=True,allow_nan=False)
            c.execute("UPDATE rf_incidents SET evidence=? WHERE incident_id=?",(payload,ident))
            c.execute("INSERT INTO rf_incident_events VALUES(?,?,?,?,?)",(ident,1,t,state.status,payload))
            return ident
        ident,last,persistent,old_state,rev,old_evidence=old
        if t<=last:return ident
        status=state.status
        if status=="UNKNOWN":
            status="UNCONFIRMED"
        elif status in ("WATCH","NORMAL"):
            if persistent is not None:
                status="UNCONFIRMED" # defensive; never close a persistent event on one sample
            else:status="TRANSIENT"
        if status=="PERSISTENT" and persistent is None:persistent=t
        ended=t if status in ("RESOLVED","TRANSIENT") else None
        # Preserve evidence at every changed state/candidate or new observed
        # worst metric; otherwise keep the prior reviewable evidence revision.
        old_ev=json.loads(old_evidence)
        codes=lambda v:tuple((x["code"],x["confidence"],tuple(x["basis"])) for x in v["candidates"])
        changed=(status!=old_state or codes(evidence)!=codes(old_ev)
            or (score is not None and (old_ev.get("quality_score") is None or score<old_ev["quality_score"])))
        if changed:
            rev+=1
            c.execute("INSERT INTO rf_incident_events VALUES(?,?,?,?,?)",(ident,rev,t,status,payload))
        else:payload=old_evidence
        c.execute("""UPDATE rf_incidents SET last_at=?,persistent_at=?,ended_at=?,state=?,evidence_rev=?,evidence=?
            WHERE incident_id=?""",(t,persistent,ended,status,rev,payload,ident))
        return ident
    @staticmethod
    def _linked_neighbor_incident(c,source_ident,source_radio,at,match,claim):
        """Resolve the exact attested peer at the serialized writer boundary."""
        if claim is None:return None
        target,context,ident,until=claim
        if (not isinstance(ident,str) or not IDENT.fullmatch(ident)
            or ident==source_ident or target.radio_id==source_radio.radio_id
            or target.ap_id==source_radio.ap_id or not target.valid or target.utilization<75
            or target.band!=source_radio.band or target.band!=match["band"]
            or target.ap_name!=match["ap_name"] or target.channel!=match["channel"]
            or target.observed_at!=match["target_radio_at"]
            or match["discovery"]!="active"
            or match["candidate"] not in ("RF05","RF06")
            or match["relation"]!=("same_block" if match["candidate"]=="RF05" else "overlapping_block")
            or type(match["overlap_mhz"]) is not int or match["overlap_mhz"]<=0
            or type(match["neighbor_at"]) is not int
            or not 0<=at-match["neighbor_at"]<=90
            or abs(match["neighbor_at"]-source_radio.observed_at)>30
            or not 0<=at-target.observed_at<=90 or abs(target.observed_at-source_radio.observed_at)>30
            or type(until) is not int or at>=until):
            return None
        row=c.execute("""SELECT i.evidence_rev,i.evidence,e.at,e.state,e.evidence,q.state,q.score
            FROM rf_incidents AS i
            JOIN radio_quality_latest AS q ON q.radio_id=i.radio_id AND q.context=i.context
            JOIN rf_incident_events AS e ON e.incident_id=i.incident_id AND e.revision=i.evidence_rev
            WHERE i.incident_id=? AND i.radio_id=? AND i.context=?
            AND i.controller=? AND i.band=? AND i.state='PERSISTENT'
            AND i.ended_at IS NULL AND i.persistent_at<=i.last_at
            AND i.last_at=? AND q.observed_at=i.last_at""",
            (ident,target.radio_id,context,target.controller,target.band,target.observed_at)).fetchone()
        if not row or type(row[0]) is not int or row[0]<1:return None
        # last_at advances on every observation, while a reviewable evidence
        # revision advances only on material changes. Never present an older
        # revision as the evidence for the current simultaneous RF sample.
        # The immutable event must also agree with the current snapshot and
        # must already have existed at the source observation time.
        if (type(row[2]) is not int or not target.observed_at<=row[2]<=at
            or row[3]!="PERSISTENT" or row[1]!=row[4]):
            return None
        try:
            evidence=json.loads(row[1]);state=json.loads(row[5])
        except (TypeError,ValueError):
            return None
        if (not isinstance(evidence,dict) or not isinstance(state,dict)
            or state.get("status")!="PERSISTENT" or state.get("last_at")!=target.observed_at
            or state.get("epoch")!=context or state.get("open_incident") is not True
            or evidence.get("observed_at")!=target.observed_at
            or evidence.get("risk_status")!="PERSISTENT" or evidence.get("policy")!=POLICY
            or evidence.get("complete") is not True or evidence.get("quality_score")!=row[6]
            or any(evidence.get(k)!=getattr(target,k) for k in
                   ("band","channel","utilization","interference","noise"))):
            return None
        return {"peer_incident_id":ident,"peer_incident_revision":row[0]}

    @staticmethod
    def _preserve_normalized_evidence(old,evidence,*,wifi_neighbor_explained=False,at=None):
        if "cause_evaluation" not in old:
            return
        ce=dict(old["cause_evaluation"])
        withheld=[dict(w) for w in ce.get("withheld",[]) if isinstance(w,dict)]
        kept=[c for c in old.get("candidates",[]) if c.get("code") in NORMALIZED_CANDIDATE_CODES]
        # None means a possible overlap from uncalibrated observations. It
        # blocks RF07 without claiming a confirmed Wi-Fi explanation.
        if wifi_neighbor_explained is not False:
            had_rf07_cand=any(c.get("code")=="RF07" for c in kept)
            old_rf07_wh=[w for w in withheld if w.get("evaluated_for")=="RF07"]
            kept=[c for c in kept if c.get("code")!="RF07"]
            if had_rf07_cand or old_rf07_wh:
                new_rf07_wh={"evaluated_for":"RF07",
                             "withhold_reason":"explained_by_wifi_neighbors" if wifi_neighbor_explained else "neighbor_explanation_unclear",
                             "contrary_evidence":["wifi_neighbor_contention_present"] if wifi_neighbor_explained else []}
                withheld=[w for w in withheld if w.get("evaluated_for")!="RF07"]
                withheld.append(new_rf07_wh)
                withheld.sort(key=lambda w:(w.get("evaluated_for") or "",w.get("withhold_reason") or ""))
                if at is not None and (had_rf07_cand or old_rf07_wh!=[new_rf07_wh]):
                    ce["evaluated_at"]=int(at)
        ce["withheld"]=withheld
        evidence["cause_evaluation"]=ce
        evidence["candidates"].extend(kept)

    @staticmethod
    def _neighbor_candidates(matches):
        """Rebuild each code from its current evidence, including after a downgrade."""
        candidates=[]
        for code in sorted({m["candidate"] for m in matches}):
            calibrated=all(m["confidence"]=="medium" for m in matches if m["candidate"]==code)
            basis=(["verified_receiving_radio_scope","direct_ota_observation",
                    "explicit_channel_block_overlap","aligned_persistent_congestion"] if calibrated else
                   ["observed_receiving_radio","direct_ota_observation",
                    "observed_channel_overlap","channel_or_clock_uncalibrated","concurrent_congestion_observed"])
            candidates.append({"code":code,"label":"Aligned neighbor contention candidate" if calibrated else
                               "Possible neighbor contention from observed channels",
                               "confidence":"medium" if calibrated else "low","basis":basis,
                               "limit":"Correlation only. Actual cause, client impact and service outage unverified"})
        return candidates

    def record_neighbors(self,r,quality,at,matches,*,source_context=None,peer_claims=None):
        """Append bounded evidence; private attested peer claims are never copied."""
        ident=quality.get("incident_id")
        if not ident or not IDENT.fullmatch(ident) or quality.get("status")!="PERSISTENT" or quality.get("observed_at")!=r.observed_at:
            return False
        if not r.valid or not 0<=at-r.observed_at<=90 or not 1<=len(matches)<=20:
            return False
        if any(x.get("candidate") not in ("RF05","RF06") or x.get("confidence") not in ("low","medium") for x in matches):
            return False
        if peer_claims is not None and (not isinstance(peer_claims,(list,tuple)) or len(peer_claims)!=len(matches)):
            raise ValueError("invalid neighbor incident claims")
        with self.store.lock,self.store._db(self.store.root/"core.db") as c:
            row=c.execute("SELECT state,last_at,evidence_rev,evidence,ended_at,context FROM rf_incidents WHERE incident_id=? AND radio_id=?",(ident,r.radio_id)).fetchone()
            if not row or row[0]!="PERSISTENT" or row[1]!=r.observed_at or row[4] is not None:return False
            old=json.loads(row[3])
            evidence=evidence_for(r,SimpleNamespace(status="PERSISTENT"),quality.get("score"))
            # A second evidence source for the same Radio sample must not
            # erase independent causes, but RF05/RF06 neighbor explanation
            # supplies explicit contrary evidence for RF07 on the same sample.
            if old.get("observed_at")==r.observed_at:
                if "client_correlation" in old:
                    evidence["client_correlation"]=old["client_correlation"]
                    evidence["candidates"].extend(x for x in old["candidates"] if x["code"]=="RF03")
                self._preserve_normalized_evidence(old,evidence,
                    wifi_neighbor_explained=True if any(x["confidence"]=="medium" for x in matches) else None,at=at)
            evidence["neighbor_observed_at"]=at
            evidence["neighbor_evidence"]=[{k:x[k] for k in ("ap_name","band","channel","width","snr","discovery","neighbor_at","target_radio_at","relation","overlap_mhz","candidate","confidence")} for x in matches]
            if (peer_claims is not None and source_context==row[5] and r.utilization>=75
                and type(quality.get("valid_until")) is int and at<quality["valid_until"]):
                for match,claim in zip(evidence["neighbor_evidence"],peer_claims):
                    link=self._linked_neighbor_incident(c,ident,r,at,match,claim)
                    if link:match.update(link)
            evidence["candidates"].extend(self._neighbor_candidates(matches))
            if old.get("observed_at")==r.observed_at and old.get("neighbor_observed_at",-1)>at:return False
            evidence["candidates"].sort(key=lambda c:(c["code"],c.get("confidence",""),c.get("label","")))
            if old==evidence:return False
            rev=row[2]+1;payload=json.dumps(evidence,sort_keys=True,allow_nan=False)
            c.execute("UPDATE rf_incidents SET evidence_rev=?,evidence=? WHERE incident_id=?",(rev,payload,ident))
            c.execute("INSERT INTO rf_incident_events VALUES(?,?,?,?,?)",(ident,rev,at,"PERSISTENT",payload))
            return True
    def record_client_summary(self,r,quality,context,now,summary):
        """Append a privacy-minimized, separately approved RF03 observation.
        The first qualifying aggregate per Radio sample wins. A new Radio
        sample resets its latest candidate set; past revisions remain intact.
        """
        ident=quality.get("incident_id")
        if not ident or not IDENT.fullmatch(ident) or quality.get("status")!="PERSISTENT" or quality.get("observed_at")!=r.observed_at:
            return False
        if not isinstance(summary,dict) or set(summary)!={"candidate_count","min_comparable","min_degraded","interval_end"}:
            raise ValueError("invalid aggregate evidence fields")
        if any(type(v) is not int for v in summary.values()):
            raise ValueError("invalid aggregate evidence values")
        n,p,d,t=(summary[k] for k in ("candidate_count","min_comparable","min_degraded","interval_end"))
        if not 1<=n<=5000 or not 2<=d<=p<=31:
            raise ValueError("insufficient or invalid aggregate evidence")
        if (not r.valid or r.utilization<75 or not 0<=now-r.observed_at<=90
            or not 0<=now-t<=90 or abs(t-r.observed_at)>30
            or now>=quality.get("valid_until",0)):
            return False
        with self.store.lock,self.store._db(self.store.root/"core.db") as c:
            row=c.execute("SELECT state,last_at,evidence_rev,evidence,ended_at,context FROM rf_incidents WHERE incident_id=? AND radio_id=?",(ident,r.radio_id)).fetchone()
            if not row or row[0]!="PERSISTENT" or row[1]!=r.observed_at or row[4] is not None or row[5]!=context:return False
            old=json.loads(row[3])
            if old.get("observed_at")==r.observed_at and "client_correlation" in old:return False
            evidence=evidence_for(r,SimpleNamespace(status="PERSISTENT"),quality.get("score"))
            if old.get("observed_at")==r.observed_at:
                if "neighbor_evidence" in old:
                    evidence["neighbor_observed_at"]=old["neighbor_observed_at"]
                    evidence["neighbor_evidence"]=old["neighbor_evidence"]
                    evidence["candidates"].extend(x for x in old["candidates"] if x["code"] in ("RF05","RF06"))
                self._preserve_normalized_evidence(old,evidence)
            evidence["client_correlation"]={**summary,"scope":"aggregate_historical_observation",
                "confidence":"low","baseline_minutes":[5,15],"minimum_interval_overlap_percent":80,
                "minimum_retry_percent":25,"minimum_health_decline_points":20,"minimum_retry_increase_points":15}
            evidence["candidates"].append({"code":"RF03","label":"Concurrent successful-retry and peer degradation candidate",
                "confidence":"low","basis":["aligned_successful_retry","two_or_more_degraded_comparison_clients",
                    "same_radio_network_and_observed_sequence","comparison_baseline_5_to_15_minutes"],
                "limit":"Historical aggregate correlation only; no client attribution, Airtime or service impact"})
            evidence["candidates"].sort(key=lambda c:(c["code"],c.get("confidence",""),c.get("label","")))
            rev=row[2]+1;payload=json.dumps(evidence,sort_keys=True,allow_nan=False)
            c.execute("UPDATE rf_incidents SET evidence_rev=?,evidence=? WHERE incident_id=?",(rev,payload,ident))
            c.execute("INSERT INTO rf_incident_events VALUES(?,?,?,?,?)",(ident,rev,now,"PERSISTENT",payload))
            return True
    _NEIGHBOR_MATCH_FIELDS=("ap_name","band","channel","width","snr","discovery",
        "neighbor_at","target_radio_at","relation","overlap_mhz","candidate","confidence")

    @classmethod
    def _sync_neighbor_evidence(cls,old,active_matches,now_at):
        """Intersect current validated neighbor matches with old evidence, preserving peer links."""
        if not active_matches:
            return None,(),()
        buckets={}
        for item in old.get("neighbor_evidence",[]):
            if isinstance(item,dict):
                key=tuple(item.get(k) for k in cls._NEIGHBOR_MATCH_FIELDS)
                buckets.setdefault(key,[]).append(item)
        surviving=[]
        for m in active_matches:
            if m.get("candidate") not in ("RF05","RF06") or m.get("confidence") not in ("low","medium"):
                continue
            key=tuple(m.get(k) for k in cls._NEIGHBOR_MATCH_FIELDS)
            existing=buckets.get(key)
            if existing:
                surviving.append(dict(existing.pop(0)))
            else:
                surviving.append({k:m[k] for k in cls._NEIGHBOR_MATCH_FIELDS})
        cands=cls._neighbor_candidates(surviving)
        obs_at=old.get("neighbor_observed_at",int(now_at))
        return obs_at,surviving,cands

    def reconcile_neighbors(self,r,quality,context,at,*,active_matches=(),rf07_retracted_reason="neighbor_evidence_unverified"):
        """Reconcile current published LiveNeighbors matches against persisted same-sample evidence."""
        ident=quality.get("incident_id")
        if (not ident or not IDENT.fullmatch(ident) or quality.get("status")!="PERSISTENT"
                or quality.get("observed_at")!=r.observed_at):
            return False
        active_nb=[m for m in (active_matches or ()) if isinstance(m,dict) and m.get("candidate") in ("RF05","RF06")]
        with self.store.lock,self.store._db(self.store.root/"core.db") as c:
            row=c.execute("SELECT state,last_at,evidence_rev,evidence,ended_at,context FROM rf_incidents WHERE incident_id=? AND radio_id=?",(ident,r.radio_id)).fetchone()
            if not row or row[0]!="PERSISTENT" or row[1]!=r.observed_at or row[4] is not None or row[5]!=context:
                return False
            old=json.loads(row[3])
            if old.get("observed_at")!=r.observed_at:
                return False
            had_nb=("neighbor_evidence" in old or any(x.get("code") in ("RF05","RF06") for x in old.get("candidates",[])))
            if not had_nb:
                return False
            evidence=evidence_for(r,SimpleNamespace(status="PERSISTENT"),quality.get("score"))
            if "client_correlation" in old:
                evidence["client_correlation"]=old["client_correlation"]
                evidence["candidates"].extend(x for x in old["candidates"] if x["code"]=="RF03")
            obs_at,surviving,nb_cands=self._sync_neighbor_evidence(old,active_nb,at)
            if surviving:
                evidence["neighbor_observed_at"]=obs_at
                evidence["neighbor_evidence"]=surviving
                evidence["candidates"].extend(nb_cands)
                self._preserve_normalized_evidence(old,evidence,
                    wifi_neighbor_explained=True if any(x["confidence"]=="medium" for x in surviving) else None,at=at)
            else:
                self._preserve_normalized_evidence(old,evidence,wifi_neighbor_explained=False,at=at)
                if "cause_evaluation" in evidence:
                    wh=[]
                    changed_rf07=False
                    for w in evidence["cause_evaluation"].get("withheld",[]):
                        if w.get("evaluated_for")=="RF07" and w.get("withhold_reason")=="explained_by_wifi_neighbors":
                            wh.append({"evaluated_for":"RF07",
                                       "withhold_reason":rf07_retracted_reason or "neighbor_evidence_unverified",
                                       "contrary_evidence":[]})
                            changed_rf07=True
                        else:
                            wh.append(w)
                    wh.sort(key=lambda x:(x.get("evaluated_for") or "",x.get("withhold_reason") or ""))
                    evidence["cause_evaluation"]["withheld"]=wh
                    if changed_rf07:
                        evidence["cause_evaluation"]["evaluated_at"]=int(at)
            evidence["candidates"].sort(key=lambda x:(x["code"],x.get("confidence",""),x.get("label","")))
            if (old.get("candidates")==evidence["candidates"]
                    and old.get("neighbor_evidence")==evidence.get("neighbor_evidence")
                    and old.get("neighbor_observed_at")==evidence.get("neighbor_observed_at")
                    and old.get("cause_evaluation",{}).get("withheld")==evidence.get("cause_evaluation",{}).get("withheld")):
                return False
            rev=row[2]+1;payload=json.dumps(evidence,sort_keys=True,allow_nan=False)
            c.execute("UPDATE rf_incidents SET evidence_rev=?,evidence=? WHERE incident_id=?",(rev,payload,ident))
            c.execute("INSERT INTO rf_incident_events VALUES(?,?,?,?,?)",(ident,rev,int(at),"PERSISTENT",payload))
            return True

    def record_normalized_candidates(self,r,quality,context,now,normalized_inputs,*,
                                     neighbor_authoritative=False,current_neighbor_matches=None,
                                     complete_snapshot=False,missing_reason="missing_input",
                                     domain_missing_reasons=None):
        """Evaluate approved normalized RF01/RF02/RF07/RF08/AP01/AP02 inputs and merge into an open incident revision."""
        from .cause_candidates import (evaluate_ap01,evaluate_ap02,evaluate_rf01,
                                       evaluate_rf02,evaluate_rf07,evaluate_rf08)
        ident=quality.get("incident_id")
        status=quality.get("status")
        if (not ident or not IDENT.fullmatch(ident) or status not in ("DETECTED","PERSISTENT")
                or quality.get("observed_at")!=r.observed_at or not isinstance(normalized_inputs,dict)):
            return False
        has_domain_input=any(k in normalized_inputs for k in ("rf01","rf02","rf07","rf08","ap01","ap02"))
        if not has_domain_input and not neighbor_authoritative and not complete_snapshot:
            return False
        risk={"status":status,"observed_at":r.observed_at,"radio_id":r.radio_id}
        active_nb=[m for m in (current_neighbor_matches or ())
                   if isinstance(m,dict) and m.get("candidate") in ("RF05","RF06")] if neighbor_authoritative else None
        with self.store.lock,self.store._db(self.store.root/"core.db") as c:
            row=c.execute("SELECT state,last_at,evidence_rev,evidence,ended_at,context FROM rf_incidents WHERE incident_id=? AND radio_id=?",(ident,r.radio_id)).fetchone()
            if not row or row[0] not in ("DETECTED","PERSISTENT") or row[1]!=r.observed_at or row[4] is not None or row[5]!=context:
                return False
            old=json.loads(row[3])
            same_sample=old.get("observed_at")==r.observed_at
            neighbor_matches=active_nb if neighbor_authoritative else (
                old.get("neighbor_evidence",[]) if same_sample else ())
            same_sample_matches=[m for m in neighbor_matches
                                 if isinstance(m,dict) and m.get("candidate") in ("RF05","RF06")]
            has_same_sample_wifi_neighbor=bool(same_sample_matches)
            calibrated_neighbor=any(m.get("confidence")=="medium" for m in same_sample_matches)
            evaluated=[]
            evaluated_targets=set()
            if "rf01" in normalized_inputs:
                inp=normalized_inputs["rf01"] or {}
                evaluated.append(evaluate_rf01(inp.get("target"),inp.get("peers"),risk))
                evaluated_targets.add("RF01")
            if "rf02" in normalized_inputs:
                inp=normalized_inputs["rf02"] or {}
                evaluated.append(evaluate_rf02(inp.get("target"),inp.get("peers"),risk))
                evaluated_targets.add("RF02")
            if "rf07" in normalized_inputs:
                rf07_inp=normalized_inputs["rf07"]
                if has_same_sample_wifi_neighbor and isinstance(rf07_inp,dict):
                    rf07_inp=dict(rf07_inp,neighbor_checked=True,wifi_neighbor_explained=True if calibrated_neighbor else None)
                evaluated.append(evaluate_rf07(rf07_inp,risk))
                evaluated_targets.add("RF07")
            if "rf08" in normalized_inputs:
                inp=normalized_inputs["rf08"] or {}
                evaluated.append(evaluate_rf08(inp.get("prev"),inp.get("curr"),risk))
                evaluated_targets.add("RF08")
            if "ap01" in normalized_inputs:
                evaluated.append(evaluate_ap01(normalized_inputs["ap01"],risk))
                evaluated_targets.add("AP01")
            if "ap02" in normalized_inputs:
                evaluated.append(evaluate_ap02(normalized_inputs["ap02"],risk))
                evaluated_targets.add("AP02")
            had_nb=bool(same_sample and ("neighbor_evidence" in old or any(x.get("code") in ("RF05","RF06") for x in old.get("candidates",[]))))
            had_norm_active=bool(same_sample and any(x.get("code") in NORMALIZED_CANDIDATE_CODES for x in old.get("candidates",[])))
            had_rf07_explained=bool(same_sample and any(
                w.get("evaluated_for")=="RF07" and w.get("withhold_reason")=="explained_by_wifi_neighbors"
                for w in old.get("cause_evaluation",{}).get("withheld",[])))
            if not evaluated:
                if not (neighbor_authoritative and (had_nb or had_rf07_explained)) and not (complete_snapshot and had_norm_active):
                    return False
            evidence=evidence_for(r,SimpleNamespace(status=row[0]),quality.get("score"))
            retracted_codes=set()
            retracted_withheld=[]
            if same_sample:
                if "client_correlation" in old:
                    evidence["client_correlation"]=old["client_correlation"]
                    evidence["candidates"].extend(x for x in old["candidates"] if x["code"]=="RF03")
                if neighbor_authoritative:
                    obs_at,surviving,nb_cands=self._sync_neighbor_evidence(old,active_nb,now)
                    if surviving:
                        evidence["neighbor_observed_at"]=obs_at
                        evidence["neighbor_evidence"]=surviving
                        evidence["candidates"].extend(nb_cands)
                elif "neighbor_evidence" in old:
                    evidence["neighbor_observed_at"]=old["neighbor_observed_at"]
                    evidence["neighbor_evidence"]=old["neighbor_evidence"]
                    evidence["candidates"].extend(x for x in old["candidates"] if x["code"] in ("RF05","RF06"))
                # Preserve previously evaluated normalized candidates/withheld for codes not re-evaluated in this call,
                # unless complete_snapshot=True retracts missing active candidates deterministically from SQLite state.
                for x in old.get("candidates",[]):
                    code=x.get("code")
                    if code in NORMALIZED_CANDIDATE_CODES and code not in evaluated_targets:
                        if complete_snapshot:
                            if code not in retracted_codes:
                                retracted_codes.add(code)
                                rsn=(domain_missing_reasons or {}).get(code,missing_reason)
                                retracted_withheld.append({"evaluated_for":code,"withhold_reason":rsn,"contrary_evidence":[]})
                            continue
                        if code=="RF07" and has_same_sample_wifi_neighbor:
                            continue
                        evidence["candidates"].append(x)
                prior_withheld=[]
                for w in old.get("cause_evaluation",{}).get("withheld",[]):
                    if not isinstance(w,dict):
                        continue
                    target_code=w.get("evaluated_for")
                    if target_code in evaluated_targets or target_code in retracted_codes:
                        continue
                    if (neighbor_authoritative and not calibrated_neighbor
                            and target_code=="RF07" and w.get("withhold_reason")=="explained_by_wifi_neighbors"):
                        reason="neighbor_explanation_unclear" if has_same_sample_wifi_neighbor else "neighbor_evidence_unverified"
                        prior_withheld.append({"evaluated_for":"RF07","withhold_reason":reason,"contrary_evidence":[]})
                        continue
                    prior_withheld.append(w)
            else:
                prior_withheld=[]
            withheld=list(prior_withheld)+retracted_withheld
            for item in evaluated:
                if item["code"]=="UNKNOWN":
                    entry={"evaluated_for":item.get("evaluated_for"),
                           "withhold_reason":item.get("withhold_reason"),
                           "contrary_evidence":list(item.get("contrary_evidence",[]))}
                    if item.get("method") in ("measured","estimated","indirect"):
                        entry["method"]=item["method"]
                    withheld.append(entry)
                    continue
                evidence["candidates"].append({
                    "code":item["code"],"label":item["label"],"confidence":item["confidence"],
                    "method":item["method"],"source":item["source"],
                    "basis":item["basis"],"limit":item["limit"],
                })
            withheld.sort(key=lambda w:(w.get("evaluated_for") or "",w.get("withhold_reason") or ""))
            evidence["candidates"].sort(key=lambda x:(x["code"],x.get("confidence",""),x.get("label","")))
            if evaluated or withheld or (same_sample and "cause_evaluation" in old):
                evidence["cause_evaluation"]={
                    "evaluated_at":int(now),"withheld":withheld,
                    "service_impact":"unverified",
                }
            if (same_sample
                    and old.get("candidates")==evidence["candidates"]
                    and old.get("neighbor_evidence")==evidence.get("neighbor_evidence")
                    and old.get("neighbor_observed_at")==evidence.get("neighbor_observed_at")
                    and ("cause_evaluation" in old)==("cause_evaluation" in evidence)
                    and old.get("cause_evaluation",{}).get("withheld")==evidence.get("cause_evaluation",{}).get("withheld")):
                return False
            rev=row[2]+1;payload=json.dumps(evidence,sort_keys=True,allow_nan=False)
            c.execute("UPDATE rf_incidents SET evidence_rev=?,evidence=? WHERE incident_id=?",(rev,payload,ident))
            c.execute("INSERT INTO rf_incident_events VALUES(?,?,?,?,?)",(ident,rev,int(now),row[0],payload))
            return True
    def current_id(self,c,radio_id,context):
        row=c.execute("""SELECT incident_id FROM rf_incidents WHERE radio_id=? AND context=? AND ended_at IS NULL""",
            (radio_id,context)).fetchone()
        return row[0] if row else None
    def list(self,page=1,status="all",start=None,end=None,size=50,current=(),query="",*,controller="",band="",new_only=False,windows=None,radio_ids=None):
        validate_filters(controller,band)
        if type(page) is not int or not 1<=page<=10000 or not 1<=size<=100 or status not in ("all","open","closed"):
            raise ValueError("invalid incident filter")
        end=int(self.clock())+1 if end is None else end
        if start is None:start=max(0,end-365*86400)
        if type(start) is not int or type(end) is not int or not 0<=start<end or end-start>366*86400:
            raise ValueError("invalid incident time range")
        if not isinstance(query, str) or len(query) > 128:
            raise ValueError("invalid incident search")
        if type(new_only) is not bool or (new_only and end-start>86400):
            raise ValueError("invalid new incident window")
        clause="first_at>=? AND first_at<?" if new_only else _OVERLAP
        params = [start, end]
        if radio_ids is not None:
            # Private exact Radio identities from the selected target are
            # applied before COUNT, ORDER BY and the page limit.
            clause += " AND radio_id IN (SELECT value FROM json_each(?))"
            params.append(json.dumps(sorted(radio_ids)))
        if windows is not None:
            clause += """ AND EXISTS (SELECT 1 FROM json_each(?) w
                WHERE controller=json_extract(w.value,'$[0]')
                AND first_at>=json_extract(w.value,'$[1]') AND first_at<json_extract(w.value,'$[2]'))"""
            params.append(json.dumps(windows))
        if controller:
            clause += " AND controller=?"
            params.append(controller)
        if band:
            if band == "unknown":
                clause += " AND (band IS NULL OR band NOT IN ('2.4GHz','5GHz','6GHz'))"
            else:
                clause += " AND band=?"
                params.append(band)
        parent_query=query.lower().startswith("parent:")
        if parent_query and not IDENT.fullmatch(query[7:].lower()):
            raise ValueError("invalid common incident search")
        if query and not parent_query:
            fields = ("ap_name", "controller", "band", "incident_id")
            clause += " AND (" + " OR ".join(f"instr(lower({field}),lower(?))>0" for field in fields) + ")"
            params.extend([query] * len(fields))
        # No internal MAC or context values leave this method.
        with self.transaction(wait=.5) as c:
            if parent_query:
                from .common_incidents import search_member_ids
                ids=search_member_ids(c,query[7:].lower())
                # Keep normal time/status/pagination filters on the verified
                # immutable member set. Never use a substring or partial link.
                if ids:
                    clause+=" AND incident_id IN ("+",".join("?" for _ in ids)+")"
                    params.extend(ids)
                else:
                    clause+=" AND 1=0"
            total, rows = _window_rows(c, clause, params, end=end, status=status,
                                       limit=size, offset=(page-1)*size)
            result=[]
            for item in rows:
                item["evidence"]=json.loads(item["evidence"]) if item["evidence"] is not None else {"candidates":[]}
                item["quality"] = "aos8_observed" if item.pop("automatic") else "local_operator_attested"
                live=bool(item.pop("live"))
                item["current_observation"]=live and item["incident_id"] in current and item["state"]!="UNCONFIRMED"
                item["display_state"]="UNCONFIRMED" if live and not item["current_observation"] else item["state"]
                result.append(item)
        return {"rows":result,"total":total,"page":page,"size":size,"scope":"radio_quality_observations","service_impact":"unverified"}

    def list_as_of(self, at, page=1, status="all", size=50, *, controller="", windows=None):
        """Return retained incident revisions recorded through the inclusive cutoff.

        last_at is the selected event time. An unchanged sample has no event.
        Open/closed and persistence reflect the retained revision sequence, and
        reviews reference evidence available by the cutoff. No row attests
        present freshness. The supported cutoff is within the past 365 days.
        """
        now = int(self.clock())
        if type(at) is not int or not max(0, now - 365 * 86400) <= at <= now:
            raise ValueError("invalid incident snapshot time")
        if (type(page) is not int or not 1 <= page <= 10000
                or type(size) is not int or not 1 <= size <= 100
                or status not in ("all", "open", "closed")):
            raise ValueError("invalid incident filter")

        # Evidence can carry forward from earlier revisions. A gap or a
        # future-dated predecessor makes subsequent revisions unavailable.
        query = f"""
            WITH bounds AS (SELECT :at AS cutoff), selected AS (
                SELECT incident_id FROM rf_incidents i
                WHERE i.first_at<=:at AND (:controller='' OR i.controller=:controller)
                  AND (:windows IS NULL OR EXISTS (SELECT 1 FROM json_each(:windows) w
                       WHERE i.controller=json_extract(w.value,'$[0]')
                       AND i.first_at>=json_extract(w.value,'$[1]') AND i.first_at<json_extract(w.value,'$[2]')))
            ), {_HISTORY}, snapshots AS (
                SELECT h.*, h.state IN ('RESOLVED','TRANSIENT','CONTEXT_LOST') AS closed
                FROM history h JOIN latest USING (incident_id, revision)
            ), filtered AS (
                SELECT * FROM snapshots
                WHERE :status='all' OR closed=(:status='closed')
            ), paged AS (
                SELECT * FROM filtered ORDER BY at DESC, incident_id LIMIT :size OFFSET :offset
            )
            SELECT total.n, p.incident_id, i.ap_name, i.controller, i.band, i.first_at,
                   p.at, p.persistent_at, CASE WHEN p.closed THEN p.at END,
                   p.state, p.revision, e.evidence, substr(i.context,1,5)='auto:',
                   r.verdict, r.reason, r.candidate, r.at, r.evidence_rev
            FROM (SELECT COUNT(*) AS n FROM filtered) total
            LEFT JOIN paged p ON 1=1
            LEFT JOIN rf_incidents i ON i.incident_id=p.incident_id
            LEFT JOIN rf_incident_events e ON e.incident_id=p.incident_id AND e.revision=p.revision
            {_REVIEW}
            ORDER BY p.at DESC, p.incident_id
        """
        fields = ("incident_id", "ap_name", "controller", "band", "first_at", "last_at",
                  "persistent_at", "ended_at", "state", "revision", "evidence")
        params = {"at": at, "status": status, "windows": json.dumps(windows) if windows is not None else None, "size": size, "offset": (page - 1) * size, "controller": controller}
        result = []
        # A single WAL-aware read sees one committed snapshot throughout the
        # statement. Historical work must not occupy the telemetry writer lock.
        uri = (self.store.root / "core.db").resolve().as_uri() + "?mode=ro"
        deadline = time.monotonic() + SNAPSHOT_QUERY_SECONDS
        with closing(sqlite3.connect(uri, uri=True, timeout=.5)) as c:
            c.set_progress_handler(lambda: time.monotonic() >= deadline, 1000)
            try:
                rows = c.execute(query, params).fetchall()
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT:
                    raise RuntimeError("incident snapshot query budget exceeded") from None
                raise
        total = rows[0][0]
        for row in rows:
            if row[1] is None:  # The count is returned even for an empty page.
                continue
            item = dict(zip(fields, row[1:]))
            item["evidence"] = json.loads(item["evidence"])
            item["quality"] = "aos8_observed" if row[-6] else "local_operator_attested"
            item["display_state"] = item["state"]
            item["current_observation"] = False
            review = row[-5:]
            item["review"] = None
            if review[0] is not None:
                item["review"] = dict(zip(("verdict", "reason", "candidate", "at", "revision"), review))
            item["review_current"] = review[4] == item["revision"]
            result.append(item)
        return {"rows": result, "total": total, "page": page, "size": size, "as_of": at,
                "scope": "radio_quality_observations", "service_impact": "unverified"}

    @staticmethod
    def _prior_resolved_observation(c,ident,first_at):
        """Bounded historical relation, never a claim of common cause/outage.

        Match private Radio identity, full observation context, controller and
        band, not a display name. Require an earlier persistent episode with
        an explicit policy resolution; context loss and transient closures are
        not recovery. No internal identity/context is returned.
        """
        row=c.execute("""SELECT p.incident_id,p.first_at,p.persistent_at,p.ended_at
            FROM rf_incidents AS n JOIN rf_incidents AS p
              ON p.radio_id=n.radio_id AND p.context=n.context
              AND p.controller=n.controller AND p.band=n.band
            WHERE n.incident_id=? AND p.incident_id<>n.incident_id
              AND p.state='RESOLVED' AND p.persistent_at IS NOT NULL
              AND p.ended_at>=? AND p.ended_at<?
              AND p.ended_at=p.last_at AND p.first_at>=0
              AND p.first_at<=p.persistent_at AND p.persistent_at<=p.ended_at
            ORDER BY p.ended_at DESC,p.incident_id LIMIT 1""",
            (ident,max(0,first_at-PRIOR_OBSERVATION_DAYS*86400),first_at)).fetchone()
        if row is None:return None
        prior,start,persistent,end=row
        if not isinstance(prior,str) or not IDENT.fullmatch(prior):
            raise ValueError("invalid prior incident ID")
        if any(type(t) is not int for t in (start,persistent,end)):
            raise ValueError("invalid prior incident times")
        return {"incident_id":prior,"first_at":start,"persistent_at":persistent,
                "ended_at":end,"gap_seconds":first_at-end,
                "relation":"same_observation_context","service_impact":"unverified"}

    @staticmethod
    def _recorded_repeat_observation(c,ident,first_at):
        """Read only revision one; old episodes have no recorded assessment."""
        row=c.execute("""SELECT at,evidence FROM rf_incident_events
            WHERE incident_id=? AND revision=1""",(ident,)).fetchone()
        if row is None:
            return False,None
        evidence=json.loads(row[1])
        if "repeat_observation" not in evidence:
            return False,None
        repeat=evidence["repeat_observation"]
        if row[0]!=first_at or evidence.get("observed_at")!=first_at:
            raise ValueError("invalid repeat observation event time")
        if repeat is None:
            return True,None
        if (type(repeat) is not dict or set(repeat)!={"prior_incident_id","prior_ended_at",
                "gap_seconds","relation","service_impact"}
            or type(repeat["prior_incident_id"]) is not str
            or not IDENT.fullmatch(repeat["prior_incident_id"])
            or repeat["prior_incident_id"]==ident
            or type(repeat["prior_ended_at"]) is not int or repeat["prior_ended_at"]<0
            or type(repeat["gap_seconds"]) is not int
            or not 0<repeat["gap_seconds"]<=REPEAT_OBSERVATION_SECONDS
            or first_at-repeat["prior_ended_at"]!=repeat["gap_seconds"]
            or repeat["relation"]!="repeat_rf_observation"
            or repeat["service_impact"]!="unverified"):
            raise ValueError("invalid recorded repeat observation")
        return True,repeat

    def timeline_congestion_time(self, ident, radio_id, controller, band, *, start, end):
        """One exact, confirmed RF-policy threshold observation, never a service cause."""
        if (not isinstance(ident, str) or not IDENT.fullmatch(ident)
                or not all(isinstance(value, str) and value for value in (radio_id, controller))
                or band not in ("2.4GHz", "5GHz")
                or type(start) is not int or type(end) is not int or not 0 <= start < end):
            return None
        try:
            with self.transaction() as c:
                row = c.execute("""
                    SELECT i.persistent_at,e.evidence
                    FROM rf_incidents i JOIN rf_incident_events e ON e.incident_id=i.incident_id
                    WHERE i.incident_id=? AND i.radio_id=? AND i.controller=? AND i.band=?
                      AND i.persistent_at>=? AND i.persistent_at<?
                      AND e.at=i.persistent_at AND e.state='PERSISTENT'
                      AND length(e.evidence)<=65536
                    ORDER BY e.revision LIMIT 1
                """,(ident,radio_id,controller,band,start,end)).fetchone()
        except (RuntimeError, sqlite3.OperationalError):
            return None
        if row is None:
            return None
        stamp, encoded = row
        try:
            data = json.loads(encoded)
        except (TypeError, ValueError, RecursionError):
            return None
        if not isinstance(data, dict):
            return None
        value = data.get("utilization")
        return stamp if (type(stamp) is int and data.get("observed_at")==stamp
            and data.get("risk_status")=="PERSISTENT" and data.get("band")==band
            and data.get("complete") is True and type(value) in (int,float) and 75<=value<=100) else None

    def capture_scope(self, ident, revision):
        """Return a private correlation key only for the evidence revision requested."""
        if not isinstance(ident, str) or not IDENT.fullmatch(ident) or type(revision) is not int:
            raise ValueError("invalid incident reference")
        with self.transaction() as c:
            row = c.execute("""SELECT i.radio_id,i.context,i.controller,e.evidence FROM rf_incidents AS i
                JOIN rf_incident_events AS e ON e.incident_id=i.incident_id
                WHERE i.incident_id=? AND e.revision=?""", (ident, revision)).fetchone()
        if row is None:
            return None
        evidence = json.loads(row[3])
        observed_at = evidence.get("observed_at")
        if type(observed_at) is not int:
            return None
        return {"radio_id": row[0], "context": row[1], "controller": row[2], "observed_at": observed_at}

    def detail(self,ident,*,token=None):
        if not isinstance(ident,str) or not IDENT.fullmatch(ident):raise ValueError("invalid incident ID")
        with self.transaction() as c:
            row=c.execute("""SELECT incident_id,ap_name,controller,band,first_at,last_at,persistent_at,ended_at,state,evidence_rev,evidence,
                       radio_id,substr(context,1,5)='auto:'
                FROM rf_incidents WHERE incident_id=?""",(ident,)).fetchone()
            if row is None:raise ValueError("unknown incident")
            item=dict(zip(("incident_id","ap_name","controller","band","first_at","last_at","persistent_at","ended_at","state","revision","evidence"),row))
            item["evidence"]=json.loads(item["evidence"])
            item["quality"] = "aos8_observed" if row[-1] else "local_operator_attested"
            if token:
                item["comparison_ap"] = token("obs-ap\0"+row[-2].rpartition(":")[0])
            events=c.execute("""SELECT revision,at,state,evidence FROM rf_incident_events WHERE incident_id=?
                ORDER BY revision DESC LIMIT 100""",(ident,)).fetchall()
            item["timeline"]=[{"revision":r,"at":t,"state":s,"evidence":json.loads(e)} for r,t,s,e in reversed(events)]
            item["timeline_truncated"]=item["revision"]>len(events)
            reviews=c.execute("""SELECT evidence_rev,at,verdict,reason,candidate FROM rf_incident_reviews
                WHERE incident_id=? ORDER BY at DESC,rowid DESC LIMIT 100""",(ident,)).fetchall()
            item["reviews"]=[dict(zip(("revision","at","verdict","reason","candidate"),r)) for r in reviews]
            item["reviews_truncated"]=c.execute("SELECT COUNT(*) FROM rf_incident_reviews WHERE incident_id=?",(ident,)).fetchone()[0]>len(reviews)
            item["prior_observation_window_days"]=PRIOR_OBSERVATION_DAYS
            item["prior_resolved_observation"]=self._prior_resolved_observation(c,ident,item["first_at"])
            item["repeat_observation_window_seconds"]=REPEAT_OBSERVATION_SECONDS
            item["repeat_observation_assessed"],item["repeat_observation"]=self._recorded_repeat_observation(c,ident,item["first_at"])
            from .common_incidents import lifecycle_for_child
            lifecycle=lifecycle_for_child(c,ident)
            if lifecycle is not None:item["common_incident_lifecycle"]=lifecycle
            item["service_impact"]="unverified"
            return item
    def review(self,ident,revision,request_id,user,verdict,reason,candidate):
        if (not isinstance(ident,str) or not IDENT.fullmatch(ident) or type(revision) is not int or revision<1
            or not isinstance(request_id,str) or not REQUEST.fullmatch(request_id)
            or not isinstance(user,str) or not USER.fullmatch(user)
            or verdict not in REVIEW_VERDICTS or reason not in REASONS
            or candidate not in ("RF01","RF02","RF03","RF04","RF05","RF06","RF07","RF08","AP01","AP02","CL01","CL02","UNKNOWN")):
            raise ValueError("invalid review")
        if candidate=="UNKNOWN" and verdict=="supported":raise ValueError("unknown cause cannot be confirmed")
        with self.transaction() as c:
            # Scope idempotency to the authenticated reviewer, not a global
            # user-supplied ID that could collide with another user.
            key=user+":"+request_id
            from .data_reset_history import action_is_retained
            if action_is_retained(c,"rf",key):
                raise ReviewConflict("evidence revision unavailable")
            existing=c.execute("""SELECT incident_id,evidence_rev,username,verdict,reason,candidate
                FROM rf_incident_reviews WHERE request_id=?""",(key,)).fetchone()
            if existing:
                if existing!=(ident,revision,user,verdict,reason,candidate):raise ValueError("request ID conflict")
                return {"incident_id":ident,"revision":revision,"recorded":True,"duplicate":True}
            # Historical evidence can be reviewed explicitly, including after
            # recovery. Such a review never counts as review of a newer revision.
            row=c.execute("SELECT evidence FROM rf_incident_events WHERE incident_id=? AND revision=?",(ident,revision)).fetchone()
            if row is None:raise ReviewConflict("evidence revision unavailable")
            if candidate not in {x["code"] for x in json.loads(row[0])["candidates"]}:raise ValueError("candidate not in evidence")
            c.execute("INSERT INTO rf_incident_reviews VALUES(?,?,?,?,?,?,?,?)",
                (key,ident,revision,user,int(self.clock()),verdict,reason,candidate))
            return {"incident_id":ident,"revision":revision,"recorded":True,"duplicate":False}

class ReviewConflict(RuntimeError):pass
