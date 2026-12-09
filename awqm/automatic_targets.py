"""Private, bounded selections from the authenticated worker's current frames."""
from bisect import bisect_right

from .ap_detail_target import current_ap_binding


def fresh(worker, command, now, age):
    rd = worker.latest.get(command)
    if (rd is not None and worker.outcomes.get(command) is rd and rd.status == "success"
            and rd.generation == worker.generation and 0 <= now - rd.observed_at <= age):
        return rd
    return None


def current_controller(worker, key, now):
    version = fresh(worker, "show version", now, 660)
    radio = worker.field_approval
    return bool(worker.session is not None and key and radio and radio.controller == worker.controller
                and not worker.blocked and not worker.maintenance_requested and not worker.schedule.paused
                and version and radio.permits(version.data, key, now, now, version.observed_at))


def local_aps(worker, now):
    inventory = fresh(worker, "show ap database long", now, 660)
    active = fresh(worker, "show ap active details", now, 150)
    if not inventory or not active:
        return set()
    owners = {(r["name"], r["ip"]) for r in active.data if "A" in r["roles"]}
    return {r["name"] for r in inventory.data if r["switch_ip"] == worker.field_approval.ip
            and (r["name"], r["ip"]) in owners}


def window(values, cursor, limit):
    """Stable circular order after the last attempt or an unusable batch."""
    ordered = sorted(values)
    start = bisect_right(ordered, cursor) if cursor is not None else 0
    batch = ordered[start:start + limit]
    return batch + ordered[:min(start, limit - len(batch))]


def ap_targets(worker, key, now, cursor, *, prefer_busy):
    if not current_controller(worker, key, now):
        return (), cursor
    names = local_aps(worker, now)
    radio = fresh(worker, "show ap radio-summary", now, 90)
    if prefer_busy and radio:
        busy = {r["name"] for r in radio.data if r["service"]
                and all(r[k] is not None for k in ("utilization", "interference", "noise"))
                and (r["utilization"] >= 75 or r["interference"] >= 30 or r["noise"] > -80)}
        if names & busy:
            names &= busy
    # Do not multiply full inventory/peer checks by the number of registered APs.
    batch = window(names, cursor, 5)
    targets = tuple((name, binding) for name in batch
                    if (binding := current_ap_binding(worker, name, now)) is not None)
    # A page of ambiguous claims must not permanently block a later valid AP.
    if not targets and len(names) > len(batch):
        cursor = batch[-1]
    return targets, cursor
