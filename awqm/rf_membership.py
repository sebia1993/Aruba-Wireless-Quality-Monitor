"""RF-only group discovery and point-in-time identity. No device commands."""
from dataclasses import dataclass
import ipaddress
import sqlite3
import uuid

from .cluster import MEMBERSHIP, MEMBERSHIP_MAX_AGE, PEER_ALIGNMENT


@dataclass(frozen=True)
class Evidence:
    members: tuple
    at: int
    unregistered: int


@dataclass(frozen=True)
class Discovery:
    groups: tuple
    conflicting: frozenset
    unconfirmed: frozenset


def _addr(value):
    return str(ipaddress.ip_address(value))


def discover(targets, frames, now, aliases=None):
    """Targets/frames are keyed by a controller instance, not a reusable slot."""
    addresses = {}
    for controller, addr in targets.items():
        addresses.setdefault(_addr(addr), set()).add(controller)
    for controller, addr in (aliases or {}).items():
        if controller not in targets:
            raise ValueError("alias is not registered")
        addresses.setdefault(_addr(addr), set()).add(controller)
    conflict = set().union(*(s for s in addresses.values() if len(s)>1))
    known, at, foreign, down = {}, {}, {}, {}
    for controller in targets:
        reading = (frames.get(controller) or {}).get("readings", {}).get(MEMBERSHIP)
        if reading is None or reading.status != "success" or not 0 <= now-reading.observed_at <= MEMBERSHIP_MAX_AGE:
            continue
        selfs = [x for x in reading.data if x["type"] == "self"]
        if (len(selfs) != 1 or selfs[0]["state"] != "CONNECTED" or
                addresses.get(_addr(selfs[0]["address"])) != {controller}):
            conflict.add(controller)
            continue
        peers, missing, disconnected = {controller}, set(), set()
        for item in reading.data:
            if item["type"] != "peer":
                continue
            address = _addr(item["address"])
            matches = addresses.get(address, set())
            if len(matches)>1 or controller in matches:
                conflict.add(controller)
            elif item["state"] == "CONNECTED":
                if matches:
                    peers.update(matches)
                else:
                    missing.add(address)
            else:
                disconnected.update(matches)
        known[controller] = frozenset(peers)
        at[controller] = reading.observed_at
        foreign[controller] = missing
        down[controller] = frozenset(disconnected)
    candidates = set()
    for controller, members in known.items():
        aligned = {p for p in members if p in at and abs(at[p]-at[controller])<=PEER_ALIGNMENT}
        for peer in aligned - {controller}:
            if known[peer] != members:
                # Do not contaminate an independently confirmed peer group
                # merely because a different controller reports it one-way.
                if controller in known[peer] or controller in down[peer]:
                    conflict.update((controller, peer))
                else:
                    conflict.add(controller)
        if len(members)>=2 and members <= at.keys() and all(known[p]==members for p in members):
            timestamps = [at[p] for p in members]
            if max(timestamps)-min(timestamps)<=PEER_ALIGNMENT:
                candidates.add(members)
    groups = tuple(Evidence(tuple(sorted(g)), max(at[p] for p in g),
                            len(set().union(*(foreign[p] for p in g))))
                   for g in sorted(candidates,key=lambda x:tuple(sorted(x))) if not g & conflict)
    assigned = set().union(*(set(g.members) for g in groups))
    return Discovery(groups, frozenset(conflict), frozenset(set(targets)-assigned-conflict))


