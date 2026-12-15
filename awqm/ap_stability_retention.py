"""Independent AP retention. Never touch Radio, audit, or backup files."""
from collections import defaultdict
import json
import sqlite3
from uuid import uuid4

from .ap_stability_store import Transaction, digest, encode, _table
from .maintenance import verify
from .retention import readonly

DAY = 86400


def _plan(tx, now, policy):
    """Ordered leaves before parents. Rebuild the protection set for every batch."""
    history = now - policy["history_days"] * DAY
    detail = now - policy["evidence_days"] * DAY
    incidents = {r["key"]: r for r in tx.rows("incidents")}
    held, references = set(), set()
    closed = {}
    families = defaultdict(set)
    work = tx.rows("inspections")
    for key, row in incidents.items():
        if row.get("family"):
            families[row["family"]].add(key)
        if not row.get("recovered_at") or row.get("hold") or row.get("audit_hold"):
            held.add(key)
        else:
            closed[key] = row["recovered_at"]
        if row.get("common"):
            held.update((key, row["common"]))
    for row in work:
        linked = {row.get("incident"), *(row.get("linked") or [])} - {"", None}
        if row["state"] not in ("done","exception") or not row.get("closed_at") or row.get("hold"):
            held.update(linked)
        else:
            for key in linked:
                closed[key] = max(closed.get(key,0), row["closed_at"])
    for row in tx.rows("watermarks"):
        references.update((row.get("incident"), row.get("last_incident")))
    for row in tx.rows("jobs"):
        if row["state"] in ("pending","running","held"):
            held.add(row.get("incident"))
    for row in tx.rows("notifications", state="pending"):
        held.add(row.get("incident"))
    for keys in families.values():
        if held.intersection(keys):
            held.update(keys)
        if len(keys)>1 and any(closed.get(k,now)>history for k in keys):
            references.update(keys)

    candidates = []
    protected = 0
    for row in tx.rows("evidence"):
        incident = row.get("incident")
        if (not incident or incident not in incidents or incident in held or
                row.get("hold") or row.get("audit_hold") or not row.get("at") or row["at"]>detail):
            if row["at"]<=detail:
                protected += 1
            references.add(incident)
        else:
            candidates.append(("evidence",row))
    for row in work:
        linked = {row.get("incident"), *(row.get("linked") or [])} - {"",None}
        if not linked or any(k not in incidents or k in held or k in references or closed.get(k,now)>history for k in linked):
            references.update(linked)
    for name in ("events","observations","notifications","jobs","coverage","inspections","incidents"):
        rows = work if name=="inspections" else tx.rows(name,until=history)
        for row in rows:
            incident = row["key"] if name=="incidents" else row.get("incident")
            if row["at"]>history:
                continue
            if (not row.get("at") or row.get("hold") or row.get("audit_hold") or
                    (incident and (incident in held or incident in references or incident not in incidents
                                   or closed.get(incident,now)>history)) or
                    (not incident and name in ("inspections","jobs","notifications"))):
                protected += 1
                continue
            candidates.append((name,row))
    return candidates, protected


def preview(tx, now, policy):
    records, protected = _plan(tx,now,policy)
    size = growth = 0
    if tx.db:
        for name in ("evidence","events","observations","incidents","inspections","coverage","watermarks","jobs","notifications"):
            a,b = tx.db.execute(f"""SELECT sum(length(cast(payload as blob))),
                sum(CASE WHEN at>? THEN length(cast(payload as blob)) ELSE 0 END) FROM {_table(name)}""",
                (now-DAY,)).fetchone()
            size += a or 0
            growth += b or 0
    return dict(candidates=len(records), protected=protected, bytes=size, growth=growth,
                oldest=min((r["at"] for _,r in records),default=None),
                token=digest([policy,protected,[(name,row["key"],row["at"]) for name,row in records]]))


def cleanup(stability, now, *, batch_size=200, after_batch=None, refresh=False):
    with stability.read() as tx:
        policy = tx.settings()
        if not (policy["enabled"] and policy["retention"]):
            return dict(state="disabled",deleted=0)
        receipt = tx.db.execute("SELECT value FROM metadata WHERE key='ap_stability_backup'").fetchone()
        expected, protected = _plan(tx,now,policy)
    key = uuid4().hex
    run = dict(at=now,state="running",deleted=0,protected=protected,expected=len(expected),
               version=policy["version"],failed=0)
    with stability.write() as tx:
        for old in tx.rows("retention_runs",state="running"):
            tx.put("retention_runs",old["key"],dict(old,state="interrupted"))
        tx.put("retention_runs",key,run)
    try:
        if not receipt:
            raise ValueError("backup absent")
        backup = json.loads(receipt[0])
        path = stability.backup_path(backup["name"])
        if verify(path)["sha256"]["core.db"] != backup["sha256"]:
            raise ValueError("backup changed")
        if refresh and expected:
            backup = stability.backup()
            path = stability.backup_path(backup["name"])
            with stability.write() as tx:
                if tx.settings()!=policy:
                    run["state"]="policy_changed"
                else:
                    tx.db.execute("UPDATE metadata SET value=? WHERE key='ap_stability_backup'",(encode(backup),))
        run["backup"] = backup["sha256"]
        allowed = {(name,row["key"]) for name,row in expected}
        while allowed and run["state"]=="running":
            if verify(path)["sha256"]["core.db"] != backup["sha256"]:
                raise ValueError("backup changed")
            with readonly(path/"core.db") as saved, stability.write() as tx:
                if tx.settings()!=policy:
                    run["state"]="policy_changed"
                    break
                current, run["protected"] = _plan(tx, now, policy)
                batch = [(name,r) for name,r in current if (name,r["key"]) in allowed][:batch_size]
                if not batch:
                    run["state"]="protected"
                    break
                for name,row in batch:
                    if Transaction(saved).get(name,row["key"])!=row:
                        raise ValueError("backup behind")
                    tx.db.execute(f"DELETE FROM {_table(name)} WHERE key=?", (row["key"],))
                    if name=="evidence":
                        job = tx.get("jobs",row.get("job") or row["key"])
                        if job:
                            tx.put("jobs",job["key"],dict(job,evidence_expired=True))
                    allowed.discard((name,row["key"]))
                tx.put("retention_runs",key,dict(run,deleted=run["deleted"]+len(batch)))
            run["deleted"] += len(batch)
            if after_batch:
                after_batch()
        if run["state"]=="running":
            run["state"]="completed"
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error, RuntimeError):
        run.update(state="backup_or_storage_hold",failed=run["expected"]-run["deleted"])
    with stability.write() as tx:
        tx.put("retention_runs",key,run)
    return run
