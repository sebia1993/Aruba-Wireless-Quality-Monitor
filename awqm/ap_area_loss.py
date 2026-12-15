"""Per-WLC reference for corroborated AP losses, not a cause classifier."""
from collections import Counter, defaultdict, deque
from heapq import nsmallest
import re
from threading import Lock

from .ap_stability import _DOWN, _UP, _verified_inventory_membership
from .operator_ap_areas import area_prefix
from .service_ap_scope import is_wips_model

_SAFE_AP_EVENT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", re.ASCII)
_ADDRESS_NAME = re.compile(r"[0-9A-Fa-f]{12}", re.ASCII)


def safe_ap_loss_name(name):
    return (isinstance(name, str) and _SAFE_AP_EVENT_NAME.fullmatch(name) is not None
            and any(c.isalpha() for c in name)
            and not _ADDRESS_NAME.fullmatch(name.replace("-", "").replace("_", "")))


class APAreaLoss:
    """Compare completed scheduled inventory frames in one verified scope.

    The caller provides currently authenticated identity and separately
    corroborated service APs. Unknown or absent rows aren't Down evidence.
    All wired identities stay inside the bounded tracker.
    """

    MAX_GAP = 660
    MAX_DISPLAY = 660
    INTERMITTENT_WINDOW = 24 * 60 * 60
    INTERMITTENT_THRESHOLD = 2
    WARNING_HISTORY_CAPACITY = 128

    def __init__(self):
        self._lock = Lock()
        self._last = None
        self._frame = None
        self._events = {}
        self._transitions = {}
        self._warning_history = deque(maxlen=self.WARNING_HISTORY_CAPACITY)
        self._ap_impacts = {}
        self._group_impacts = {}

    def clear(self):
        with self._lock:
            self._frame = None
            self._events = {}
            self._transitions = {}
            self._warning_history.clear()
            self._ap_impacts = {}
            self._group_impacts = {}

    @staticmethod
    def _prepare(rows, diagnostics, context, owner_ip, service_macs):
        if (not context or not owner_ip or not isinstance(service_macs, frozenset)
                or _verified_inventory_membership(rows, diagnostics) is None):
            return None
        names = Counter(row["name"].casefold() for row in rows if isinstance(row.get("name"), str))
        inventory, names_by_mac = {}, {}
        for row in rows:
            name, model, status = row.get("name"), row.get("model"), row.get("status")
            if (not isinstance(name, str) or names[name.casefold()] != 1
                    or row.get("switch_ip") != owner_ip or not isinstance(model, str)
                    or not model.strip() or is_wips_model(model) or not isinstance(status, str)):
                continue
            label = area_prefix(name)
            if _UP.fullmatch(status.strip()):
                if row["mac"] in service_macs:
                    inventory[row["mac"]] = (label, True)
                    names_by_mac[row["mac"]] = name
            elif _DOWN.fullmatch(status.strip()):
                inventory[row["mac"]] = (label, False)
                names_by_mac[row["mac"]] = name
        return (context, owner_ip, inventory, names_by_mac)

    @staticmethod
    def _impact(victims, stamp, pre_loss):
        estimate = pre_loss.estimate(victims) if pre_loss is not None else None
        return (estimate.clients if estimate else None, estimate.measured_aps if estimate else 0,
                len(victims), stamp,
                estimate.loss_at - estimate.baseline_at
                if estimate and estimate.baseline_at is not None else None)

    def observe(self, rows, diagnostics, stamp, context, owner_ip, service_macs, *, pre_loss=None):
        if type(stamp) is not int or stamp < 0:
            return
        prepared = self._prepare(rows, diagnostics, context, owner_ip, service_macs)
        with self._lock:
            if self._last is not None and stamp < self._last:
                return
            if stamp == self._last:
                if prepared != self._frame:
                    self._frame = None
                    self._events = {}
                    self._transitions = {}
                    self._warning_history.clear()
                    self._ap_impacts = {}
                    self._group_impacts = {}
                return
            prior, old_stamp = self._frame, self._last
            old_events, self._events = self._events, {}
            old_individual, self._ap_impacts = self._ap_impacts, {}
            old_groups, self._group_impacts = self._group_impacts, {}
            self._frame, self._last = prepared, stamp
            coherent = bool(prior and prepared and prior[:2] == prepared[:2])
            consecutive = coherent and stamp - old_stamp <= self.MAX_GAP
            self._record_transitions(prior, prepared, stamp, coherent, consecutive)
            if not consecutive:
                return
            grouped = defaultdict(set)
            up_prefixes = {label for label, up in prepared[2].values() if up and label}
            for mac, (label, up) in prepared[2].items():
                if up:
                    continue
                if prior[2].get(mac) == (label, True):
                    if label:
                        grouped[label].add(mac)
                    if prior[3].get(mac) == prepared[3][mac]:
                        self._ap_impacts[mac] = self._impact((mac,), stamp, pre_loss)
                elif (mac in old_individual and prior[2].get(mac) == (label, False)
                      and prior[3].get(mac) == prepared[3][mac]
                      and stamp - old_individual[mac][3] <= self.MAX_DISPLAY):
                    self._ap_impacts[mac] = old_individual[mac]
            for label in grouped.keys() | old_events.keys():
                # If the whole WLC / all known areas are unobserved, no localized attribution.
                if not up_prefixes - {label}:
                    continue
                old_macs, at = old_events.get(label, ((), stamp))
                remaining = {mac for mac in old_macs if prepared[2].get(mac) == (label, False)}
                if len(grouped[label]) >= 3:
                    self._events[label] = (frozenset(grouped[label]), stamp)
                    victims = tuple(mac for mac in grouped[label] if prior[3].get(mac) == prepared[3][mac])
                    self._group_impacts[label] = (self._impact(victims, stamp, pre_loss)
                                                  if len(victims) == len(grouped[label])
                                                  else (None, 0, len(grouped[label]), stamp, None))
                elif len(remaining) >= 3 and stamp - at <= self.MAX_DISPLAY:
                    self._events[label] = (frozenset(remaining), at)
                    if label in old_groups:
                        self._group_impacts[label] = old_groups[label]

    def _record_transitions(self, prior, current, stamp, coherent, consecutive):
        previous, self._transitions = self._transitions, {}
        if not consecutive:
            self._warning_history.clear()
        if not coherent:
            return
        if self._warning_history:
            names = current[3]
            self._warning_history = deque(
                ((mac, name, at) for mac, name, at in self._warning_history
                 if names.get(mac) == name and 0 <= stamp - at <= self.INTERMITTENT_WINDOW),
                maxlen=self.WARNING_HISTORY_CAPACITY,
            )
        for mac, (_, up) in current[2].items():
            before = prior[2].get(mac)
            if before is None or prior[3].get(mac) != current[3][mac]:
                continue
            # One transition per distinct observation second. Keep the entire
            # rolling day, including its boundary, even for heavily flapping APs.
            stamps = previous.get(mac)
            if stamps:
                while stamps and stamp - stamps[0] > self.INTERMITTENT_WINDOW:
                    stamps.popleft()
            if consecutive and before[1] != up:
                if stamps is None:
                    stamps = deque()
                stamps.append(stamp)
                name = current[3].get(mac)
                if len(stamps) >= self.INTERMITTENT_THRESHOLD and safe_ap_loss_name(name):
                    self._warning_history.append((mac, name, stamp))
            if stamps:
                self._transitions[mac] = stamps

    def intermittent_reference(self, mac, now):
        """Return actual 24h Up/Down transition count and latest timestamp once threshold is met."""
        with self._lock:
            if type(now) is not int or self._last is None or not 0 <= now - self._last <= self.MAX_GAP:
                return None
            stamps = self._transitions.get(mac)
            if stamps:
                count = sum(now - t <= self.INTERMITTENT_WINDOW for t in stamps)
                if count >= self.INTERMITTENT_THRESHOLD:
                    return count, stamps[-1]
            return None

    def has_recent_intermittent(self, now):
        with self._lock:
            return (self._last is not None and 0 <= now - self._last <= self.MAX_GAP
                    and any(sum(1 for t in stamps if now - t <= self.INTERMITTENT_WINDOW) >= self.INTERMITTENT_THRESHOLD
                            for stamps in self._transitions.values()))

    def recent_intermittent(self, now):
        """Keep wired keys private to the caller for de-duplication."""
        with self._lock:
            if self._frame is None or not 0 <= now - self._last <= self.MAX_GAP:
                return ()
            names = self._frame[3]
            rows = []
            for mac, stamps in self._transitions.items():
                recent = tuple(t for t in stamps if now - t <= self.INTERMITTENT_WINDOW)
                if safe_ap_loss_name(names.get(mac)) and len(recent) >= self.INTERMITTENT_THRESHOLD:
                    rows.append((mac, names[mac], (len(recent), recent[-1])))
            return tuple(nsmallest(32, rows, key=lambda row: (-row[2][0], -row[2][1], row[1].casefold(), row[0])))

    def recent_warning_events(self, now):
        """True threshold-qualified transitions; omit gaps and prior owner contexts."""
        with self._lock:
            if (type(now) is not int or self._frame is None or self._last is None
                    or not 0 <= now - self._last <= self.MAX_GAP):
                return ()
            return tuple(nsmallest(16, (
                (mac, name, (self.INTERMITTENT_THRESHOLD, at))
                for mac, name, at in self._warning_history if 0 <= now - at <= self.INTERMITTENT_WINDOW
            ), key=lambda row: (-row[2][1], row[1].casefold(), row[0])))

    def _reference(self, references, key, now):
        if type(now) is not int or self._last is None or not 0 <= now - self._last <= self.MAX_GAP:
            return None
        value = references.get(key)
        return value if value and 0 <= now - value[3] <= self.MAX_DISPLAY else None

    def ap_impact(self, mac, now):
        with self._lock:
            return self._reference(self._ap_impacts, mac, now)

    def group_impact(self, label, now):
        with self._lock:
            return self._reference(self._group_impacts, label, now)

    def has_individual_impacts(self):
        with self._lock:
            return bool(self._ap_impacts)

    def recent_individual_impacts(self, now):
        """Bounded private references including APs with no stored Radio record."""
        with self._lock:
            if self._frame is None:
                return ()
            names = self._frame[3]
            selected = ((mac, names[mac], ref) for mac in self._ap_impacts
                        if safe_ap_loss_name(names.get(mac))
                        and (ref := self._reference(self._ap_impacts, mac, now)) is not None)
            return tuple(nsmallest(16, selected, key=lambda row: (-row[2][3], row[1].casefold(), row[0])))

    def reports(self, now):
        with self._lock:
            if type(now) is not int or self._last is None or not 0 <= now - self._last <= self.MAX_GAP:
                return ()
            return tuple((label, len(macs), at) for label, (macs, at) in sorted(self._events.items())
                         if 0 <= now - at <= self.MAX_DISPLAY)


