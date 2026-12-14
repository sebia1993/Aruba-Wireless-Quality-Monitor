"""Bounded AP ownership reference, not an incident or root-cause detector."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from threading import Lock

from .aos8 import MAC
from .ap_loss_impact import _FrozenPreLoss
from .ap_stability import _UP, _verified_inventory_membership
from .service_ap_scope import is_wips_model


# Lock contention is neither stale evidence nor a confirmed device failure.
OWNER_FRAME_BUSY = object()


class APOwnerTransition:
    """Compare verified active/standby pairs across complete cohort frames.

    A frame producer must corroborate registered WLCs, authenticated identity,
    unique wired AP identity and primary/standby claims independently. An
    absent, disputed or incomplete frame is never evidence of an AP move.
    The tracker does not persist raw identifiers or expose them to a view.
    """

    MAX_APS = 4096
    MAX_FRAME = 150
    MAX_GAP = 660
    DISPLAY_PERIOD = 86_400

    def __init__(self):
        self._lock = Lock()
        self._end = None
        self._frame = None
        self._events = {}

    def record(self, context, start, end, owners):
        if type(end) is not int or not 0 <= end <= 10**12:
            return
        with self._lock:
            if self._end is not None and end < self._end:
                return
            payload = None
            if (isinstance(context, tuple) and context and type(start) is int
                    and 0 <= start <= end <= start + self.MAX_FRAME
                    and isinstance(owners, dict) and len(owners) <= self.MAX_APS):
                if all(self._valid_pair(mac, pair) for mac, pair in owners.items()):
                    payload = (context, start, dict(owners))
            if end == self._end:
                if payload != self._frame:
                    self._frame, self._events = None, {}
                return

            previous, last = self._frame, self._end
            self._end, self._frame = end, payload
            old_events, self._events = self._events, {}
            if (not payload or not previous or previous[0] != context
                    or not 0 < start - last <= self.MAX_GAP or end - last > self.MAX_GAP):
                return

            for mac, (primary, standby) in payload[2].items():
                old = previous[2].get(mac)
                if old == (standby, primary):
                    self._events[mac] = (standby, primary, end)
                elif old == (primary, standby):
                    event = old_events.get(mac)
                    if event and end - event[2] < self.DISPLAY_PERIOD:
                        self._events[mac] = event

    def invalidate(self):
        with self._lock:
            self._frame, self._events = None, {}

    @staticmethod
    def _valid_pair(mac, pair):
        return (
            isinstance(mac, str) and mac == mac.lower() and MAC.fullmatch(mac)
            and mac not in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff")
            and type(pair) is tuple and len(pair) == 2 and pair[0] != pair[1]
            and all(isinstance(slot, str) and 0 < len(slot) <= 64 for slot in pair)
        )

    def recent(self, wired_mac, now):
        """Return the safe slot transition for a caller's already-verified AP."""
        if type(now) is not int:
            return None
        with self._lock:
            if self._end is None or not 0 <= now - self._end <= self.MAX_GAP:
                return None
            event = self._events.get(wired_mac)
            if event and 0 <= now - event[2] < self.DISPLAY_PERIOD:
                return event
        return None


    def references(self, now, current):
        with self._lock:
            return tuple((mac, *event) for mac, event in self._events.items()
                         if 0 <= now - event[2] < self.DISPLAY_PERIOD
                         and current.get(mac) == (event[1], event[0]))


@dataclass(frozen=True)
class OwnerFrame:
    """Private snapshots of current successful Inventory and Active reads."""

    generation: str
    inventory_at: int
    active_at: int
    inventory: list
    active: list
    inventory_diagnostics: dict
    active_diagnostics: dict
    pre_loss_counts: _FrozenPreLoss | None = field(default=None, repr=False, compare=False)


