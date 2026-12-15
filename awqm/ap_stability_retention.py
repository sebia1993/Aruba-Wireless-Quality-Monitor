"""Independent AP retention. Never touch Radio, audit, or backup files."""

from collections import defaultdict
from hashlib import sha256
import json
import sqlite3
from uuid import uuid4

from .ap_stability_store import Transaction, digest, encode, _table
from .maintenance import verify
from .retention import readonly

DAY = 86400


_HOLD = (
    "(coalesce(json_extract(payload,'$.hold'),0) OR coalesce(json_extract(payload,'$.audit_hold'),0))"
)
_HISTORY = ("events", "observations", "notifications", "jobs", "coverage", "inspections", "incidents")


def _extend(protected, edges):
    """Retain complete recurrence/review components independent of row order."""
    pending = list(protected)
    while pending:
        key = pending.pop()
        for other in edges.get(key, ()):
            if other not in protected:
                protected.add(other)
                pending.append(other)


def _protection(db, history, detail, check_coverage):
    held, references, coverage = set(), set(), set()
    closed, edges = {}, defaultdict(set)
    for key, at, family, recovered, common, candidate, hold in db.execute(f"""
            SELECT key,at,json_extract(payload,'$.family'),json_extract(payload,'$.recovered_at'),
                   json_extract(payload,'$.common'),json_extract(payload,'$.common_candidate'),
                   {_HOLD} FROM ap_stability_incidents"""):
        for other in (family, candidate):
            if other and other != key:
                edges[key].add(other)
                edges[other].add(key)
        if not recovered or recovered < 0 or hold:
            held.add(key)
        else:
            closed[key] = recovered
        if at > history or at <= 0:
            references.add(key)
        if common:
            held.update((key, common))
    for incident, linked, at, state, ended, hold in db.execute(f"""
            SELECT incident,json_extract(payload,'$.linked'),at,state,
                   json_extract(payload,'$.closed_at'),{_HOLD} FROM ap_stability_inspections"""):
        keys = {incident, *json.loads(linked or "[]")} - {None, ""}
        if incident:
            for key in keys - {incident}:
                edges[key].add(incident)
                edges[incident].add(key)
        if not incident or state not in ("done", "exception") or not ended or hold:
            held.update(keys)
        else:
            for key in keys:
                if key not in closed:
                    held.add(key)
                closed[key] = max(ended, closed.get(key, 0))
        if not at or at > history:
            references.update(keys)
    for incident, last, family, source, previous in db.execute("""
            SELECT incident,json_extract(payload,'$.last_incident'),json_extract(payload,'$.family'),
                   json_extract(payload,'$.coverage_id'),json_extract(payload,'$.last_sample.coverage_id')
            FROM ap_stability_watermarks"""):
        references.update((incident, last, family))
        coverage.update((source, previous))
    # A single retained child can outlive an otherwise expired parent. Read
    # indexed bindings and flags, never materialize raw observations or jobs.
    for name in ("events", "observations", "jobs", "notifications", "evidence"):
        cutoff = detail if name == "evidence" else history
        for incident, hold in db.execute(
            f"""
                SELECT DISTINCT incident,{_HOLD} FROM {_table(name)}
                WHERE incident IS NOT NULL AND incident!='' AND
                      (at>? OR at<=0 OR {_HOLD})""",
            (cutoff,),
        ):
            (held if hold else references).add(incident)
    for table, states in (
        ("jobs", ("pending", "running", "held")),
        ("notifications", ("pending", "sending")),
    ):
        for state in states:
            held.update(
                r[0] for r in db.execute(f"SELECT incident FROM {_table(table)} WHERE state=?", (state,))
            )
    held.discard(None)
    held.discard("")
    _extend(held, edges)
    references.update(held)
    references.update(key for key, end in closed.items() if end > history)
    references.discard(None)
    references.discard("")
    _extend(references, edges)
    if (
        check_coverage
        and db.execute("SELECT 1 FROM ap_stability_coverage WHERE at<=? LIMIT 1", (history,)).fetchone()
    ):
        for name in ("events", "observations"):
            for incident, at, source, hold in db.execute(
                f"""
                    SELECT child.incident,child.at,c.key,{_HOLD.replace("payload", "child.payload")}
                    FROM {_table(name)} AS child JOIN ap_stability_coverage AS c
                    ON c.key=json_extract(child.payload,'$.coverage_id') WHERE c.at<=?""",
                (history,),
            ):
                if (
                    not at
                    or at > history
                    or hold
                    or incident
                    and (incident in references or incident not in closed)
                ):
                    coverage.add(source)
    return held, references, coverage, closed


def _plan(tx, now, policy, *, pending=None):
    """Yield only keys and times. During deletion, re-check one fixed batch."""
    if not tx.db:
        return
    history = max(0, now - policy["history_days"] * DAY)
    detail = max(0, now - policy["evidence_days"] * DAY)
    held, references, sources, closed = _protection(tx.db, history, detail, pending is None)

    def rows():
        if pending is not None:
            for name, key, planned_at in pending:
                row = tx.get(name, key)
                if row and row["at"] == planned_at:
                    yield (
                        name,
                        key,
                        row["at"],
                        row.get("incident"),
                        row.get("hold") or row.get("audit_hold"),
                    )
            return
        for name in ("evidence", *_HISTORY):
            cutoff = detail if name == "evidence" else history
            # Drop descendants before the family root even if the service exits mid-run.
            order = "json_extract(payload,'$.family')=key,at,key" if name == "incidents" else "at,key"
            for key, at, incident, hold in tx.db.execute(
                f"""
                    SELECT key,at,incident,{_HOLD} FROM {_table(name)}
                    WHERE at<=? ORDER BY {order}""",
                (cutoff,),
            ):
                yield name, key, at, incident, hold

    for name, key, at, incident, hold in rows():
        if name == "incidents":
            incident = key
        if name == "evidence":
            protected = not incident or incident not in closed or incident in held
        elif name == "coverage":
            protected = key in sources
        elif incident:
            protected = incident not in closed or incident in references
        else:
            protected = name in ("inspections", "jobs", "notifications")
        yield (name, key, at), bool(at <= 0 or hold or protected)