def prepare_area_loss_frame(frame, now):
    """Match service Active evidence only to the same complete, fresh inventory."""
    from .ap_owner_transition import OwnerFrame, OWNER_FRAME_BUSY, _counted_active

    if (not isinstance(frame, OwnerFrame) or type(now) is not int
            or not frame.generation or type(frame.inventory_at) is not int
            or type(frame.active_at) is not int or not 0 <= now - frame.inventory_at <= 660
            or not 0 <= now - frame.active_at <= 150
            or _verified_inventory_membership(frame.inventory, frame.inventory_diagnostics) is None
            or not _counted_active(frame.active, frame.active_diagnostics)):
        return None
    if frame.active_at < frame.inventory_at:
        # Separately scheduled Active must catch up to the newer Inventory.
        return OWNER_FRAME_BUSY
    active_name, active_ip = defaultdict(list), defaultdict(list)
    for row in frame.active:
        if not isinstance(row, dict):
            return None
        name, ip = row.get("name"), row.get("ip")
        if not isinstance(name, str) or not name or not isinstance(ip, str) or not ip:
            return None
        active_name[name.casefold()].append(row)
        active_ip[ip].append(row)

    inv_ip_count = Counter(row.get("ip") for row in frame.inventory)
    admitted, service = [], set()
    for row in frame.inventory:
        name, ip, status = row.get("name"), row.get("ip"), row.get("status")
        if (not isinstance(name, str) or not name or not isinstance(ip, str) or not ip
                or inv_ip_count[ip] != 1 or not isinstance(status, str)):
            admitted.append({**row, "status": None})
            continue
        named = active_name.get(name.casefold(), ())
        addressed = active_ip.get(ip, ())
        if _DOWN.fullmatch(status.strip()) and (named or addressed):
            # Any independently active claim is a contradiction, not an outage.
            admitted.append({**row, "status": None})
            continue
        admitted.append(row)
        if (len(named) == 1 and len(addressed) == 1 and named[0] is addressed[0]
                and named[0]["name"] == name and named[0]["ip"] == ip
                and "A" in (named[0].get("roles") or ())
                and bool(named[0].get("radios")) and _UP.fullmatch(status.strip())):
            # In counted v2 Active output, radios contain only parsed AP-mode slots.
            service.add(row["mac"])
    return admitted, frozenset(service), frame.inventory_at


