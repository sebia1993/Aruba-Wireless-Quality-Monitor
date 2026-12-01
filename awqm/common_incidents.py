"""Durable initial common RF incident evidence, not a service outage.

Only the coordinator's validated CL01 review is an admissible input. This
initial parent creation is not yet enabled in the live coordinator.
Existing parents may receive a bounded, exact-cohort recovery observation
from the coordinator. No new parent or retention hold is created by it.
"""
import json
from itertools import zip_longest
from uuid import uuid4
from .incidents import IDENT
from .controller_load_review import ControllerLoadHistory,review_common_groups

TABLES={"rf_common_incidents","rf_common_incident_children"}
MAX_PAIRS=100
MAX_PARENTS=5000
MAX_INT=2**63-1
RETENTION_SECONDS=365*86400

def _integer(value):
    return type(value) is int and 0<=value<=MAX_INT

def schema(c):
    found={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not found & TABLES:return False
    if not TABLES<=found:raise ValueError("common incident schema incomplete")
    return True

def _ident(value):
    return isinstance(value,str) and IDENT.fullmatch(value) is not None

def _pairs_valid(pairs,radio_at):
    if not isinstance(pairs,list) or not 1<=len(pairs)<=MAX_PAIRS:return False
    seen=set()
    for p in pairs:
        if not isinstance(p,dict) or set(p)!={"incident_ids","rf_candidate","overlap_mhz","window_start","window_end"}:return False
        ids=p["incident_ids"]
        if (not isinstance(ids,list) or len(ids)!=2 or not all(_ident(i) for i in ids)
                or ids[0]>=ids[1] or tuple(ids) in seen
                or p["rf_candidate"] not in ("RF05","RF06")
                or not _integer(p["overlap_mhz"]) or not 0<p["overlap_mhz"]<=160
                or not _integer(p["window_start"]) or not _integer(p["window_end"])
                or not p["window_start"]<=radio_at<=p["window_end"]
                or p["window_end"]-p["window_start"]>30):return False
        seen.add(tuple(ids))
    return True

def _resource_window_valid(evidence,radio_at,pairs):
    """Same bounded resource contract for capture and historical reads."""
    times=[evidence.get("cpu_at"),evidence.get("datapath_at"),radio_at]
    if not all(_integer(t) for t in times):return False
    if any(not p["window_start"]<=min(times)<=max(times)<=p["window_end"]
           for p in pairs):return False
    resources=[evidence.get(k) for k in
               ("cpu_percent","datapath_max_1s_percent","datapath_max_4s_percent")]
    return (all(type(v) in (int,float) and 0<=v<=100 for v in resources)
            and resources[0]>=70)

def project_pre_risk(resource,rf,first_at,count):
    """Freeze only the aligned pre-risk comparison for the entire parent cohort.

    The live review already checks connection, approval, epoch and exact
    Radio membership. Recheck its bounded public contract at capture and
    historical restore; never reconstruct missing prior measurements.
    """
    if not isinstance(resource,dict) or not isinstance(rf,dict):return None
    if not _integer(first_at) or first_at<300 or not _integer(count) or count<2:return None
    if type(resource.get("risk_first_at")) is not int or resource["risk_first_at"]!=first_at:return None
    times=[resource.get("cpu_at"),resource.get("datapath_at"),rf.get("radio_at")]
    if (not all(_integer(t) and first_at-900<=t<=first_at-300 for t in times)
            or max(times)-min(times)>30):return None
    metrics=("cpu_percent","datapath_max_1s_percent","datapath_max_4s_percent")
    if not all(type(resource.get(k)) in (int,float) and 0<=resource[k]<=100 for k in metrics):return None
    keys=("radio_count","prior_positive_risk_radio_count","prior_policy_normal_radio_count",
          "current_positive_risk_radio_count")
    if not all(_integer(rf.get(k)) and rf[k]<=count for k in keys):return None
    if (rf["radio_count"]!=count or rf["current_positive_risk_radio_count"]!=count
            or rf["prior_positive_risk_radio_count"]+rf["prior_policy_normal_radio_count"]>count):return None
    return {"resource":{k:resource[k] for k in ("risk_first_at","cpu_at","datapath_at",*metrics)},
            "rf":{k:rf[k] for k in ("radio_at",*keys)}}


def project_post_recovery(observation,terminal,initial_at,count):
    """Bounded historical comparison; no service or continuous-soak claim."""
    if not isinstance(observation,dict) or not _integer(initial_at):return None
    if not _integer(count) or count<2 or len(terminal)!=count:return None
    if any(not _integer(t) or t<=initial_at for _,_,t in terminal):return None
    first,last=min(t for _,_,t in terminal),max(t for _,_,t in terminal)
    if (observation.get("status")!="recovery_observation" or observation.get("code")!="CL01"
            or observation.get("verified") is not False
            or observation.get("service_impact")!="unverified"
            or not all(_integer(observation.get(k)) for k in
                       ("first_resolved_at","resolved_at","radio_count","ap_count"))
            or observation["first_resolved_at"]!=first or observation["resolved_at"]!=last
            or observation["radio_count"]!=count or observation["ap_count"]!=count):return None
    times=[observation.get(k) for k in ("cpu_at","datapath_at","radio_at")]
    if (not all(_integer(t) and last<t<=last+300 for t in times)
            or max(times)-min(times)>30):return None
    metrics=("cpu_percent","datapath_max_1s_percent","datapath_max_4s_percent")
    if not all(type(observation.get(k)) in (int,float) and 0<=observation[k]<=100 for k in metrics):return None
    return {**{k:observation[k] for k in ("status","code","verified","service_impact",
        "first_resolved_at","resolved_at","radio_count","ap_count","cpu_at",
        "datapath_at","radio_at",*metrics)},"terminal":[list(r) for r in terminal]}


def _terminal_references(c,children,window_end):
    """Require exact terminal snapshots and immutable RESOLVED events."""
    refs=[]
    for child,initial_revision in children:
        row=c.execute("""SELECT state,ended_at,last_at,evidence_rev,evidence
            FROM rf_incidents WHERE incident_id=?""",(child,)).fetchone()
        if row is None:return None
        state,end,last,revision,payload=row
        if (state!="RESOLVED" or not _integer(end) or end<=window_end or end!=last
                or not _integer(revision) or revision<=initial_revision):return None
        event=c.execute("""SELECT at,state,evidence FROM rf_incident_events
            WHERE incident_id=? AND revision=?""",(child,revision)).fetchone()
        if event!=(end,"RESOLVED",payload):return None
        try:e=json.loads(payload)
        except (ValueError,TypeError,RecursionError):return None
        if (not isinstance(e,dict) or not _integer(e.get("observed_at"))
                or e["observed_at"]!=end or e.get("risk_status")!="RESOLVED"
                or e.get("service_impact")!="unverified"):return None
        refs.append([child,revision,end])
    return refs


def _child_identity_valid(rows):
    """The original group must still identify distinct same-site APs."""
    if any(not isinstance(r[0],str) or r[0].count(":")<2
           or not _integer(r[1]) or not isinstance(r[4],str) or not r[4]
           for r in rows):return False
    physical=[r[0].rsplit(":",1)[0] for r in rows]
    return (len(set(physical))==len(rows)
            and len({p.split(":",1)[0] for p in physical})==1
            and len({r[4] for r in rows})==1
            and max(r[1] for r in rows)-min(r[1] for r in rows)<=30)

def _revision(c,ident,revision,radio_at,window_end):
    # Neighbor evidence is appended at its own observation time, which
    # can be later than the underlying Radio sample. Bind the immutable
    # revision to that exact Radio sample and the validated group window,
    # not to an impossible requirement that the neighbor event predate it.
    row=c.execute("""SELECT e.evidence FROM rf_incidents i JOIN rf_incident_events e
        ON e.incident_id=i.incident_id WHERE i.incident_id=? AND i.evidence_rev>=?
        AND e.revision=? AND e.state='PERSISTENT' AND e.at>=? AND e.at<=?
        AND i.first_at<=? AND i.last_at>=?
        AND (i.evidence_rev>? OR i.evidence=e.evidence)""",
        (ident,revision,revision,radio_at,window_end,radio_at,radio_at,revision)).fetchone()
    if row is None:return False
    try:e=json.loads(row[0])
    except (ValueError,TypeError,RecursionError):return False
    return (isinstance(e,dict) and _integer(e.get("observed_at"))
            and e["observed_at"]==radio_at and e.get("risk_status")=="PERSISTENT")

class CommonIncidents:
    def __init__(self,store,*,initialize=True):
        if store.mode!="diagnostic":raise ValueError("diagnostic store required")
        self.store=store
        if not initialize:return
        with store.lock,store._db(store.root/"core.db") as c:
            schema(c)
            c.executescript("""
            CREATE TABLE IF NOT EXISTS rf_common_incidents(
              parent_id TEXT PRIMARY KEY, radio_at INTEGER NOT NULL,
              window_start INTEGER NOT NULL, window_end INTEGER NOT NULL,
              evidence TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS rf_common_incident_children(
              child_id TEXT PRIMARY KEY, parent_id TEXT NOT NULL,
              evidence_rev INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS rf_common_parent_children
              ON rf_common_incident_children(parent_id,child_id);
            """)

    def preview_initial(self,controller,review,now):
        """Read-only initial parent preflight; never creates tables or holds.

        Counts refer only to the exact candidate groups at evaluation time.
        Eligible evidence is not authorization to persist a parent.
        """
        return self._capture_initial(controller,review,now,preview=True)

    def capture(self,controller,review,now):
        """Freeze first complete evidence and exact child revisions atomically.

        One immutable parent per disjoint child set. Never attach a child
        to a different parent, update its state, or treat missing data as
        recovery. Subsequent valid observations of the same group return
        the existing parent without rewriting its original evidence.
        """
        return self._capture_initial(controller,review,now,preview=False)

    def _capture_initial(self,controller,review,now,*,preview):
        if (not _integer(now) or review.get("status")!="review_candidate"
                or review.get("code")!="CL01" or review.get("verified") is not False
                or review.get("service_impact")!="unverified"):return None if preview else []
        radio_at=review.get("radio_at")
        common=review.get("common_incident_review",{})
        if (not _integer(radio_at) or not 0<=now-radio_at<=90
                or not _integer(review.get("valid_until")) or now>=review["valid_until"]
                or common.get("status")!="review_pairs" or common.get("verified") is not False
                or common.get("service_impact")!="unverified"
                or not _integer(common.get("valid_until")) or now>=common["valid_until"]):return None if preview else []
        pairs=common.get("pairs")
        if not _pairs_valid(pairs,radio_at):return None if preview else []
        group_review=review_common_groups(pairs)
        if group_review!=common.get("group_review"):return None if preview else []
        times=[review.get(k) for k in ("cpu_at","datapath_at","radio_at")]
        if not all(_integer(t) and 0<=now-t<=90 for t in times):return None if preview else []
        if not _resource_window_valid(review,radio_at,pairs):return None if preview else []
        if any(not 0<=now-p["window_end"]<=90 or now-p["window_start"]>90 for p in pairs):return None if preview else []
        resources={k:review.get(k) for k in ("cpu_percent","datapath_max_1s_percent","datapath_max_4s_percent")}
        parents=[];eligible=0
        with self.store.lock,self.store._db(self.store.root/"core.db") as c:
            has_schema=schema(c)
            if not has_schema and not preview:
                raise ValueError("common incident schema unavailable")
            for group in group_review["groups"]:
                ids=group["incident_ids"]
                rows=[c.execute("""SELECT radio_id,first_at,last_at,evidence_rev,controller,state,ended_at
                    FROM rf_incidents WHERE incident_id=?""",(i,)).fetchone() for i in ids]
                if any(r is None or r[2]!=radio_at or r[4]!=controller or r[5]!="PERSISTENT"
                       or r[6] is not None or not _revision(c,i,r[3],radio_at,group["window_end"]) for i,r in zip(ids,rows)):continue
                if not _child_identity_valid(rows):continue
                existing=({r[0] for i in ids for r in c.execute(
                    "SELECT parent_id FROM rf_common_incident_children WHERE child_id=?",(i,))}
                    if has_schema else set())
                if existing:
                    if len(existing)==1:
                        parent=next(iter(existing))
                        saved=[r[0] for r in c.execute("""SELECT child_id FROM rf_common_incident_children
                            WHERE parent_id=? ORDER BY child_id LIMIT 201""",(parent,))]
                        if saved==ids:
                            row=c.execute("SELECT * FROM rf_common_incidents WHERE parent_id=?",(parent,)).fetchone()
                            if row is not None:
                                try:_validated_parent(c,row)
                                except ValueError:continue
                                parents.append(parent)
                    continue
                # Creating a parent adds a durable hold and requires a
                # restorable complete member ledger. Initial/current revision
                # checks alone cannot detect a missing intermediate event or
                # a broken operator review. Use the restore contract before
                # preview eligibility and before the first parent write.
                # This is read-only under the same serialized store lock.
                try:
                    for ident in ids:
                        _validate_restored_member_ledger(c,ident)
                except ValueError:
                    continue
                stored_parents=(c.execute("SELECT COUNT(*) FROM rf_common_incidents").fetchone()[0]
                                if has_schema else 0)
                if stored_parents+(eligible if preview else 0)>=MAX_PARENTS:
                    continue
                if preview:
                    eligible+=1
                    continue
                parent=uuid4().hex
                links=[p for p in pairs if set(p["incident_ids"])<=set(ids)]
                evidence={"version":1,"confidence":"low","service_impact":"unverified",
                          "verified":False,"pairs":links,"cpu_at":times[0],"datapath_at":times[1],
                          **resources,"children":[[i,r[3]] for i,r in zip(ids,rows)]}
                # An aggregate comparison across additional risk Radios is
                # not evidence for this disjoint subset. Only an exact full
                # cohort may carry the pre-risk resource and RF comparison.
                if (review.get("baseline")=="observed" and review.get("rf_baseline")=="observed"
                        and type(review.get("radio_count")) is int and review["radio_count"]==len(ids)):
                    prior=project_pre_risk(review.get("baseline_observation"),
                        review.get("rf_baseline_observation"),min(r[1] for r in rows),len(ids))
                    if prior is not None:evidence["pre_risk"]=prior
                c.execute("INSERT INTO rf_common_incidents VALUES(?,?,?,?,?)",
                          (parent,radio_at,group["window_start"],group["window_end"],
                           json.dumps(evidence,sort_keys=True,allow_nan=False)))
                c.executemany("INSERT INTO rf_common_incident_children VALUES(?,?,?)",
                              [(i,parent,r[3]) for i,r in zip(ids,rows)])
                parents.append(parent)
        if preview:
            total=len(group_review["groups"])
            return {"status":"checked","evaluated_at":now,"group_count":total,
                    "eligible_new_groups":eligible,"existing_groups":len(parents),
                    "withheld_groups":total-eligible-len(parents)}
        return parents

    @classmethod
    def capture_existing_recovery(cls,store,controller,history,now):
        """Find an existing parent via one indexed child, never scan or create.

        The private history is the sole source of child IDs. The existing
        capture contract revalidates the entire exact cohort, terminal events,
        resources and observation window before writing anything.
        """
        if (store.mode!="diagnostic" or not _integer(now)
                or not isinstance(history,ControllerLoadHistory)
                or history.last_now!=now or not history.scope
                or history.scope[0]!=controller
                or not isinstance(history.recovery_observation,dict)
                or not isinstance(history.recovery,dict)):return False
        cohort=history.recovery.get("cohort")
        if not isinstance(cohort,dict) or not 2<=len(cohort)<=2*MAX_PAIRS:return False
        if any(not isinstance(v,tuple) or len(v)!=2 or not _ident(v[1])
               for v in cohort.values()):return False
        ids={v[1] for v in cohort.values()}
        if len(ids)!=len(cohort):return False
        with store.lock:
            with store._db(store.root/"core.db") as c:
                if not schema(c):return False
                row=c.execute("SELECT parent_id FROM rf_common_incident_children WHERE child_id=?",
                              (min(ids),)).fetchone()
            if row is None or not _ident(row[0]):return False
            return cls(store,initialize=False).capture_recovery(controller,row[0],history,now)

    def capture_recovery(self,controller,parent,history,now):
        """Append the first exact post-resolution comparison, once.

        Only consume the private accepted frame from the same controller
        evaluation; a public aggregate with the same count is insufficient.
        Initial evidence, membership and all existing retention holds stay
        unchanged. The coordinator uses capture_existing_recovery to locate
        only an existing parent through its private accepted history.
        """
        if (not _ident(parent) or not _integer(now)
                or not isinstance(history,ControllerLoadHistory)
                or history.last_now!=now or not history.scope
                or history.scope[0]!=controller):return False
        observation=history.recovery_observation
        state=history.recovery
        if (not isinstance(observation,dict) or not state
                or not _integer(observation.get("valid_until"))
                or now>=observation["valid_until"]
                or state["last_at"]!=observation.get("radio_at")):return False
        with self.store.lock,self.store._db(self.store.root/"core.db") as c:
            row=c.execute("SELECT * FROM rf_common_incidents WHERE parent_id=?",(parent,)).fetchone()
            if row is None:return False
            try:children=_validated_parent(c,row)
            except ValueError:return False
            evidence=json.loads(row[4])
            if "post_recovery" in evidence:return False
            risk=observation.get("risk_observation")
            if not isinstance(risk,dict) or risk!=state["risk"]:return False
            if (risk.get("radio_at")!=row[1] or any(risk.get(k)!=evidence.get(k) for k in
                    ("cpu_at","datapath_at","cpu_percent","datapath_max_1s_percent",
                     "datapath_max_4s_percent"))):return False
            terminal=_terminal_references(c,children,row[3])
            if terminal is None:return False
            # Compare exact private physical Radio/Incident membership and
            # explicit per-member resolution times to the committed ledger.
            expected={}
            for child,_,end in terminal:
                radio,owner=c.execute("SELECT radio_id,controller FROM rf_incidents WHERE incident_id=?",
                                      (child,)).fetchone()
                if owner!=controller or radio in expected:return False
                expected[radio]=(child,end)
            if set(state["cohort"])!=set(expected) or set(state["resolved"])!=set(expected):return False
            if any(state["cohort"][r][1]!=i or state["resolved"][r]!=end
                   for r,(i,end) in expected.items()):return False
            projected=project_post_recovery(observation,terminal,row[1],len(children))
            if projected is None:return False
            evidence["post_recovery"]=projected
            c.execute("UPDATE rf_common_incidents SET evidence=? WHERE parent_id=?",
                      (json.dumps(evidence,sort_keys=True,allow_nan=False),parent))
            return True


def validate_links(c, *, complete_ledgers=False):
    """Read-only logical validation of copied core, not just file integrity.

    Restore additionally verifies each member's complete ledger on the
    isolated copy. Ordinary reference checks retain their bounded scope.
    """
    if not schema(c):return
    if c.execute("""SELECT 1 FROM rf_common_incident_children ch
        LEFT JOIN rf_common_incidents p ON p.parent_id=ch.parent_id
        WHERE p.parent_id IS NULL LIMIT 1""").fetchone():raise ValueError("common incident parent unavailable")
    for row in c.execute("SELECT * FROM rf_common_incidents"):
        children=_validated_parent(c,row)
        if complete_ledgers:
            for child,_ in children:
                _validate_restored_member_ledger(c,child)

def _validate_restored_member_ledger(c,child):
    """Stream one member's complete revisions and review references.

    A valid checksum and the parent's referenced events cannot establish
    completeness of unreferenced intermediate history. Called on an isolated
    restore copy or within the existing serialized live capture transaction.
    No evidence is repaired or written; memory use is independent of revisions.
    """
    snapshot=c.execute("""SELECT evidence_rev,state,evidence FROM rf_incidents
        WHERE incident_id=?""",(child,)).fetchone()
    if snapshot is None or not _integer(snapshot[0]) or snapshot[0]<1:
        raise ValueError("common incident member ledger invalid")
    count=0
    latest=None
    for event in c.execute("""SELECT revision,at,state,evidence FROM rf_incident_events
            WHERE incident_id=? ORDER BY revision""",(child,)):
        count+=1
        if not _integer(event[0]) or event[0]!=count or not _integer(event[1]):
            raise ValueError("common incident member ledger invalid")
        latest=event
    if count!=snapshot[0] or latest is None or latest[2:]!=snapshot[1:]:
        raise ValueError("common incident member ledger invalid")
    for rev,at,event_at,state,payload in c.execute("""SELECT r.evidence_rev,r.at,e.at,e.state,e.evidence
            FROM rf_incident_reviews r LEFT JOIN rf_incident_events e
                ON e.incident_id=r.incident_id AND e.revision=r.evidence_rev
            WHERE r.incident_id=?""",(child,)):
        if (not _integer(rev) or rev<1 or not _integer(at) or not _integer(event_at)
                or at<event_at or state is None or payload is None):
            raise ValueError("common incident member review invalid")

def _validated_parent(c,row):
    parent,at,start,end,payload=row
    try:e=json.loads(payload)
    except (ValueError,TypeError,RecursionError) as exc:raise ValueError("common incident evidence invalid") from exc
    if (not _ident(parent) or not _integer(at) or not isinstance(e,dict)
            or e.get("version")!=1 or e.get("confidence")!="low" or e.get("verified") is not False
            or e.get("service_impact")!="unverified" or not _pairs_valid(e.get("pairs"),at)):
        raise ValueError("common incident evidence invalid")
    if not _resource_window_valid(e,at,e["pairs"]):
        raise ValueError("common incident resource evidence invalid")
    groups=review_common_groups(e["pairs"])
    if groups["withheld_components"] or len(groups["groups"])!=1:raise ValueError("common incident group invalid")
    g=groups["groups"][0]
    children=[list(r) for r in c.execute("""SELECT child_id,evidence_rev FROM rf_common_incident_children
        WHERE parent_id=? ORDER BY child_id LIMIT 201""",(parent,))]
    if ([i for i,_ in children]!=g["incident_ids"] or children!=e.get("children")
            or (start,end)!=(g["window_start"],g["window_end"])):
        raise ValueError("common incident membership mismatch")
    if any(not _integer(rev) or rev<1 or not _revision(c,i,rev,at,end) for i,rev in children):
        raise ValueError("common incident child revision unavailable")
    rows=[c.execute("""SELECT radio_id,first_at,last_at,evidence_rev,controller
        FROM rf_incidents WHERE incident_id=?""",(i,)).fetchone() for i,_ in children]
    if any(r is None for r in rows) or not _child_identity_valid(rows):
        raise ValueError("common incident child identity mismatch")
    if "pre_risk" in e:
        prior=e["pre_risk"]
        if (not isinstance(prior,dict) or project_pre_risk(prior.get("resource"),prior.get("rf"),
                min(r[1] for r in rows),len(children))!=prior):
            raise ValueError("common incident pre-risk comparison invalid")
    if "post_recovery" in e:
        post=e["post_recovery"]
        terminal=_terminal_references(c,children,end)
        if (terminal is None or not isinstance(post,dict) or
                project_post_recovery(post,terminal,at,len(children))!=post):
            raise ValueError("common incident post-recovery comparison invalid")
    return children

def project_initial_observation(observation,ids):
    """Allowlisted historical CL01 resource and RF pair evidence only.

    The caller must obtain this from a validated immutable parent.
    Never infer a current state, verified cause or service impact.
    """
    if not isinstance(observation,dict):return None
    at,start,end=(observation.get(k) for k in ("radio_at","window_start","window_end"))
    pairs=observation.get("pairs")
    if (not all(_integer(t) for t in (at,start,end))
            or not start<=at<=end or end-start>30
            or observation.get("code")!="CL01" or observation.get("confidence")!="low"
            or not _pairs_valid(pairs,at)
            or not _resource_window_valid(observation,at,pairs)):
        return None
    groups=review_common_groups(pairs)
    if groups["withheld_components"] or len(groups["groups"])!=1:return None
    group=groups["groups"][0]
    if (group["incident_ids"]!=sorted(ids)
            or (group["window_start"],group["window_end"])!=(start,end)):return None
    result={k:observation[k] for k in ("code","confidence","radio_at","window_start",
        "window_end","cpu_at","cpu_percent","datapath_at","datapath_max_1s_percent",
        "datapath_max_4s_percent")}
    result["pairs"]=[dict(incident_ids=list(pair["incident_ids"]),
        rf_candidate=pair["rf_candidate"],overlap_mhz=pair["overlap_mhz"],
        window_start=pair["window_start"],window_end=pair["window_end"]) for pair in pairs]
    return result


def _retention_preview(c,children,last_resolved_at):
    """Minimum review age only; never authorize retirement or release holds.

    Existing retention keeps each closed incident for more than 365 days
    after its final observation or most recent operator review. A parent
    must preserve every child at least that long. Unknown evidence keeps
    the group held without a calculated boundary.
    """
    anchor=last_resolved_at
    if not _integer(anchor):return None
    for child,_ in children:
        # Every review is evidence, not only the newest one. A valid
        # recent review cannot conceal a broken older event reference.
        for at,rev,event_at in c.execute("""SELECT r.at,r.evidence_rev,e.at FROM rf_incident_reviews r
            LEFT JOIN rf_incident_events e ON e.incident_id=r.incident_id AND e.revision=r.evidence_rev
            WHERE r.incident_id=?""",(child,)):
            if (not _integer(at) or not _integer(rev) or rev<1 or
                    not _integer(event_at) or at<event_at):return None
            anchor=max(anchor,at)
    # Existing cutoff uses strictly earlier (<), not <=.
    if anchor>MAX_INT-RETENTION_SECONDS-1:return None
    return anchor+RETENTION_SECONDS+1

def lifecycle_for_child(c,ident):
    """Historical resolution evidence for one immutable group, not live RF state.

    Read under the existing incident transaction. Do not close/reassign a
    parent or change retention; a missing or invalid event cannot prove recovery.
    """
    if not schema(c):return None
    link=c.execute("SELECT parent_id FROM rf_common_incident_children WHERE child_id=?",
                   (ident,)).fetchone()
    if link is None:return None
    parent=link[0]
    result={"parent_id":parent if _ident(parent) else None,
            "status":"unavailable","child_count":None,"resolved_count":None,
            "first_resolved_at":None,"last_resolved_at":None,
            "service_impact":"unverified","verified":False,
            "members":None,"terminal_observation":None,"initial_observation":None,"pre_risk_observation":None,
            "post_recovery_observation":None,
            "retention":{"status":"held","recheck_not_before":None}}
    row=c.execute("SELECT * FROM rf_common_incidents WHERE parent_id=?",(parent,)).fetchone()
    if row is None:return result
    try:children=_validated_parent(c,row)
    except ValueError:return result
    resolved=[]
    closed=[]
    context_lost=0
    members=[]
    for child,initial_revision in children:
        snapshot=c.execute("""SELECT state,ended_at,last_at,evidence_rev,evidence
            FROM rf_incidents WHERE incident_id=?""",(child,)).fetchone()
        if snapshot is None:return result
        state,end,last,revision,payload=snapshot
        member={"incident_id":child,"initial_revision":initial_revision,"resolved_at":None}
        members.append(member)
        if state not in ("RESOLVED","CONTEXT_LOST"):
            if end is not None or state not in ("DETECTED","PERSISTENT","RECOVERING","UNCONFIRMED"):
                return result
            continue
        if (not _integer(end) or end<=row[3] or not _integer(last)
                or not row[1]<=last<=end
                or not _integer(revision) or revision<=initial_revision):return result
        event=c.execute("""SELECT at,state,evidence FROM rf_incident_events
            WHERE incident_id=? AND revision=?""",(child,revision)).fetchone()
        if event!=(end,state,payload):return result
        try:e=json.loads(payload)
        except (ValueError,TypeError,RecursionError):return result
        if (not isinstance(e,dict) or not _integer(e.get("observed_at"))
                or not row[1]<=e["observed_at"]<=last
                or e.get("service_impact")!="unverified"):return result
        if state=="RESOLVED":
            if end!=last or e["observed_at"]!=end or e.get("risk_status")!="RESOLVED":return result
            resolved.append(end)
            member["resolved_at"]=end
        else:
            # A lost collection context is a terminal historical record,
            # not a recovery. The prior observation may be older than the
            # context-change event; preserve the distinct event time.
            if (end<=last or e.get("reason")!="observation_context_changed"
                    or e.get("risk_status") not in ("DETECTED","PERSISTENT","RECOVERING","UNKNOWN","WATCH","NORMAL")):
                return result
            context_lost+=1
        closed.append(end)
    # Publish the complete immutable membership only after every child has
    # been checked. No private Radio identity, reviewer or live status.
    # Read the same immutable, already validated payload, not current WLC
    # state or latest child evidence. Project only approved historical fields.
    evidence=json.loads(row[4])
    initial=project_initial_observation(dict(evidence,code="CL01",radio_at=row[1],
        window_start=row[2],window_end=row[3]),[child for child,_ in children])
    if initial is None:return result
    result.update(initial_observation=initial,pre_risk_observation=evidence.get("pre_risk"),
                  post_recovery_observation=evidence.get("post_recovery"),
                  members=members,status=("all_children_resolved_observed" if len(resolved)==len(children)
                          else "not_all_resolved_observed"),
                  child_count=len(children),resolved_count=len(resolved),
                  first_resolved_at=min(resolved) if resolved else None,
                  last_resolved_at=max(resolved) if resolved else None)
    result["terminal_observation"]={"closed_count":len(closed),
        "context_lost_count":context_lost,"last_closed_at":max(closed) if closed else None}
    if len(closed)==len(children):
        # Keep all references held. Age is only the earliest review date,
        # including later preserved recovery evidence and operator reviews.
        anchor=max(closed)
        post=evidence.get("post_recovery")
        if post is not None:
            anchor=max(anchor,post["cpu_at"],post["datapath_at"],post["radio_at"])
        result["retention"]["recheck_not_before"]=_retention_preview(c,children,anchor)
    return result


def search_member_ids(c,parent):
    """Exact opaque parent lookup inside the authenticated incident read.

    No partial membership on damaged evidence, no raw Radio identity, and
    no new write or live request. A legacy DB or unknown ID has no match.
    """
    if not _ident(parent):raise ValueError("invalid common incident ID")
    if not schema(c):return []
    row=c.execute("SELECT * FROM rf_common_incidents WHERE parent_id=?",(parent,)).fetchone()
    if row is None:return []
    try:children=_validated_parent(c,row)
    except ValueError as exc:raise RuntimeError("common incident search unavailable") from exc
    return [i for i,_ in children]


def held_children(c,ids):
    """Until parent lifecycle is implemented, never retire referenced children."""
    if not schema(c):return set()
    return {i for i in ids if c.execute(
        "SELECT 1 FROM rf_common_incident_children WHERE child_id=?",(i,)).fetchone()}

def backup_matches(c,backup,ident):
    """A raw day with a grouped child needs its exact immutable parent copy."""
    if not schema(c):return True
    child=c.execute("SELECT * FROM rf_common_incident_children WHERE child_id=?",(ident,)).fetchone()
    if child is None:return True
    if not schema(backup):return False
    parent=child[1]
    for query in ("SELECT * FROM rf_common_incidents WHERE parent_id=?",
                  "SELECT * FROM rf_common_incident_children WHERE parent_id=? ORDER BY child_id"):
        a=c.execute(query,(parent,)).fetchall()
        b=backup.execute(query,(parent,)).fetchall()
        if not a or a!=b:return False
    # Parent references do not cover every member revision: a peer can
    # acquire intermediate evidence or close without a post-recovery
    # comparison. Match the complete cohort ledger, including snapshots
    # and contiguous revision streams, even outside the raw day's span.
    # Queries use incident IDs and the existing event primary key. Stream
    # rather than materialize potentially long histories under the lock.
    for db in (c,backup):
        row=db.execute("SELECT * FROM rf_common_incidents WHERE parent_id=?",(parent,)).fetchone()
        try:children=_validated_parent(db,row)
        except ValueError:return False
    snapshot="""SELECT radio_id,context,ap_name,controller,band,first_at,last_at,
                       persistent_at,ended_at,state,evidence_rev,evidence
                FROM rf_incidents WHERE incident_id=?"""
    events="""SELECT revision,at,state,evidence FROM rf_incident_events
              WHERE incident_id=? ORDER BY revision"""
    for child,_ in children:
        current=c.execute(snapshot,(child,)).fetchone()
        if current is None or current!=backup.execute(snapshot,(child,)).fetchone():return False
        revision=current[10]
        if not _integer(revision) or revision<1:return False
        count=0
        latest=None
        for live,saved in zip_longest(c.execute(events,(child,)),backup.execute(events,(child,))):
            count+=1
            if (live is None or live!=saved or not _integer(live[0])
                    or live[0]!=count or not _integer(live[1])):return False
            latest=live
        if count!=revision or latest is None or latest[2:]!=current[9:10]+current[11:12]:
            return False
    # Stream only reviews belonging to the bounded cohort, with the exact
    # reviewed event from each copy. Never disclose reviewer identity or
    # evidence here; a mismatch only withholds the existing expiry gate.
    reviews="""SELECT r.request_id,r.evidence_rev,r.username,r.at,r.verdict,r.reason,
                    r.candidate,e.at,e.state,e.evidence
                FROM rf_incident_reviews r LEFT JOIN rf_incident_events e
                    ON e.incident_id=r.incident_id AND e.revision=r.evidence_rev
                WHERE r.incident_id=? ORDER BY r.request_id"""
    for child,_ in children:
        for live,saved in zip_longest(c.execute(reviews,(child,)),backup.execute(reviews,(child,))):
            if live is None or live!=saved:return False
            rev,at,event_at=live[1],live[3],live[7]
            if (not _integer(rev) or rev<1 or not _integer(at) or
                    not _integer(event_at) or at<event_at or live[8] is None or
                    live[9] is None):return False
    return True
