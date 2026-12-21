"""Reconcile complete trusted show-switches rosters, independently of LC clusters."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Roster:
    kind: str
    source: str
    members: frozenset[str]


def resolve(previous, observations, registered):
    """Return stable area ID -> registered MDs, preserving ambiguous assignments.

    Observations must already pass capture/identity/freshness checks. The prior
    assignment is conservative authority when only fallback WLC evidence exists.
    """
    by_kind = {"mm": {}, "wlc": {}}
    blocked = set()
    for item in observations:
        if item.kind not in by_kind or not item.source or not item.members:
            continue
        key = (item.kind, item.source)
        group = item.members & registered
        if not group:
            continue
        if item.source in by_kind[item.kind] and by_kind[item.kind][item.source] != group:
            blocked.add(key)
        by_kind[item.kind][item.source] = group

    old = {key: members & registered for key, members in previous.items()
           if members & registered}
    support = dict(old)
    mm_members = frozenset().union(*by_kind["mm"].values())
    for kind, candidates in by_kind.items():
        for source, members in sorted(candidates.items()):
            if (kind, source) in blocked:
                continue
            if any(members & peer and members != peer
                   for peer in candidates.values()):
                continue
            if kind == "wlc" and (members & mm_members or source not in members
                                  or any(members & prior for prior in old.values())):
                continue
            matches = [key for key, prior in old.items() if prior & members]
            # A split/merge or identifier reassignment is not distinguishable
            # from a divergent peer report; never guess.
            if len(matches) > 1:
                continue
            if matches and any(peer & old[matches[0]] and peer != members
                               for peer in candidates.values()):
                continue
            area = matches[0] if matches else source
            if area in support and not support[area] & members:
                continue
            if any(key != area and prior & members for key, prior in support.items()):
                continue
            support[area] = members
    return support


def read_assignments(db, registered):
    """Read only extant slot/host identities; old databases remain read-only here."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='management_area_members'").fetchone():
        return {}
    result = {}
    for area, slot, host in db.execute("SELECT area, slot, host FROM management_area_members"):
        if registered.get(slot) == host:
            result.setdefault(area, set()).add(slot)
    return {area: frozenset(members) for area, members in result.items()}


def write_assignments(db, areas, registered):
    """Replace only automatic assignments, in one transaction; never touch manual rows."""
    rows = []
    seen = set()
    for area, members in areas.items():
        if not isinstance(area, str) or not area:
            raise ValueError("invalid management area")
        for slot in members:
            if slot not in registered or slot in seen:
                raise ValueError("unregistered or duplicate management area member")
            seen.add(slot)
            rows.append((area, slot, registered[slot]))
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    db.execute("""CREATE TABLE IF NOT EXISTS management_area_members (
        area TEXT NOT NULL, slot TEXT PRIMARY KEY, host TEXT NOT NULL)""")
    db.execute("DELETE FROM management_area_members")
    db.executemany("INSERT INTO management_area_members(area, slot, host) VALUES (?, ?, ?)", rows)


def add_windows(db, area, members, registered, lo, hi):
    """Persist an already proven half-open continuity interval, merging only overlaps."""
    if not db.in_transaction:
        raise ValueError("management history requires a transaction")
    if not 0 <= lo < hi:
        return
    db.execute("""CREATE TABLE IF NOT EXISTS management_area_windows(
        area TEXT NOT NULL, slot TEXT NOT NULL, host TEXT NOT NULL,
        lo INTEGER NOT NULL, hi INTEGER NOT NULL, PRIMARY KEY(area,slot,host,lo))""")
    # This is a new inference ledger, not operational history or user settings.
    db.execute("DELETE FROM management_area_windows WHERE hi < ?", (lo - 30*86400,))
    for slot in members:
        host = registered[slot]
        bounds = db.execute("""SELECT MIN(lo),MAX(hi) FROM management_area_windows
            WHERE area=? AND slot=? AND host=? AND hi>=? AND lo<=?""",
            (area, slot, host, lo, hi)).fetchone()
        if bounds[0] is not None:
            db.execute("""DELETE FROM management_area_windows
                WHERE area=? AND slot=? AND host=? AND hi>=? AND lo<=?""",
                (area, slot, host, lo, hi))
        db.execute("INSERT INTO management_area_windows VALUES (?,?,?,?,?)",
                   (area, slot, host, min(bounds[0], lo) if bounds[0] is not None else lo,
                    max(bounds[1], hi) if bounds[1] is not None else hi))


def read_windows(db, area, slots, registered, now):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='management_area_windows'").fetchone():
        return ()
    return tuple((slot, lo, min(hi, now + 1)) for slot, host, lo, hi in db.execute(
        "SELECT slot,host,lo,hi FROM management_area_windows WHERE area=? AND lo<=? AND hi>=? ORDER BY slot,lo",
        (area, now, now - 30*86400)) if slot in slots and registered.get(slot) == host)


