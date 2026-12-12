"""Build passive AP observations from completed source-command responses."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from fnmatch import fnmatchcase
from hashlib import sha256

from .cluster import MEMBERSHIP, MEMBERSHIP_MAX_AGE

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

    def current(command, age):
        item = worker.outcomes.get(command)
        return item if complete(item, worker, now, age) else None

    # The source and identity anchors must actually overlap, even when the
    # coordinator is catching up on more than one command in a desktop round.
    max_age = {ACTIVE: 150, RADIO: 360 if worker.schedule.mode == "safe" else 90,
               BSS: 330, ASSOC: period + 30}
    inv, active = current(INVENTORY, 660), current(ACTIVE, 150)
    if not complete(reading, worker, now, max_age[cmd]) or not inv or not active:
        return result({}, False, "TABLE_OR_IDENTITY_UNAVAILABLE")
    if abs(reading.observed_at - inv.observed_at) > 660 or abs(reading.observed_at - active.observed_at) > 150:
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
        excluded = any(fnmatchcase(group.casefold(), pat.casefold()) for pat in inventory_groups)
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
    for ap, current_ap in list(aps.items()):
        rows = related[ap]
        members, count = None, None
        held_bands = set()
        if cmd == ASSOC and current_ap.radios:
            count = len({r["client_mac"] for r in rows if r["active"]})
        if cmd in (BSS, RADIO) and current_ap.radios:
            observed = set()
            for r in rows:
                if not r["service"]:
                    # A positively observed non-service mode is not a missing service radio.
                    if cmd == RADIO and any(r["mode"].split(":")[0].rstrip("^?").casefold() == m.casefold()
                                            for m in policy.exclude_ap_modes):
                        held_bands.add(r["band"])
                    continue
                slots = [s[0] for s in current_ap.radios if s[1:] == (r["band"], r["channel"])]
                if len(slots) != 1:
                    observed = None
                    break
                observed.add((slots[0], r["bssid"] if cmd == BSS else ""))
            if observed is not None and len(observed) <= 256:
                members = frozenset(observed)
        aps[ap] = AP(current_ap.radios, members, count, current_ap.excluded,
                     current_ap.up, current_ap.config, current_ap.name, frozenset(held_bands))
    return result(aps)