class APAreaLossRegistry:
    """Coordinator cache for confirmed registered scopes; no I/O or raw projection."""

    def __init__(self):
        self._states = {}
        self._readable = {}

    def update(self, targets, groups, read, now, suppressed=()):
        from .ap_owner_transition import APOwnerRegistry, OWNER_FRAME_BUSY
        self._readable.clear()

        contexts = {
            slot: tuple((member, targets[member]) for member in group)
            for group in groups if not set(group).intersection(suppressed)
            for slot in group
        }
        for slot in self._states.keys() - contexts.keys():
            del self._states[slot]
        reports = []
        for slot, context in sorted(contexts.items()):
            source = read(slot)
            if source is None:
                self._states.pop(slot, None)
                continue
            known = self._states.get(slot)
            if known is not None and known[0] != context:
                known = None
                self._states.pop(slot, None)
            if source is OWNER_FRAME_BUSY:
                continue
            if not 0 <= now - source.active_at <= 150 or not 0 <= now - source.inventory_at <= 660:
                self._states.pop(slot, None)
                continue
            tracker = known[1] if known is not None else APAreaLoss()
            if known is None or not APOwnerRegistry._unchanged(known[2], source):
                prepared = prepare_area_loss_frame(source, now)
                if prepared is None:
                    self._states.pop(slot, None)
                    continue
                if prepared is OWNER_FRAME_BUSY:
                    # Ordinary staggered collection has not observed the new
                    # Inventory epoch in Active. Do not publish old references.
                    if known is not None and known[2].generation != source.generation:
                        self._states.pop(slot, None)
                    continue
                rows, service, stamp = prepared
                tracker.observe(rows, source.inventory_diagnostics, stamp,
                                (context, source.generation), targets[slot], service,
                                pre_loss=source.pre_loss_counts)
                self._states[slot] = context, tracker, source
            reports.extend((slot, label, count, stamp) for label, count, stamp in tracker.reports(now))
            self._readable[slot] = (context, tracker, source.active_at + 150, source.inventory_at + 660)
        return tuple(reports)

    def impact(self, slot, key, now, *, group=False, intermittent=False, warning_history=False, suppressed=None):
        item = self._readable.get(slot)
        if not item or now > min(item[2], item[3]):
            return () if key is None else None
        context, tracker, _, _ = item
        if suppressed is not None and any(suppressed(member) for member, _ in context):
            return () if key is None else None
        if key is None:
            if warning_history:
                return tracker.recent_warning_events(now)
            return tracker.recent_intermittent(now) if intermittent else tracker.recent_individual_impacts(now)
        if intermittent:
            return tracker.intermittent_reference(key, now)
        return tracker.group_impact(key, now) if group else tracker.ap_impact(key, now)