def _counted_active(rows, diagnostics):
    if (not isinstance(rows, (list, tuple)) or len(rows) > APOwnerTransition.MAX_APS
            or not isinstance(diagnostics, dict)
            or diagnostics.get("parser_contract") not in (
                "aos8_active_details_v2", "aos8_active_details_total_alias_v2",
            )):
        return False
    structure = diagnostics.get("structure")
    stage = structure.get("stage2") if isinstance(structure, dict) else None
    return (isinstance(stage, dict) and stage.get("batch_complete") is True
            and all(type(obj.get(key)) is int and obj[key] == expected for obj, key, expected in (
                (diagnostics, "primary_footer_count", 1), (diagnostics, "declared_row_count", len(rows)),
                (stage, "parsed_record_count", len(rows)), (stage, "dropped_row_count", 0),
            )))


def corroborate_owner_frame(targets, frames, now):
    """Admit only coherent confirmed pair observations inside one known cohort.

    The caller owns current outcome, authentication, CPU and maintenance gates.
    A missing/unusable cohort returns None. Uncertain individual APs are
    omitted instead of being marked Down or moved.
    """
    if (type(now) is not int or not 2 <= len(targets) <= 32 or set(frames) != set(targets)
            or not all(isinstance(slot, str) and 0 < len(slot) <= 64 and isinstance(addr, str) and addr
                       for slot, addr in targets.items()) or len(set(targets.values())) != len(targets)):
        return None
    inverse = {addr: slot for slot, addr in targets.items()}
    clocks, context = [], []
    inv_by_mac, active_by_key = defaultdict(list), defaultdict(list)
    inv_identity_by_name, inv_identity_by_ip = defaultdict(set), defaultdict(set)
    active_ips_by_name, active_names_by_ip = defaultdict(set), defaultdict(set)
    for slot in sorted(frames):
        frame = frames[slot]
        if (not isinstance(frame, OwnerFrame) or not isinstance(frame.generation, str) or not frame.generation
                or type(frame.inventory_at) is not int or type(frame.active_at) is not int
                or not 0 <= now - frame.inventory_at <= 660
                or not 0 <= now - frame.active_at <= 150
                or _verified_inventory_membership(frame.inventory, frame.inventory_diagnostics) is None
                or not _counted_active(frame.active, frame.active_diagnostics)):
            return None
        context.append((slot, targets[slot], frame.generation))
        # Inventory is separately freshness-checked and carries the
        # corroborating identity; it is not the clock of the Active epoch.
        clocks.append(frame.active_at)
        for row in frame.inventory:
            key = row.get("name"), row.get("ip")
            mac = row["mac"]
            inv_by_mac[mac].append((slot, row))
            inv_identity_by_name[key[0]].add((mac, key[1]))
            inv_identity_by_ip[key[1]].add((mac, key[0]))
        for row in frame.active:
            if not isinstance(row, dict):
                return None
            name, ip = row.get("name"), row.get("ip")
            if not isinstance(name, str) or not isinstance(ip, str) or not name or not ip:
                return None
            active_by_key[name, ip].append((slot, row))
            active_ips_by_name[name].add(ip)
            active_names_by_ip[ip].add(name)
    lo, hi = min(clocks), max(clocks)
    if hi - lo > APOwnerTransition.MAX_FRAME or len(inv_by_mac) > APOwnerTransition.MAX_APS:
        return None

    owners = {}
    for mac, entries in inv_by_mac.items():
        observed = entries[0][1]
        name, ip = observed.get("name"), observed.get("ip")
        if (not isinstance(name, str) or not isinstance(ip, str) or not name or not ip
                or inv_identity_by_name[name] != {(mac, ip)} or inv_identity_by_ip[ip] != {(mac, name)}
                or active_ips_by_name[name] != {ip} or active_names_by_ip[ip] != {name}):
            continue
        pair = tuple(inverse.get(observed.get(key)) for key in ("switch_ip", "standby_ip"))
        if (not all(pair) or pair[0] == pair[1] or not set(pair) <= {slot for slot, _ in entries}
                or any((row.get("name"), row.get("ip")) != (name, ip)
                       or tuple(inverse.get(row.get(key)) for key in ("switch_ip", "standby_ip")) != pair
                       or not _UP.fullmatch(str(row.get("status", "")).strip())
                       or is_wips_model(row.get("model")) for _, row in entries)):
            continue
        claims = active_by_key[name, ip]
        if any(n != 1 for n in Counter(slot for slot, _ in claims).values()):
            continue
        primary, standby = [], []
        service = False
        for slot, row in claims:
            roles = row.get("roles") or ()
            if "A" in roles:
                primary.append(slot)
                service = service or bool(row.get("radios"))
            if "SA" in roles:
                standby.append(slot)
        if service and primary == [pair[0]] and standby == [pair[1]]:
            owners[mac] = pair
    return tuple(context), lo, hi, owners


