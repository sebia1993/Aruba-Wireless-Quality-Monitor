"""AP connection evidence from existing, authenticated Desktop inventory receipts.

Only the coordinator mutates the tracker. A publication carries the same immutable
snapshot to counts, AP filtering and detail. Never restore a running baseline from
disk. The existing core.db ledger keeps only observed edges, with no AP name,
wired address, controller address, credentials or capture content.
"""
from collections import defaultdict
from dataclasses import dataclass, replace
import re

from .ap_stability import _UP, _DOWN
from .ap_stability_store import digest
from .desktop_client_cohort import DesktopInventoryIdentity
from .service_ap_scope import is_wips_model

DAY = 86400
_SCOPE = "desktop:regular:v1"  # not a configurable legacy scope
_SKEW = 30


@dataclass(frozen=True)
class _Source:
    identity: DesktopInventoryIdentity
    binding: str
    deadline: int


@dataclass(frozen=True)
class _AP:
    uid: str
    reports: dict
    owner: str
    state: str
    at: int
    until: int
    since: int
    onset: int | None = None


def _name(name, ref):
    if (isinstance(name, str) and name.isprintable() and 0 < len(name) <= 128
            and not re.fullmatch(r"[0-9a-f]{12}", re.sub(r"[:.\-]", "", name), re.I | re.ASCII)
            and not re.search(r"(password|passwd|secret|token|community)\s*[:= ]", name, re.I)):
        return name
    return "AP-" + ref[:8]


def _state(status):
    if isinstance(status, str):
        if _UP.fullmatch(status.strip()):
            return "connected"
        if _DOWN.fullmatch(status.strip()):
            return "disconnected"
    return "unavailable"


class ConnectionSnapshot:
    def __init__(self, site="desktop", sources=None, records=None, events=None):
        self.site = site
        self.sources = sources or {}
        self.records = records or {}
        self.events = events or {}

    def _fresh(self, now):
        return {slot for slot, s in self.sources.items() if s.identity.source.at <= now <= s.deadline}

    def confirmed_down(self, site, host, controller, session, physical, now, fingerprint):
        """Preserve the safety hold for authorized, optional Hang detail only."""
        if site != self.site or not physical.startswith(site + ":"):
            return False
        source = self.sources.get(controller)
        target = self.records.get(physical.partition(":")[2])
        return bool(source and target and target.state == "disconnected"
                    and controller in target.reports and source.identity.source.at <= now <= target.until
                    and source.binding == digest([site, controller, host, fingerprint])
                    and session == f"{source.identity.owner[2]}:{source.identity.owner[3]}")

    def read(self, slots, now):
        """The operations overview uses exactly the AP cohort's duplicate/conflict rules."""
        slots = set(slots)
        if not slots or not slots <= self._fresh(now):
            return None
        total = up = down = 0
        for ap in self.records.values():
            if slots.intersection(ap.reports):
                total += 1
                if now <= ap.until:
                    up += ap.state == "connected"
                    down += ap.state == "disconnected"
        return dict(total=total, up=up, down=down, unknown=total-up-down,
                    observed_at=min(self.sources[s].identity.source.at for s in slots))

    def overview(self, view, **kwargs):
        compact = self.project(view, **kwargs)
        attention = []
        for row in compact["rows"]:
            row.pop("_review_uid")
            if row["state"] != "connected" or (row["occurrences"] or 0) >= 2:
                attention.append(row)
        attention.sort(key=lambda r: (r["state"] != "disconnected", r["name"].casefold(), r["ref"]))
        compact.update(rows=attention[:25], attention_total=len(attention))
        return dict(regular=True, connection=compact, writable=False)

    def project(self, view, *, now, slots=None, controller="", windows=None, detail=None, admin=True):
        """Scope all identities and both ends of each transition before counting."""
        selected = set(self.sources if slots is None else slots)
        if controller:
            selected.intersection_update((controller,))
        fresh = self._fresh(now) & selected
        stamp = view.meta.get("published_at")
        if (view.meta.get("paused") or not view.meta.get("available")
                or type(stamp) is not int or not 0 <= now - stamp <= 20):
            fresh.clear()
        counts = dict.fromkeys(("connected","disconnected","unavailable","checking"), 0)
        rows = []
        for mac, ap in self.records.items():
            peers = fresh.intersection(ap.reports)
            if not peers:
                continue
            owner = ap.owner if ap.owner in peers else min(peers)
            source = self.sources[owner]
            ref = view.token("regular-connection\0" + ap.uid + source.binding)
            if detail and ref != detail.get("ref"):
                continue

            def permitted(start, end):
                return windows is None or any(slot == owner and lo <= start <= end < hi
                                              for slot, lo, hi in windows)

            at = source.identity.source.at
            state = ap.state if now <= ap.until and permitted(at, at) else "unavailable"
            timeline = [dict(kind=e["kind"], at=e["at"], previous_at=e["previous_at"], controller=owner)
                        for e in self.events.get(ap.uid, ())
                        if now-DAY < e["at"] <= now and source.binding in e["bindings"]
                        and permitted(e["previous_at"], e["at"])]
            partial = (state == "unavailable" or ap.since > now-DAY
                       or not permitted(now-DAY, now))
            n = sum(e["kind"] == "STATE_DOWN" for e in timeline)
            count = n if n or not partial else None
            since = (ap.onset if state == "disconnected" and ap.onset is not None
                     and permitted(ap.onset, at) else None)
            row = dict(ref=ref, name=_name(ap.reports[owner].get("name") if admin else None, ref),
                       state=state, controller=owner, last_valid=at if state != "unavailable" else None,
                       scope=owner, down_since=since, occurrences=count, partial=partial, regular=True,
                       reason="INVENTORY_UNCONFIRMED" if state == "unavailable" else None)
            if detail:
                if (detail.get("expected_controller") != owner or detail.get("window") != "24h"
                        or set(detail) - {"view","ref","controller","expected_controller","window"}):
                    raise ValueError("invalid connection scope")
                return dict(regular=True, item=row, timeline=timeline, writable=False,
                            connection_evidence=dict(observed_down=count, partial=partial))
            counts[state] += 1
            # Only the private join gets this key, never a response or log.
            rows.append(dict(row, _review_uid=self.site + ":" + mac))
        if detail:
            return None
        coverage = ("unavailable" if not fresh else "partial" if fresh != selected
                    or counts["unavailable"] else "observed")
        return dict(coverage=coverage, counts=counts if fresh else None, rows=rows, scope_count=len(selected),
                    last_valid=max((self.sources[s].identity.source.at for s in fresh), default=None))


