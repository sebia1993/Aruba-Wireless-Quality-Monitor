"""Private, bounded reuse of already-collected AP database observations."""
from .ap_stability import _DOWN, _UP, _verified_inventory_membership
from .service_ap_scope import is_wips_model


_COMMAND = "show ap database long"
_TTL = 660
_MAX_SPAN = 30
_MAX_CONTROLLERS = 100


class OverviewInventory:
    def __init__(self):
        self.frames = {}
        self._counts = {}

    def refresh(self, workers, now):
        old = self.frames
        new = {}
        if len(workers) <= _MAX_CONTROLLERS:
            for slot, worker in workers.items():
                published = getattr(worker, "latest", {}).get(_COMMAND)
                skip = getattr(worker, "protection_skips", {}).get(_COMMAND)
                if (published is None or getattr(worker, "outcomes", {}).get(_COMMAND) is not published
                        or published.status != "success" or published.generation != worker.generation
                        or worker.session is None or worker.blocked or worker.maintenance_requested
                        or worker.schedule.paused or type(published.observed_at) is not int
                        or not 0 <= now - published.observed_at <= _TTL
                        or (skip and skip[2] == published.generation and skip[0] >= published.observed_at)):
                    continue
                previous = old.get(slot)
                if previous and previous[0] is published:
                    new[slot] = previous
                    continue
                if _verified_inventory_membership(published.data, published.diagnostics) is None:
                    continue
                outcomes = {}
                wips = set()
                for row in published.data:
                    mac, status = row["mac"], row.get("status")
                    if is_wips_model(row.get("model")):
                        wips.add(mac)
                    state = None
                    if isinstance(status, str):
                        if _UP.fullmatch(status.strip()):
                            state = "up"
                        elif _DOWN.fullmatch(status.strip()):
                            state = "down"
                    outcomes[mac] = state
                new[slot] = (published, outcomes, wips)
        if new.keys() != old.keys() or any(new[slot] is not old[slot] for slot in new):
            self._counts.clear()
        self.frames = new

    def read(self, slots, now):
        scope = frozenset(slots)
        if not scope or not scope.issubset(self.frames):
            return None
        frames = [self.frames[slot] for slot in scope]
        oldest = min(item[0].observed_at for item in frames)
        newest = max(item[0].observed_at for item in frames)
        if newest > now or now - oldest > _TTL or newest - oldest > _MAX_SPAN:
            return None
        if scope not in self._counts:
            wips = set().union(*(frame[2] for frame in self.frames.values()))
            states = {}
            for _reading, claims, _wips in frames:
                for mac, state in claims.items():
                    if mac not in wips:
                        states[mac] = state if states.get(mac, state) == state else None
            up = sum(state == "up" for state in states.values())
            down = sum(state == "down" for state in states.values())
            if len(self._counts) >= 32:
                self._counts.pop(next(iter(self._counts)))
            self._counts[scope] = {"total":len(states), "up":up, "down":down,
                                   "unknown":len(states)-up-down, "observed_at":oldest}
        return dict(self._counts[scope])
