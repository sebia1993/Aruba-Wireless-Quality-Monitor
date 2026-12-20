"""Build passive AP observations from completed source-command responses."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from fnmatch import fnmatchcase
from math import isfinite
from hashlib import sha256

from .cluster import MEMBERSHIP, MEMBERSHIP_MAX_AGE
from .collection_policy import active_base_interval
from .service_ap_scope import is_wips_model

ACTIVE = "show ap active details"
INVENTORY = "show ap database long"
RADIO = "show ap radio-summary"
BSS = "show ap bss-table"
ASSOC = "show ap association"
INTERVAL = {ACTIVE: 120, INVENTORY: 600, RADIO: 60, BSS: 300, ASSOC: 120}


@dataclass(frozen=True)
class AP:
    # None means the source cannot measure the value. An empty set is measured.
    radios: tuple = ()
    members: frozenset | None = None
    clients: int | None = None
    excluded: bool = False
    up: bool = True
    config: tuple = ()
    name: str = ""
    held_bands: frozenset = frozenset()


@dataclass(frozen=True)
class Frame:
    owner: str
    session: str
    source: str
    run: str
    utc: int
    mono: float
    period: float
    aps: dict
    complete: bool
    peers: tuple | None = None  # None means cluster scope is unknown.
    reason: str = ""


def cluster_peers(engine, name, targets, now):
    """A fresh self row names the true group. Never assume all configured WLCs are peers."""
    frame = engine.cluster_frames.get(name) or {}
    reading = (frame.get("readings") or {}).get(MEMBERSHIP)
    worker = engine.workers[name]
    if (not frame.get("connected") or not reading or reading.status != "success"
            or reading.generation != worker.generation or not 0 <= now - reading.observed_at <= MEMBERSHIP_MAX_AGE):
        return None
    members = reading.data
    aliases = getattr(engine.hang_detector, "cluster_aliases", {}) if getattr(engine, "hang_detector", None) else {}
    canonical = {str(ip): str(ip) for ip in targets.values()}
    canonical.update({ip:str(targets[slot]) for slot,ip in aliases.items() if slot in targets})
    if not any(r["type"] == "self" and canonical.get(r["address"]) == str(targets[name]) for r in members):
        return None
    if not all(r["state"] == "CONNECTED" and r["address"] in canonical for r in members):
        return None
    return tuple(sorted({canonical[r["address"]] for r in members} - {str(targets[name])}))


def group_id(frame):
    if frame.peers is None:
        return None
    return "cluster-" + sha256("|".join(sorted((frame.owner, *frame.peers))).encode()).hexdigest()[:16]


def complete(reading, worker, now, max_age):
    if (not reading or reading.status != "success" or reading.generation != worker.generation
            or not reading.run_id or reading.received_mono is None or not 0 <= now - reading.observed_at <= max_age):
        return False
    diag = reading.diagnostics or {}
    structure = diag.get("structure") or {}
    stage = structure.get("stage2") or {}
    return (diag.get("command_key") == reading.command and bool(diag.get("parser_contract"))
            and diag.get("prompt_status") == "matched" and not structure.get("prompt_truncation_suspected")
            and (diag.get("primary_footer_count") or 0) > 0 and diag.get("declared_row_count") == len(reading.data)
            and stage.get("batch_complete") is True and stage.get("dropped_row_count") == 0
            and stage.get("parsed_record_count") == len(reading.data) and not diag.get("reason_code"))



def _identity_window(worker, command, reading, now):
    """Keep a complete identity anchor for one scheduled slot plus finite grace."""
    grace = {INVENTORY: 60, ACTIVE: 30}[command]
    desktop = worker.desktop_schedule.get(command) or {}
    reported = desktop.get("interval")
    policy = worker.schedule.policy
    if type(reported) in (int, float) and isfinite(reported) and reported > 0:
        interval = reported
        # A fixed Desktop assignment can move a heavy poll to the following
        # round. Never infer freshness from a rolling next retry.
        assigned = worker._desktop_assignment(command, reading)
        if assigned is not None:
            round_interval = active_base_interval(reading.observed_at, policy) if policy else 60
            interval = max(interval, min(assigned - reading.observed_at, interval + round_interval))
    elif command in worker.schedule.polls:
        # Use the anchor's period as well at a policy boundary: the first
        # shorter-period read need not already have arrived. CPU/transport
        # deferrals and next retry times are not fresh identity evidence.
        interval = max(worker.schedule.nominal_interval(command, reading.observed_at),
                       worker.schedule.nominal_interval(command, now))
    else:
        interval = INTERVAL[command]
    return min(interval, 3600) + grace


def source_frame(site, owner, worker, reading, policy, now, peers):
    """Only the collector calls this while it owns the completed worker frame."""
    cmd = reading.command
    period = (worker.desktop_schedule.get(cmd) or {}).get("interval")
    if not period:
        poll = worker.schedule.polls.get(cmd)
        period = worker.schedule.interval(poll, worker.clock()) if poll else INTERVAL[cmd]
    period = max(1, period)
    def result(aps, valid=True, reason=""):
        return Frame(owner, worker.instance_id + ":" + str(worker.generation), cmd, reading.run_id,
                     reading.observed_at, reading.received_mono, period, aps, valid, peers, reason)

    # Only identity anchors change with cadence here. Keep independent
    # Radio/BSS validation and capture evidence unchanged.
    inv, active = (worker.outcomes.get(command) for command in (INVENTORY, ACTIVE))
    if not inv or not active:
        return result({}, False, "TABLE_OR_IDENTITY_UNAVAILABLE")
    inv_age = _identity_window(worker, INVENTORY, inv, now)
    active_age = _identity_window(worker, ACTIVE, active, now)
    max_age = {ACTIVE: active_age, RADIO: 360 if worker.schedule.mode == "safe" else 90,
               BSS: 330, ASSOC: period + 30}
    if (not complete(reading, worker, now, max_age[cmd]) or
            not complete(inv, worker, now, inv_age) or not complete(active, worker, now, active_age)):
        return result({}, False, "TABLE_OR_IDENTITY_UNAVAILABLE")
    if abs(reading.observed_at - inv.observed_at) > inv_age or abs(reading.observed_at - active.observed_at) > active_age:
        return result({}, False, "IDENTITY_TIME_SKEW")
    by_identity = {(r["name"], r["ip"]): r for r in inv.data}
    inv_macs = Counter(r["mac"] for r in inv.data)
    names = Counter(r["name"] for r in inv.data)
    active_names = Counter(r["name"] for r in active.data)
    inventory_groups = policy.exclude_ap_group_patterns
    aps, by_name = {}, {}
    for row in active.data:
        if not row["roles"]:
            return result({}, False, "OWNER_UNRESOLVED")
        if "A" not in row["roles"]:
            continue
        name, addr = row["name"], row["ip"]
        item = by_identity.get((name, addr))
        if not item or not item["mac"] or inv_macs[item["mac"]] != 1 or names[name] != 1 or active_names[name] != 1:
            return result({}, False, "IDENTITY_AMBIGUOUS")
        ap = site + ":" + item["mac"]
        by_name[name] = (ap, addr)
        group = row.get("group") or item.get("group") or ""
        excluded = is_wips_model(item.get("model")) or any(
            fnmatchcase(group.casefold(), pat.casefold()) for pat in inventory_groups)
        slots = tuple(sorted((str(r["radio_id"]), r["band"], r["channel"]) for r in row["radios"]))
        if len({s[0] for s in slots}) != len(slots):
            return result({}, False, "RADIO_IDENTITY_AMBIGUOUS")
        # Active details omits disabled and monitoring radios. Require positive
        # service evidence before learning this AP in the roster.
        up = str(item["status"]).split()[0].casefold() == "up"
        aps[ap] = AP(slots, excluded=excluded, up=up, config=(group,), name=name)
    if cmd == ACTIVE:
        return result(aps)
    related = defaultdict(list)
    for r in reading.data:
        key = r.get("ap_name", r.get("name"))
        owner_row = by_name.get(key)
        if owner_row and (cmd == ASSOC or r.get("ip") == owner_row[1]):
            related[owner_row[0]].append(r)
        elif owner_row:
            return result({}, False, "IDENTITY_AMBIGUOUS")
    excluded_modes = {mode.casefold() for mode in policy.exclude_ap_modes}
    for ap, current_ap in list(aps.items()):
        rows = related[ap]
        members, count = None, None
        nonservice = [r for r in rows if not r["service"] and
                      r["mode"].split(":")[0].rstrip("^?").casefold() in excluded_modes] if cmd == RADIO else []
        held_bands = {r["band"] for r in nonservice}
        # A complete, positively recognized non-service table covering every
        # expected band is different from a missing or unknown Radio row.
        all_excluded = bool(nonservice and len(nonservice) == len(rows) and
                            {band for _, band, _ in current_ap.radios} <= held_bands)
        if cmd == ASSOC and current_ap.radios:
            count = len({r["client_mac"] for r in rows if r["active"]})
        if cmd in (BSS, RADIO) and current_ap.radios:
            observed = set()
            for r in rows:
                if not r["service"]:
                    continue
                slots = [s[0] for s in current_ap.radios if s[1:] == (r["band"], r["channel"])]
                if len(slots) != 1:
                    observed = None
                    break
                observed.add((slots[0], r["bssid"] if cmd == BSS else ""))
            if observed is not None and len(observed) <= 256:
                members = frozenset(observed)
        aps[ap] = AP(current_ap.radios, members, count, current_ap.excluded or all_excluded,
                     current_ap.up, current_ap.config, current_ap.name, frozenset(held_bands))
    return result(aps)