def save_overview_manager(db, *, area, slot, identity, members, observed_at, valid_until):
    """Record only a confirmed presentation relation in the existing write transaction."""
    import json
    if not db.in_transaction:
        raise ValueError("manager relation requires an assignment transaction")
    db.execute("""CREATE TABLE IF NOT EXISTS management_overview_managers (
        slot TEXT PRIMARY KEY, area TEXT NOT NULL, identity TEXT NOT NULL,
        members TEXT NOT NULL, observed_at REAL NOT NULL, valid_until REAL NOT NULL)""")
    db.execute("""INSERT INTO management_overview_managers VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(slot) DO UPDATE SET area=excluded.area, identity=excluded.identity,
        members=excluded.members, observed_at=excluded.observed_at, valid_until=excluded.valid_until
        WHERE excluded.identity <> management_overview_managers.identity
           OR excluded.observed_at > management_overview_managers.observed_at""",
               (slot, area, identity, json.dumps(sorted(members.items())), observed_at, valid_until))


def read_overview_managers(db, identities, assignments):
    import json
    from math import isfinite
    if not db.execute("""SELECT 1 FROM sqlite_master WHERE type='table' AND name='management_overview_managers'""").fetchone():
        return ()
    records = []
    for slot,area,identity,members,at,until in db.execute("""SELECT slot,area,identity,members,observed_at,valid_until
                        FROM management_overview_managers ORDER BY slot"""):
        if (identities.get(slot) != ("mm",identity)
                or type(at) not in (int,float) or type(until) not in (int,float)
                or not isfinite(at) or not isfinite(until) or not 0 < at < until
                or not isinstance(members,str) or len(members)>32768):
            continue
        try:
            expected=sorted((m,identities[m][1]) for m in assignments.get(area,()) if identities[m][0]=="wlc")
            stored=[tuple(row) for row in json.loads(members)]
        except (ValueError,TypeError,KeyError):
            continue
        if expected and stored==expected:
            records.append((slot,area,identity,at,until))
    return tuple(records)


def overview_evidence_state(proofs):
    listed,omitted=set(),set()
    for proof in proofs:
        for slot,state in proof.get("wlc_states",{}).items():
            (omitted if state=="omitted" else listed).add(slot)
    if listed & omitted:
        return "conflict"
    return "confirmed" if any(proof["current"] for proof in proofs) else "last_confirmed"


def project_overview_groups(groups, controllers, *, now=None):
    """Expose only controller scope already allowed by the finished Desktop response."""
    from time import time
    now=time() if now is None else now
    managers={row["id"]:row for row in controllers if row.get("device_role")=="mm"}
    wlcs={row["id"] for row in controllers if row.get("device_role")=="wlc"}
    output=[]
    for group in groups:
        visible_wlcs=sorted(wlcs.intersection(group["wlc_ids"]))
        if not visible_wlcs:
            continue
        visible_managers=managers.keys() & group["manager_ids"]
        proofs=[]
        for proof in group["manager_proofs"]:
            if proof["id"] not in visible_managers:
                continue
            row=managers[proof["id"]]
            observed = proof.get("observed_at")
            # A live collector publishes its witness in the same status batch.
            # It must match the exact receipt, including during a failed write
            # or the small race before the resident Profiles cache is cleared.
            if "mm_live_area_at" in row and (row["mm_live_area_at"] != observed
                    or row.get("ssh_connection",{}).get("status") != "connected"):
                observed = None
            exposed={"id":proof["id"],"confirmed_at":proof["confirmed_at"],
                     "current":proof["current"] and observed is not None,
                     "observed_at":observed,"wlc_states":{
                         slot:state for slot,state in proof.get("wlc_states",{}).items()
                         if observed is not None and slot in visible_wlcs}}
            switches=(row.get("mm_details") or {}).get("show switches",{})
            own=switches.get("self_status") or {}
            at,until=exposed["observed_at"],own.get("valid_until")
            if (exposed["current"] and switches.get("observed_at")==at
                    and row.get("ssh_connection",{}).get("status")=="connected"
                    and type(at) in (int,float) and type(until) in (int,float)
                    and at<=now<until and own.get("role") in ("conductor","standby")):
                exposed.update(role=own["role"],role_valid_until=until)
            proofs.append(exposed)
        output.append({"id":group["id"],"wlc_ids":visible_wlcs,"manager_ids":sorted(visible_managers),
                       "manager_proofs":proofs,"confirmed_at":max((p["confirmed_at"] for p in proofs),default=None),
                       "state":overview_evidence_state(proofs)})
    return output
