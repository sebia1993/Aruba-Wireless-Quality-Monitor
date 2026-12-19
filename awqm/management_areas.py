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