class RegularConnections:
    def __init__(self, store, site):
        self.ledger = store.stability
        self.site = site
        self._sources = {}
        self._previous = {}
        self.clear()

    @property
    def snapshot(self):
        return self.ledger.regular_snapshot

    def accept(self, slot, identity, fingerprint, interval):
        """Only called for the scheduled database command, after receipt verification."""
        if identity is None or not fingerprint or identity.owner[0] != slot:
            self._sources.pop(slot, None)
            return
        binding = digest([self.site, slot, identity.owner[1], fingerprint])
        period = interval if type(interval) in (int, float) and 0 < interval <= 86400 else 600
        self._sources[slot] = _Source(identity, binding, identity.source.at + int(period) + 60)

    def clear(self):
        self._sources.clear()
        self._previous.clear()
        self.ledger.regular_snapshot = ConnectionSnapshot(self.site)

    def tick(self, workers, now):
        for slot, item in tuple(self._sources.items()):
            worker = workers.get(slot)
            if (worker is None or worker.session is None or worker.blocked
                    or worker.maintenance_requested or worker.schedule.paused
                    or item.identity.owner[2:] != (worker.instance_id, worker.generation)
                    or not item.identity.source.at <= now <= item.deadline):
                self._sources.pop(slot)
        old = self.snapshot.sources
        if old.keys() == self._sources.keys() and all(s is old[k] for k, s in self._sources.items()):
            return

        reports = defaultdict(dict)
        excluded = set()
        for slot, source in self._sources.items():
            for row in source.identity.source.rows:
                mac = row["mac"]
                if is_wips_model(row.get("model")) or int(mac[:2], 16) & 1:
                    excluded.add(mac)
                else:
                    reports[mac][slot] = row

        records, previous, changes = {}, {}, []
        for mac, claims in reports.items():
            if mac in excluded:
                continue
            sources = [self._sources[slot] for slot in claims]
            times = [s.identity.source.at for s in sources]
            at, until = max(times), min(s.deadline for s in sources)
            states = {_state(row.get("status")) for row in claims.values()}
            switches = {r.get("switch_ip") for r in claims.values() if r.get("switch_ip")}
            owners = [slot for slot in claims if self._sources[slot].identity.owner[1] in switches]
            owner = owners[0] if len(owners) == 1 else min(claims)
            state = next(iter(states)) if len(states) == 1 else "unavailable"
            current = _AP(digest([self.site, mac]), claims, owner, state, at, until, at)
            prior = self._previous.get(mac)
            # Peer controllers publish in separate pulses. An older cohort is
            # not a conflicting report, but cannot complete a new edge either.
            if at - min(times) > _SKEW:
                records[mac] = replace(current, state="unavailable")
                if prior and now <= prior.until:
                    previous[mac] = prior
                continue
            if state == "unavailable":
                records[mac] = current
                continue
            continuous = (prior and prior.owner == owner and prior.reports.keys() == claims.keys()
                          and prior.at <= at <= prior.until
                          and all(k in old and old[k].binding == self._sources[k].binding
                                  and prior.reports[k].get("switch_ip") == claims[k].get("switch_ip")
                                  and old[k].identity.owner == self._sources[k].identity.owner
                                  and old[k].identity.identity_epoch == self._sources[k].identity.identity_epoch
                                  for k in claims))
            if continuous and (prior.state == state or prior.at < min(times)):
                current = replace(current, since=prior.since, onset=prior.onset)
                if prior.state != state:
                    down = state == "disconnected"
                    changes.append(dict(uid=current.uid, scope=_SCOPE, at=at, previous_at=prior.at,
                                        bindings=sorted(s.binding for s in sources),
                                        kind="STATE_DOWN" if down else "STATE_UP"))
                    current = replace(current, onset=at if down else None)
            previous[mac] = records[mac] = current

        events = defaultdict(list)
        if records:
            # One transaction per changed inventory cohort, no heartbeat writes.
            with (self.ledger.write() if changes else self.ledger.read()) as tx:
                for edge in changes:
                    tx.add("events", digest([_SCOPE, edge["uid"], edge["at"], edge["kind"]]), edge)
                for event in tx.rows("events", scope=_SCOPE, since=now-DAY+1, until=now, reverse=True):
                    events[event["uid"]].append(event)
        self._previous = previous
        self.ledger.regular_snapshot = ConnectionSnapshot(self.site, dict(self._sources), records, events)
