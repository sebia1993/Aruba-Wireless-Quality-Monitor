"""Explicit, evidence-gated local retention.

No automatic deletion without the protected local policy. A raw partition
is eligible only after both aggregates, backup coverage and incident evidence
are verified. Existing backups are not automatically removed.
"""
import json,sqlite3
import threading
from pathlib import Path
from contextlib import contextmanager,nullcontext
from itertools import zip_longest
from .service_config import safe_path
from .storage import AGG_COLUMNS,DAY,day_for,day_start

POLICY={"version":1,"enabled":True,"authorized":True,"policy":"balanced-7-30-365-v1"}
CL02_POLICY={"version":1,"enabled":True,"authorized":True,"policy":"cl02-receipt-retirement-v1"}


class RawHistoryChoice:
    """Separate consent for raw Radio history only. Existing policies and archives keep their scope."""
    lock = threading.RLock()

    def __init__(self, root):
        self.root = root

    def get(self):
        path = safe_path(self.root, "config/radio-history-days.json")
        with self.lock:
            if not path.exists():
                return None
            if path.stat().st_size > 1024:
                raise ValueError("invalid raw history policy")
            policy = json.loads(path.read_text(encoding="utf-8"))
            days = policy.get("days") if isinstance(policy, dict) else None
            if (policy != {"version": 1, "scope": "raw-radio", "days": days}
                    or days is not None and (type(days) is not int or days not in (7, 14, 30))):
                raise ValueError("invalid raw history policy")
            return days

    def set(self, days):
        from .fs_safe import atomic_write_text
        if days is not None and (type(days) is not int or days not in (7, 14, 30)):
            raise ValueError("보관 기간을 7일, 14일 또는 30일 중에서 선택하세요.")
        with self.lock:
            path = safe_path(self.root, "config/radio-history-days.json")
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(path, json.dumps({"version": 1, "scope": "raw-radio", "days": days}))


def raw_day_hold(store, live, saved, backup, day, verified_files):
    state = live.execute("SELECT revision,completed_revision,raw_count FROM aggregate_manifest WHERE day=?",
                         (day,)).fetchone()
    if not state or state[0] != state[1] or state[2] is None:
        return "aggregates_incomplete"
    if not _backup_day(store, backup, day, state, verified_files):
        return "aggregate_backup_behind"
    return _incident_evidence(live, saved, day_start(day), day_start(day) + 86400)

def load_retention(cfg):
    p=safe_path(cfg.root,"config/retention.json")
    if not p.exists():return False
    if p.stat().st_size>4096:raise ValueError("retention policy too large")
    d=json.loads(p.read_text(encoding="utf-8"))
    if d=={"version":1,"enabled":False}:return False
    if d!=POLICY:raise ValueError("explicit retention authorization required")
    return True

def load_cl02_retention(cfg):
    p=safe_path(cfg.root,"config/cl02-retention.json")
    if not p.exists():return False
    if p.stat().st_size>4096:raise ValueError("cl02 retention policy too large")
    d=json.loads(p.read_text(encoding="utf-8"))
    if d=={"version":1,"enabled":False}:return False
    if d!=CL02_POLICY:raise ValueError("explicit cl02 retention authorization required")
    return True

@contextmanager
def readonly(path):
    p=Path(path).resolve()
    c=sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True)
    try:yield c
    finally:c.close()

def _days(store):
    return sorted(m[1] for p in store.root.glob("radio_*.db") if (m:=DAY.fullmatch(p.name)))