class APOwnerCohort:
    """Handle independent per-member polling without counting mixed epochs."""

    def __init__(self, targets):
        self._targets = dict(targets)
        self._tracker = APOwnerTransition()
        self._lock = Lock()
        self._context = None
        self._accepted_end = None
        self._evaluated_at = None
        self._active_until = None
        self._current = {}

    def observe(self, frames, now):
        if type(now) is not int:
            return
        prepared = corroborate_owner_frame(self._targets, frames, now)
        with self._lock:
            if self._evaluated_at is not None and now < self._evaluated_at:
                return
            self._evaluated_at = now
            if prepared is None:
                self._tracker.invalidate()
                self._context, self._current, self._active_until = None, {}, None
                return
            context, start, end, owners = prepared
            if self._context != context:
                self._tracker.invalidate()
            self._context, self._current = context, owners
            self._active_until = min(start + 150, min(x.inventory_at + 660 for x in frames.values()))
            if self._accepted_end is None or start > self._accepted_end:
                self._tracker.record(*prepared)
                self._accepted_end = end
            elif end == self._accepted_end:
                # Exact rerenders are idempotent. Same Active epoch with
                # contradictory positive evidence invalidates the baseline.
                self._tracker.record(*prepared)

    def recent(self, wired_mac, now):
        if type(now) is not int:
            return None
        with self._lock:
            if self._active_until is None or not self._evaluated_at <= now <= self._active_until:
                return None
            event = self._tracker.recent(wired_mac, now)
            if event and self._current.get(wired_mac) == (event[1], event[0]):
                return event
            return None

    def references(self, now):
        """Private bounded snapshot; never attach this tuple to generic JSON."""
        with self._lock:
            if self._active_until is None or not self._evaluated_at <= now <= self._active_until:
                return ()
            return self._tracker.references(now, self._current)

    def owns(self, wired_mac, now):
        with self._lock:
            return (self._active_until is not None and self._evaluated_at <= now <= self._active_until
                    and wired_mac in self._current)


class APOwnerRegistry:
    """Coordinator-only cache for disjoint verified cohorts."""

    def __init__(self):
        self._cohorts = {}

    @staticmethod
    def _unchanged(old, new):
        return (old.generation == new.generation
                and old.inventory_at == new.inventory_at and old.active_at == new.active_at
                and old.inventory is new.inventory and old.active is new.active
                and old.inventory_diagnostics is new.inventory_diagnostics
                and old.active_diagnostics is new.active_diagnostics)

    def update(self, targets, groups, read, now):
        keys = {tuple((slot, targets[slot]) for slot in group) for group in groups}
        for key in self._cohorts.keys() - keys:
            del self._cohorts[key]
        refs, current = {}, []
        for key in sorted(keys):
            frames = {slot: read(slot) for slot, _ in key}
            # A definitive loss takes precedence over temporary contention.
            if any(frame is None for frame in frames.values()):
                self._cohorts.pop(key, None)
                continue
            if any(frame is OWNER_FRAME_BUSY for frame in frames.values()):
                continue
            if any(not 0 <= now - f.active_at <= 150 or not 0 <= now - f.inventory_at <= 660
                   for f in frames.values()):
                self._cohorts.pop(key, None)
                continue
            entry = self._cohorts.get(key)
            cohort, previous = entry if entry is not None else (APOwnerCohort(dict(key)), {})
            if any(slot not in previous or not self._unchanged(previous[slot], frame)
                   for slot, frame in frames.items()):
                cohort.observe(frames, now)
                self._cohorts[key] = cohort, frames
            current.append(cohort)
            for ref in cohort.references(now):
                refs[ref[0]] = ref
        return tuple(refs[mac] for mac in sorted(refs)
                     if sum(cohort.owns(mac, now) for cohort in current) == 1)