def preview(tx, now, policy):
    candidates = protected = 0
    oldest = None
    fingerprint = sha256()
    for record, keep in _plan(tx, now, policy):
        if keep:
            protected += 1
        else:
            candidates += 1
            oldest = record[2] if oldest is None else min(oldest, record[2])
            fingerprint.update(encode(record).encode())
    size = growth = 0
    if tx.db:
        for name in (
            "evidence",
            "events",
            "observations",
            "incidents",
            "inspections",
            "coverage",
            "watermarks",
            "jobs",
            "notifications",
        ):
            a, b = tx.db.execute(
                f"""SELECT sum(length(cast(payload as blob))),
                sum(CASE WHEN at>? THEN length(cast(payload as blob)) ELSE 0 END) FROM {_table(name)}""",
                (now - DAY,),
            ).fetchone()
            size += a or 0
            growth += b or 0
    return dict(
        candidates=candidates,
        protected=protected,
        bytes=size,
        growth=growth,
        oldest=oldest,
        token=digest([policy, protected, fingerprint.hexdigest()]),
    )


def _expired(job):
    # Only the exact marker derived from the backed-up receipt is admissible
    # after an earlier batch or an interrupted run. No other edits are ignored.
    if job.get("evidence_expired"):
        return job
    return dict(job, evidence_expired=True, expiry_source=digest(job))


def _unreferenced(db, batch):
    # Child rows precede their parents. Check the live graph after child
    # deletions too, since a replay can add *old* rows outside our snapshot.
    sources = None
    for name, key, _ in batch:
        if name == "coverage":
            if sources is None:
                targets = encode([item for table, item, _ in batch if table == "coverage"])
                sources = set()
                for child in ("observations", "events"):
                    sources.update(
                        r[0]
                        for r in db.execute(
                            f"""
                        SELECT DISTINCT json_extract(payload,'$.coverage_id')
                        FROM {_table(child)} WHERE json_extract(payload,'$.coverage_id')
                        IN (SELECT value FROM json_each(?))""",
                            (targets,),
                        )
                    )
            if key in sources:
                continue
        if name == "incidents" and any(
            db.execute(f"SELECT 1 FROM {_table(child)} WHERE incident=? LIMIT 1", (key,)).fetchone()
            for child in ("events", "observations", "notifications", "jobs", "inspections", "evidence")
        ):
            continue
        yield name, key


def cleanup(stability, now, *, batch_size=200, after_batch=None, refresh=False):
    with stability.read() as tx:
        policy = tx.settings()
        if not (policy["enabled"] and policy["retention"]):
            return dict(state="disabled", deleted=0)
        receipt = tx.db.execute("SELECT value FROM metadata WHERE key='ap_stability_backup'").fetchone()
        expected, protected = [], 0
        for record, keep in _plan(tx, now, policy):
            if keep:
                protected += 1
            else:
                expected.append(record)
    key = uuid4().hex
    run = dict(
        at=now,
        state="running",
        deleted=0,
        protected=protected,
        expected=len(expected),
        version=policy["version"],
        failed=0,
    )
    with stability.write() as tx:
        for old in tx.rows("retention_runs", state="running"):
            tx.put("retention_runs", old["key"], dict(old, state="interrupted"))
        tx.put("retention_runs", key, run)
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
                if tx.settings() != policy:
                    run["state"] = "policy_changed"
                else:
                    tx.db.execute(
                        "UPDATE metadata SET value=? WHERE key='ap_stability_backup'", (encode(backup),)
                    )
        run["backup"] = backup["sha256"]
        for offset in range(0, len(expected), batch_size):
            if run["state"] != "running":
                break
            if verify(path)["sha256"]["core.db"] != backup["sha256"]:
                raise ValueError("backup changed")
            pending = expected[offset : offset + batch_size]
            with readonly(path / "core.db") as saved, stability.write() as tx:
                if tx.settings() != policy:
                    run["state"] = "policy_changed"
                    break
                batch = [record for record, keep in _plan(tx, now, policy, pending=pending) if not keep]
                deleted = 0
                for name, item in _unreferenced(tx.db, batch):
                    row = tx.get(name, item)
                    original = Transaction(saved).get(name, item)
                    if original != row and not (
                        name == "jobs" and original and _expired(original) == row
                    ):
                        raise ValueError("backup behind")
                    tx.db.execute(f"DELETE FROM {_table(name)} WHERE key=?", (item,))
                    deleted += 1
                    if name == "evidence":
                        job = tx.get("jobs", row.get("job") or item)
                        if job:
                            tx.put("jobs", job["key"], _expired(job))
                run["protected"] += len(pending) - deleted
                tx.put("retention_runs", key, dict(run, deleted=run["deleted"] + deleted))
            run["deleted"] += deleted
            if after_batch:
                after_batch()
        if run["state"] == "running":
            run["state"] = "completed" if run["deleted"] == run["expected"] else "protected"
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error, RuntimeError):
        run.update(state="backup_or_storage_hold", failed=run["expected"] - run["deleted"])
    with stability.write() as tx:
        tx.put("retention_runs", key, run)
    return run