def diagnose_discovery(targets, frames, now, aliases=None):
    """Return Discovery plus per-controller non-secret diagnostic reasons."""
    addresses = {}
    for controller, addr in targets.items():
        addresses.setdefault(_addr(addr), set()).add(controller)
    for controller, addr in (aliases or {}).items():
        if controller not in targets:
            raise ValueError("alias is not registered")
        addresses.setdefault(_addr(addr), set()).add(controller)
    duplicate_addr = set().union(*(s for s in addresses.values() if len(s) > 1))
    conflict = set(duplicate_addr)
    known, at, foreign, down = {}, {}, {}, {}
    reasons = {}
    observed = {}
    unreg_counts = {}
    for controller in duplicate_addr:
        reasons[controller] = "duplicate_address_alias"
    for controller in targets:
        reading = (frames.get(controller) or {}).get("readings", {}).get(MEMBERSHIP)
        if reading is None:
            reasons.setdefault(controller, "membership_missing")
            continue
        observed[controller] = getattr(reading, "observed_at", None)
        if reading.status != "success":
            reasons.setdefault(controller, f"membership_{reading.status}")
            continue
        if not 0 <= now - reading.observed_at <= MEMBERSHIP_MAX_AGE:
            reasons.setdefault(controller, "membership_stale")
            continue
        selfs = [x for x in reading.data if x["type"] == "self"]
        if len(selfs) != 1 or selfs[0]["state"] != "CONNECTED":
            conflict.add(controller)
            reasons[controller] = "self_not_connected"
            continue
        if addresses.get(_addr(selfs[0]["address"])) != {controller}:
            conflict.add(controller)
            reasons[controller] = "self_address_mismatch"
            continue
        peers, missing, disconnected = {controller}, set(), set()
        for item in reading.data:
            if item["type"] != "peer":
                continue
            address = _addr(item["address"])
            matches = addresses.get(address, set())
            if len(matches) > 1 or controller in matches:
                conflict.add(controller)
                reasons[controller] = "peer_address_conflict"
            elif item["state"] == "CONNECTED":
                if matches:
                    peers.update(matches)
                else:
                    missing.add(address)
            else:
                disconnected.update(matches)
        known[controller] = frozenset(peers)
        at[controller] = reading.observed_at
        foreign[controller] = missing
        down[controller] = frozenset(disconnected)
        unreg_counts[controller] = len(missing)
    candidates = set()
    for controller, members in known.items():
        aligned = {p for p in members if p in at and abs(at[p] - at[controller]) <= PEER_ALIGNMENT}
        for peer in aligned - {controller}:
            if known[peer] != members:
                if controller in known[peer] or controller in down[peer]:
                    conflict.update((controller, peer))
                    reasons[controller] = "peer_disagreement"
                    reasons[peer] = "peer_disagreement"
                else:
                    conflict.add(controller)
                    reasons[controller] = "one_way_peer"
        if len(members) >= 2 and members <= at.keys() and all(known[p] == members for p in members):
            timestamps = [at[p] for p in members]
            if max(timestamps) - min(timestamps) <= PEER_ALIGNMENT:
                candidates.add(members)
            else:
                reasons.setdefault(controller, "time_unaligned")
        elif len(members) < 2:
            reasons.setdefault(controller, "single_report_only")
        elif not members <= at.keys():
            reasons.setdefault(controller, "peer_unresponsive")
        else:
            reasons.setdefault(controller, "peer_unconfirmed")
    groups = tuple(Evidence(tuple(sorted(g)), max(at[p] for p in g),
                            len(set().union(*(foreign[p] for p in g))))
                   for g in sorted(candidates, key=lambda x: tuple(sorted(x))) if not g & conflict)
    assigned = set().union(*(set(g.members) for g in groups))
    details = {}
    for controller in targets:
        if controller in assigned:
            state, reason = "confirmed", "ok"
        elif controller in conflict:
            state, reason = "conflicting", reasons.get(controller, "peer_disagreement")
        else:
            state, reason = "unconfirmed", reasons.get(controller, "membership_unconfirmed")
        details[controller] = {
            "state": state,
            "reason": reason,
            "unregistered_peers": unreg_counts.get(controller, 0),
            "observed_at": observed.get(controller),
        }
    return Discovery(groups, frozenset(conflict), frozenset(set(targets) - assigned - conflict)), details