def _has_tables(c,names):
    found={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return set(names)<=found

EVIDENCE_TABLES=("rf_incidents","rf_incident_events","rf_incident_reviews","radio_quality_events")

def _same_rows(c,backup,query,args):
    """Compare ordered evidence without loading a day's rows into memory."""
    return all(left==right for left,right in zip_longest(
        c.execute(query,args),backup.execute(query,args)))

def _incident_evidence(c,backup,start,end):
    if not _has_tables(c,EVIDENCE_TABLES) or not _has_tables(backup,EVIDENCE_TABLES):
        return "incident_schema_missing"
    # Do not age out raw data that intersects the actually observed span
    # of an unresolved incident. A long-stale incident does not hold every
    # subsequent unrelated day indefinitely.
    affected=c.execute("""SELECT incident_id,evidence_rev,ended_at FROM rf_incidents
        WHERE first_at<? AND last_at>=?""",(end,start)).fetchall()
    if any(row[2] is None for row in affected):return "open_incident_evidence"
    from .common_incidents import backup_matches
    for ident,rev,_ in affected:
        try:
            if not backup_matches(c,backup,ident):return "common_incident_backup_mismatch"
        except (ValueError,sqlite3.Error):return "common_incident_schema_invalid"
        local=c.execute("SELECT COUNT(*),MIN(revision),MAX(revision) FROM rf_incident_events WHERE incident_id=?",(ident,)).fetchone()
        if local!=(rev,1,rev):return "incomplete_incident_evidence"
        if c.execute("""SELECT 1 FROM rf_incident_reviews r WHERE r.incident_id=?
           AND NOT EXISTS(SELECT 1 FROM rf_incident_events e WHERE e.incident_id=r.incident_id AND e.revision=r.evidence_rev) LIMIT 1""",(ident,)).fetchone():
            return "incomplete_review_evidence"
        saved=backup.execute("SELECT evidence_rev FROM rf_incidents WHERE incident_id=?",(ident,)).fetchone()
        if not saved or saved[0]<rev:return "incident_backup_behind"
        saved_events=backup.execute("SELECT COUNT(*) FROM rf_incident_events WHERE incident_id=? AND revision<=?",(ident,rev)).fetchone()[0]
        if saved_events!=rev:return "incident_backup_incomplete"
        # A valid backup hash and equal revision/count do not establish
        # that this backup actually contains the same incident evidence.
        snapshot = """SELECT incident_id,radio_id,context,ap_name,controller,band,
            first_at,last_at,persistent_at,ended_at,state,evidence_rev,evidence
            FROM rf_incidents WHERE incident_id=?"""
        if not _same_rows(c,backup,snapshot,(ident,)):
            return "incident_backup_snapshot_mismatch"
        events = """SELECT revision,at,state,evidence FROM rf_incident_events
            WHERE incident_id=? AND revision<=? ORDER BY revision"""
        if not _same_rows(c,backup,events,(ident,rev)):
            return "incident_backup_event_mismatch"
        # Reviews are append-only and do not advance the incident revision.
        # A matching revision alone cannot establish that a later review was saved.
        review_columns = "request_id,incident_id,evidence_rev,username,at,verdict,reason,candidate"
        reviews = c.execute(f"SELECT {review_columns} FROM rf_incident_reviews WHERE incident_id=?", (ident,))
        for review in reviews:
            archived = backup.execute(f"SELECT {review_columns} FROM rf_incident_reviews WHERE request_id=?",
                                      (review[0],)).fetchone()
            if archived != review:
                return "review_backup_behind"
    # Pre-ledger quality records or inconsistent migrations must not be
    # mistaken for evidence preserved elsewhere.
    orphan=c.execute("""SELECT 1 FROM radio_quality_events q WHERE q.observed_at>=? AND q.observed_at<?
       AND q.status IN ('DETECTED','PERSISTENT','RECOVERING','RESOLVED')
       AND NOT EXISTS(SELECT 1 FROM rf_incidents i WHERE i.radio_id=q.radio_id AND i.context=q.context
          AND i.first_at<=q.observed_at AND i.last_at>=q.observed_at) LIMIT 1""",(start,end)).fetchone()
    if orphan:return "legacy_or_unmapped_evidence"
    # The ledger transitions are separate from incident revisions. Preserve
    # the raw day if any risk transition (including its score) differs.
    transitions = """SELECT radio_id,observed_at,approval,context,status,score
        FROM radio_quality_events WHERE observed_at>=? AND observed_at<?
        AND status IN ('DETECTED','PERSISTENT','RECOVERING','RESOLVED')
        ORDER BY radio_id,observed_at,approval,context,status"""
    if not _same_rows(c,backup,transitions,(start,end)):
        return "quality_event_backup_mismatch"
    return None

def _backup_day(store,backup,day,state,verified_files):
    start=day_start(day);end=start+86400
    with readonly(backup/"core.db") as c:
        saved=c.execute("SELECT revision,completed_revision,raw_count FROM aggregate_manifest WHERE day=?",(day,)).fetchone()
        if saved!=state:return False
    for label in ("5m","1h"):
        name=f"radio_{label}_{day[:6]}.db"
        if name not in verified_files:return False
        p=backup/name
        live=store.root/name
        if not p.is_file() or not live.is_file():return False
        # A matching manifest revision and observation total are necessary,
        # but cannot establish equality of the actual aggregate evidence.
        # The caller holds store.lock and the day's completed revision must
        # be current. Read the live WAL-aware database, not an immutable view.
        columns=",".join(AGG_COLUMNS)
        query=f"""SELECT {columns} FROM radio_aggregate
            WHERE bucket>=? AND bucket<?
            ORDER BY bucket,radio_id,epoch,band,channel,source"""
        with readonly(p) as c,store._db(live) as current:
            n=c.execute("SELECT COALESCE(SUM(observed),0) FROM radio_aggregate WHERE bucket>=? AND bucket<?",(start,end)).fetchone()[0]
            if n!=state[2]:return False
            if not _same_rows(current,c,query,(start,end)):return False
    return True

def _incident_reference_holds(c,candidate_ids):
    """Preserve targets of stored incident relationships, including old revisions.

    A referenced target is held even when its source is also eligible this
    pass: the source may be removed first, never leaving a dangling link.
    Unknown/malformed evidence cannot prove that a target is unreferenced.
    Stream rows under the existing writer lock; do not materialize the ledger.
    """
    if not candidate_ids:return set()
    from .common_incidents import held_children
    try:held=held_children(c,candidate_ids)
    except (ValueError,sqlite3.Error):return set(candidate_ids)
    return held|_evidence_references(c,candidate_ids,initial=held)

def _evidence_references(c,candidate_ids,exempt=frozenset(),initial=frozenset()):
    """Candidates referenced from stored incident evidence.

    References whose source is in ``exempt`` do not count; this is used only
    for a cohort that is removed as a whole in one transaction, so a link
    between two removed members cannot dangle. Every payload, including
    exempt ones, must still parse: unknown evidence holds all candidates.
    """
    held=set(initial)
    candidate_ids=set(candidate_ids)
    for source,payload in c.execute("""SELECT incident_id,evidence FROM rf_incidents
        UNION ALL SELECT incident_id,evidence FROM rf_incident_events"""):
        try:
            evidence=json.loads(payload)
        except (ValueError,TypeError,RecursionError):
            return set(candidate_ids)
        if not isinstance(evidence,dict):return set(candidate_ids)
        if source in exempt:continue
        pending=[evidence]
        while pending:
            item=pending.pop()
            if isinstance(item,dict):pending.extend(item.values())
            elif isinstance(item,list):pending.extend(item)
            elif isinstance(item,str) and item!=source and item in candidate_ids:
                held.add(item)
        if held==candidate_ids:break
    return held-set(initial)

def _retire_common_parents(c,matched,cutoff,retained_days):
    """Atomically retire whole, already reviewed common incident cohorts.

    Caller holds the writer lock inside the protected, explicitly authorized
    retention pass, and ``matched`` contains only parents whose complete
    cohort ledger matched a verified backup after the minimum age. Each
    cohort is rechecked here, then the parent, its member links and every
    member's reviews/events/quality transitions are removed under one
    savepoint. A parent is never partially retired and a member referenced
    from evidence outside the cohort stays held. Any failed post-check rolls
    back that cohort only; other holds and deletion conditions are unchanged.
    """
    from .common_incidents import validate_links
    outcome={"retired":0,"incidents_deleted":0,"held":{}}
    def hold(reason):
        outcome["held"][reason]=outcome["held"].get(reason,0)+1
    for parent,members in matched:
        members=sorted(members)
        cohort=set(members)
        if not members or len(cohort)!=len(members):
            hold("evidence_unavailable");continue
        marks=",".join("?"*len(members))
        try:
            linked=[r[0] for r in c.execute("""SELECT child_id FROM rf_common_incident_children
                WHERE parent_id=? ORDER BY child_id""",(parent,))]
            if linked!=members:
                hold("membership_changed");continue
            rows=[c.execute("""SELECT radio_id,context,first_at,last_at,ended_at
                FROM rf_incidents WHERE incident_id=?""",(m,)).fetchone() for m in members]
            if any(r is None or any(type(t) is not int for t in r[2:])
                   or not 0<=r[2]<=r[3]<=r[4] or r[3]>=cutoff or r[4]>=cutoff for r in rows):
                hold("member_not_aged");continue
            if c.execute(f"""SELECT 1 FROM rf_incident_reviews WHERE at>=?
                AND incident_id IN ({marks}) LIMIT 1""",(cutoff,*members)).fetchone():
                hold("member_not_aged");continue
            if any(d<max(r[3],r[4])+1 and d+86400>r[2] for r in rows for d in retained_days):
                hold("raw_evidence_present");continue
            if _evidence_references(c,cohort,exempt=cohort):
                hold("external_reference");continue
        except (ValueError,sqlite3.Error):
            hold("evidence_unavailable");continue
        c.execute("SAVEPOINT awqm_common_retire")
        try:
            c.execute("DELETE FROM rf_common_incident_children WHERE parent_id=?",(parent,))
            c.execute("DELETE FROM rf_common_incidents WHERE parent_id=?",(parent,))
            for ident,(rid,ctx,first,last,_) in zip(members,rows):
                c.execute("DELETE FROM rf_incident_reviews WHERE incident_id=?",(ident,))
                c.execute("DELETE FROM rf_incident_events WHERE incident_id=?",(ident,))
                c.execute("""DELETE FROM radio_quality_events WHERE radio_id=? AND context=?
                    AND observed_at BETWEEN ? AND ?""",(rid,ctx,first,last))
                c.execute("DELETE FROM rf_incidents WHERE incident_id=?",(ident,))
            # Post-check on the same transaction: no orphan link and every
            # remaining parent still satisfies its capture contract.
            if c.execute(f"""SELECT 1 FROM rf_common_incident_children
                WHERE child_id IN ({marks}) LIMIT 1""",members).fetchone():
                raise ValueError("common incident member still linked")
            validate_links(c)
        except (ValueError,sqlite3.Error):
            c.execute("ROLLBACK TO awqm_common_retire")
            c.execute("RELEASE awqm_common_retire")
            hold("retirement_rolled_back");continue
        c.execute("RELEASE awqm_common_retire")
        outcome["retired"]+=1
        outcome["incidents_deleted"]+=len(members)
    return outcome

def _common_retirement_reviews(c,backup,candidate_ids,retained_days,now,limit,matched=None):
    """Bounded, read-only age/raw/backup review of distinct held parents.

    Caller holds the writer lock and supplies an already verified backup
    connection (or None). A matching cohort is not deletion authorization by
    itself: ``matched`` only collects candidates for the separate atomic
    retirement step, which rechecks age, external references and links.
    """
    from .common_incidents import schema,lifecycle_for_child,backup_matches
    summary={"status":"checked","checked":0,"outcomes":{},"truncated":False,
             "retirement_authorized":False}
    try:
        if not schema(c):return summary
        parents={}
        for ident in candidate_ids:
            link=c.execute("SELECT parent_id FROM rf_common_incident_children WHERE child_id=?",
                           (ident,)).fetchone()
            if link is None or link[0] in parents:continue
            if len(parents)>=limit:
                summary["truncated"]=True
                continue
            parents[link[0]]=ident
    except (ValueError,sqlite3.Error):
        summary["status"]="unavailable"
        return summary
    for parent,ident in parents.items():
        reason="evidence_unavailable"
        try:
            group=lifecycle_for_child(c,ident)
            if group and group["parent_id"]==parent and group["status"]!="unavailable":
                boundary=group["retention"]["recheck_not_before"]
                if boundary is None or now<boundary:
                    reason="minimum_age_or_terminal_unconfirmed"
                else:
                    spans=[c.execute("""SELECT first_at,last_at,ended_at FROM rf_incidents
                        WHERE incident_id=?""",(member["incident_id"],)).fetchone()
                           for member in group["members"]]
                    if any(span is None or any(type(t) is not int for t in span)
                           or not 0<=span[0]<=span[1]<=span[2] for span in spans):
                        reason="evidence_unavailable"
                    elif any(d<=max(last,end) and d+86400>first
                             for first,last,end in spans for d in retained_days):
                        reason="raw_evidence_present"
                    elif backup is None:
                        reason="verified_backup_required"
                    elif not backup_matches(c,backup,ident):
                        reason="cohort_backup_mismatch"
                    else:
                        reason="age_and_backup_matched"
                        if matched is not None:
                            matched.append((parent,[m["incident_id"] for m in group["members"]]))
        except (ValueError,sqlite3.Error):
            reason="evidence_unavailable"
        summary["checked"]+=1
        summary["outcomes"][reason]=summary["outcomes"].get(reason,0)+1
    return summary


class Retention:
    def __init__(self,store,backup_root,audit_path=None):
        if store.mode!="diagnostic":raise ValueError("diagnostic retention only")
        self.store=store;self.backup_root=Path(backup_root).resolve()
        self.audit_path=Path(audit_path) if audit_path else None

    def run(self,now,aggregate_backup_name=None,max_days=7,*,common_backup_name=None,retire_cl02=False):
        from .maintenance import verify
        if type(now) is not int or not 1<=max_days<=31:raise ValueError("invalid retention request")
        today=day_start(day_for(now))
        result={"raw_deleted":[],"raw_held":{},"aggregate_rows_deleted":{"5m":0,"1h":0},
                "incidents_deleted":0,"audit_deleted":0,"association_segments_deleted":0,"policy":"balanced-7-30-365-v1"}
        if self.store.pending_count():result["status"]="pending_writes";return result
        raw_days=[d for d in _days(self.store) if day_start(d)+86400<=today-7*86400]
        backup=None;verified_files=set()
        if raw_days and isinstance(aggregate_backup_name,str) and aggregate_backup_name.startswith("aggregate-") and Path(aggregate_backup_name).name==aggregate_backup_name:
            p=self.backup_root/aggregate_backup_name
            if p.is_dir() and not p.is_symlink() and p.resolve().parent==self.backup_root:
                m=verify(p)
                if m.get("mode")=="diagnostic" and m.get("include_aggregates") is True:
                    backup=p;verified_files=set(m['files'])
        # The separate core review must also work after all raw days are
        # retired. Use the latest protected daily core archive where possible;
        # verify it outside the writer lock and never authorize retirement.
        common_backup=backup
        from .common_incidents import schema
        with self.store.lock,self.store._db(self.store.root/"core.db") as c:
            try:
                aged_parent=(schema(c) and c.execute(
                    "SELECT 1 FROM rf_common_incidents WHERE radio_at<? LIMIT 1",
                    (now-365*86400,)).fetchone() is not None)
            except (ValueError,sqlite3.Error):
                aged_parent=False
            try:
                aged_cl02=(_has_tables(c,("cl02_comparison_receipts",)) and c.execute(
                    "SELECT 1 FROM cl02_comparison_receipts WHERE current_end<? AND captured_at<? LIMIT 1",
                    (now-365*86400,now-365*86400)).fetchone() is not None)
            except sqlite3.Error:
                aged_cl02=False
            try:
                has_rf_tables=_has_tables(c,("rf_raw_v1","rf_rollup_summary_v1"))
                aged_rf=(has_rf_tables and c.execute(
                    "SELECT 1 FROM rf_raw_v1 WHERE sample_at<? LIMIT 1",
                    (today-7*86400,)).fetchone() is not None)
            except sqlite3.Error:
                has_rf_tables=False
                aged_rf=False
        name=common_backup_name or aggregate_backup_name
        if (aged_parent or aged_cl02 or aged_rf) and isinstance(name,str) and name.startswith(("core-","aggregate-")) and Path(name).name==name:
            candidate=self.backup_root/name
            if candidate!=backup and candidate.is_dir() and not candidate.is_symlink() and candidate.resolve().parent==self.backup_root:
                try:
                    if verify(candidate).get("mode")=="diagnostic":common_backup=candidate
                except (ValueError,OSError,sqlite3.Error,TypeError):
                    # A bad review archive must not disturb existing raw
                    # retention checks; keep all parent holds intact.
                    pass
        with self.store.lock:
            if self.store.pending_count():result["status"]="pending_writes";return result
            ready=[]
            if backup:
                with self.store._db(self.store.root/"core.db") as c,readonly(backup/"core.db") as b:
                    for day in raw_days:
                        if len(ready)>=max_days:break
                        reason=raw_day_hold(self.store,c,b,backup,day,verified_files)
                        if reason:
                            if len(result["raw_held"])<31:result["raw_held"][day]=reason
                        else:ready.append(day)
                result["raw_deleted"]=self.store.prune_raw(now,ready,days=7)
            else:
                result["raw_held"]={d:"verified_aggregate_backup_required" for d in raw_days[:31]}
            # Never delete aggregate buckets before the corresponding raw day
            # is retired and its file is absent. This also prevents a later
            # aggregate rebuild resurrecting an expired bucket.
            with self.store._db(self.store.root/"core.db") as c:
                retired=[d for d, in c.execute("SELECT day FROM aggregate_manifest WHERE retired=1 ORDER BY day")
                         if not (self.store.root/f"radio_{d}.db").exists()]
            for label,days in (("5m",30),("1h",365)):
                by_month={}
                for day in retired:
                    start=day_start(day)
                    if start+86400<=today-days*86400:by_month.setdefault(day[:6],[]).append((start,start+86400))
                # Each month has at most 31 days; cap deletions per pass.
                remaining=max_days
                for month,ranges in by_month.items():
                    if remaining<=0:break
                    path=self.store.root/f"radio_{label}_{month}.db"
                    if not path.exists():continue
                    with self.store._db(path) as c:
                        c.execute("PRAGMA secure_delete=ON")
                        for start,end in ranges:
                            if remaining<=0:break
                            n=c.execute("DELETE FROM radio_aggregate WHERE bucket>=? AND bucket<?",(start,end)).rowcount
                            if n:
                                remaining-=1;result["aggregate_rows_deleted"][label]+=n
            # Closed incidents are retained >=365 days from their last
            # observation/end or review. Do not remove evidence while raw
            # partitions for the incident are still held.
            cutoff=now-365*86400
            retained_days=[day_start(d) for d in _days(self.store)]
            with self.store._db(self.store.root/"core.db") as c:
                # CL02 review is observational by default; retirement runs only
                # when explicitly authorized via retire_cl02=True.
                from .cluster_transition_archive import retention_review,retire_matched_receipts
                cl02_matched=[]
                try:
                    with (readonly(common_backup/"core.db") if common_backup else nullcontext(None)) as b:
                        result["cl02_receipt_review"]=retention_review(
                            c,b,now,max_days,cl02_matched if retire_cl02 else None)
                except (ValueError,sqlite3.Error,OSError):
                    cl02_matched=[]
                    result["cl02_receipt_review"]={"status":"unavailable","stored":None,
                        "capacity":None,"aged":None,"checked":0,"outcomes":{},
                        "truncated":False,"retirement_authorized":False}
                if retire_cl02:
                    c.execute("PRAGMA secure_delete=ON")
                    result["cl02_receipt_retirement"]=retire_matched_receipts(c,cl02_matched,now)
                c.execute("PRAGMA secure_delete=ON")
                if _has_tables(c,EVIDENCE_TABLES):
                    candidates=c.execute("""SELECT i.incident_id,i.radio_id,i.context,i.first_at,i.last_at,i.ended_at
                        FROM rf_incidents i WHERE i.ended_at IS NOT NULL AND i.last_at<? AND i.ended_at<?
                        AND NOT EXISTS(SELECT 1 FROM rf_incident_reviews r WHERE r.incident_id=i.incident_id AND r.at>=?)
                        ORDER BY i.ended_at LIMIT 500""",(cutoff,cutoff,cutoff)).fetchall()
                    eligible=[row for row in candidates
                              if not any(d<max(row[4],row[5])+1 and d+86400>row[3] for d in retained_days)]
                    # Review old parent cohorts once per pass, even when
                    # one of the member raw days is still held. The review
                    # itself never deletes; only the separate atomic step below.
                    matched=[]
                    try:
                        with (readonly(common_backup/"core.db") if common_backup else nullcontext(None)) as b:
                            result["common_parent_review"]=_common_retirement_reviews(
                                c,b,[row[0] for row in candidates],retained_days,now,max_days,matched)
                    except (ValueError,sqlite3.Error,OSError):
                        matched=[]
                        result["common_parent_review"]={"status":"unavailable","checked":0,
                            "outcomes":{},"truncated":False,"retirement_authorized":False}
                    referenced=_incident_reference_holds(c,{row[0] for row in eligible})
                    for ident,rid,ctx,first,last,ended in eligible:
                        if ident in referenced:continue
                        c.execute("DELETE FROM rf_incident_reviews WHERE incident_id=?",(ident,))
                        c.execute("DELETE FROM rf_incident_events WHERE incident_id=?",(ident,))
                        c.execute("DELETE FROM radio_quality_events WHERE radio_id=? AND context=? AND observed_at BETWEEN ? AND ?",(rid,ctx,first,last))
                        c.execute("DELETE FROM rf_incidents WHERE incident_id=?",(ident,))
                        result["incidents_deleted"]+=1
                    # Whole-cohort retirement: only parents whose complete
                    # ledger matched a verified backup after the minimum age.
                    retirement=_retire_common_parents(c,matched,cutoff,retained_days)
                    result["common_parent_retirement"]=retirement
                    result["incidents_deleted"]+=retirement["incidents_deleted"]
            if has_rf_tables:
                from .rf_store import RFStore
                if common_backup is not None:
                    with readonly(common_backup/"core.db") as rf_bak:
                        result["rf_cluster_retention"]=RFStore(self.store).retire_expired(now,backup_db=rf_bak)
                elif aged_rf:
                    result["rf_cluster_retention"]={"status":"verified_backup_required",
                        "raw_deleted":0,"rollup_5m_deleted":0,"rollup_1h_deleted":0,"held":{}}
        history=self.store.root/"association.db"
        if history.is_file():
            with self.store.lock,self.store._db(history) as c:
                c.execute("PRAGMA secure_delete=ON")
                cutoff_history=now-30*86400
                result["association_segments_deleted"]=c.execute("DELETE FROM association_segments WHERE rowid IN (SELECT rowid FROM association_segments WHERE last_at<? ORDER BY last_at LIMIT 50000)",(cutoff_history,)).rowcount
                c.execute("UPDATE association_segments SET first_at=? WHERE first_at<? AND last_at>=?",(cutoff_history,cutoff_history,cutoff_history))
        if self.audit_path and self.audit_path.is_file():
            c=sqlite3.connect(self.audit_path,timeout=2)
            try:
                c.execute("PRAGMA secure_delete=ON")
                with c:
                    result["audit_deleted"]=c.execute("DELETE FROM audit WHERE id IN (SELECT id FROM audit WHERE at<? ORDER BY id LIMIT 10000)",(cutoff,)).rowcount
                c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:c.close()
        result["status"]="ok"
        return result
