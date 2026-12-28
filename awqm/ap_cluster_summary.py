"""Summarize one authorized AP projection without re-reading each cluster."""
from collections import Counter, defaultdict


class ClusterSummary:
    """Count each physical AP once per applicable scope, before paging."""

    def __init__(self, scope, controllers, records, collection):
        self.rows = []
        self._by_slot = defaultdict(list)
        allowed = scope.slots
        fresh = {}
        if collection.get("available") and not collection.get("paused"):
            stopped = collection.get("stopped_at", {})
            paused = collection.get("paused_controllers", ())
            for slot, item in controllers.items():
                stamp = item.get("last_radio_success_at")
                if (slot in allowed and slot not in paused and item.get("observation_status") == "observed"
                        and type(stamp) is int and stamp > stopped.get(slot, 0) and stamp <= scope.at):
                    fresh[slot] = stamp
            # Some publication formats carry committed rows without controller telemetry.
            for ap in records:
                slot = ap["controller"]
                if slot in controllers or slot not in allowed or slot in paused:
                    continue
                for radio in ap["_radios"]:
                    stamp = radio.get("observed_at")
                    if (radio.get("_review_current") and radio.get("controller") == slot and
                            type(stamp) is int and stopped.get(slot, 0) < stamp <= scope.at):
                        fresh[slot] = max(fresh.get(slot, 0), stamp)

        def add(key, kind, name, slots, *, stale=False):
            members = list(dict.fromkeys(s for s in slots if s in allowed))
            if not members:
                return
            times = [fresh[s] for s in members if s in fresh]
            row = dict(id=key, kind=kind, name=name, controllers=members,
                       controller_count=len(members), collected=len(times),
                       observed_at=min(times, default=None), stale=stale,
                       all=0, normal=0, review=0, unknown=0, by_reason=Counter(),
                       complete=not stale and len(times)==len(members))
            self.rows.append(row)
            for slot in members:
                self._by_slot[slot].append(row)

        aliases = defaultdict(list)
        for group in scope.groups:
            aliases[frozenset(group["controllers"])].append(group["name"])
        held = {g["id"] for g in scope.retained_groups}
        for index, group in enumerate((*scope.observed_groups, *scope.retained_groups), 1):
            labels = aliases[frozenset(group["controllers"])]
            label = labels[0] if len(labels)==1 else f"관측 클러스터 {index}"
            add("rf:"+group["id"], "observed", label, group["controllers"], stale=group["id"] in held)
        # These are alternative scopes, not components to add to the RF total.
        for group in scope.groups:
            add("group:"+group["id"], "manual", group["name"], group["controllers"])
        add("standalone", "standalone", "단독 WLC", scope.standalone)
        add("unconfirmed", "unconfirmed", "소속 미확인", (slot for slot, _ in scope.unconfirmed))

    def observe(self, row, status, reason):
        for group in self._by_slot.get(row["controller"], ()):
            group["all"] += 1
            category = "unknown" if group["stale"] else status
            group[category] += 1
            if category == "review":
                group["by_reason"][reason] += 1
            elif category == "unknown":
                group["complete"] = False