class Ledger:
    """Transactionally store confirmed epochs in the owning store's SQLite file.

    Caller supplies an independent connection for each local/service store.
    Unconfirmed and conflicting observations never rewrite confirmed history.
    """
    def __init__(self,db:sqlite3.Connection,*,initialize=True):
        self.db=db
        if not initialize:
            return
        ddl="""
        CREATE TABLE IF NOT EXISTS rf_group_v1(
            id TEXT PRIMARY KEY, label TEXT NOT NULL, last_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS rf_membership_v1(
            controller TEXT NOT NULL, group_id TEXT NOT NULL REFERENCES rf_group_v1(id),
            start_at INTEGER NOT NULL, end_at INTEGER,
            PRIMARY KEY(controller,start_at),
            CHECK (end_at IS NULL OR end_at>start_at)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS rf_one_current_v1 ON rf_membership_v1(controller)
            WHERE end_at IS NULL;
        CREATE INDEX IF NOT EXISTS rf_group_members_v1 ON rf_membership_v1(group_id,end_at);
        """
        for statement in ddl.split(";"):
            if statement.strip():
                self.db.execute(statement)

    def at(self, controller, stamp):
        matches=self.db.execute("""
            SELECT group_id FROM rf_membership_v1
            WHERE controller=? AND start_at<=? AND (end_at IS NULL OR end_at>?)
            LIMIT 2
        """,(controller,stamp,stamp)).fetchall()
        return matches[0][0] if len(matches)==1 else None

    def reconcile(self, evidence, labels=None, *, departed=()):
        """Apply unambiguous groups. Missing peers are not evidence of departure.

        departed must contain positively retired *instances*, not timed-out slots.
        Return the assigned groups and those withheld due to ambiguous continuity.
        """
        evidence=tuple(evidence)
        sets=[set(g.members) for g in evidence]
        if any(len(s)<2 for s in sets) or sum(map(len,sets))!=len(set().union(*sets)):
            raise ValueError("expected disjoint confirmed groups")
        labels=labels or {}
        departed=set(departed)
        assigned,held={},[]
        self.db.execute("SAVEPOINT rf_reconcile")
        try:
            current={}
            for inst,gid,start in self.db.execute(
                    "SELECT controller,group_id,start_at FROM rf_membership_v1 WHERE end_at IS NULL"):
                current.setdefault(gid,{})[inst]=start
            overlaps=[{gid for gid,m in current.items() if s & m.keys()} for s in sets]
            for ix,(g,members,old) in enumerate(zip(evidence,sets,overlaps)):
                if (members & departed or len(old)>1 or
                        any(old & others for j,others in enumerate(overlaps) if ix!=j)):
                    held.append(g.members)
                    continue
                gid=next(iter(old), None)
                prior=current.get(gid,{})
                if gid:
                    last=self.db.execute("SELECT last_at FROM rf_group_v1 WHERE id=?",(gid,)).fetchone()[0]
                    if g.at<last or (g.at==last and set(prior)!=members) or (set(prior)-members)-departed:
                        held.append(g.members)
                        continue
                else:
                    gid=str(uuid.uuid4())
                    label=labels.get(frozenset(members))
                    self.db.execute("INSERT INTO rf_group_v1 VALUES(?,?,?)",
                                    (gid,label or f"RF 그룹 {gid[:8]}",g.at))
                for inst in prior.keys()-members:
                    self.db.execute("UPDATE rf_membership_v1 SET end_at=? WHERE controller=? AND end_at IS NULL",
                                    (g.at,inst))
                for inst in members-prior.keys():
                    # This also prevents a delayed frame from overlapping closed history.
                    prior_end=self.db.execute("SELECT MAX(end_at) FROM rf_membership_v1 WHERE controller=?",
                                              (inst,)).fetchone()[0]
                    if prior_end is not None and g.at<prior_end:
                        raise ValueError("out-of-order membership")
                    self.db.execute("INSERT INTO rf_membership_v1 VALUES(?,?,?,NULL)",(inst,gid,g.at))
                name=labels.get(frozenset(members))
                self.db.execute("UPDATE rf_group_v1 SET label=COALESCE(?,label),last_at=? WHERE id=?",
                                (name,g.at,gid))
                assigned[g.members]=gid
        except BaseException:
            self.db.execute("ROLLBACK TO rf_reconcile")
            raise
        finally:
            self.db.execute("RELEASE rf_reconcile")
        return assigned,tuple(held)
