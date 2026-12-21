"""One passive source adapter for the desktop and service coordinator.

The acquisition layer owns every SSH session. This reader consumes completed
command attempts only. Never run a command to resolve an uncertain identity.
"""

from collections import Counter, defaultdict
from contextlib import ExitStack
from dataclasses import dataclass
from threading import Event

from .ap_detail_target import binding_from_physical_id
from .ap_stability_detector import evaluate
from .ap_stability_store import digest
from .collector import MAC
from .hang_roles import confirmed_md_strict
from .radio_observation_status import (
    ACTIVE_COMMAND as ACTIVE,
    INVENTORY_COMMAND as DB,
    RADIO_COMMAND as RADIO,
)
from .service_ap_scope import is_service_radio, is_monitor_radio, is_wips_model
from .storage import Store


@dataclass(frozen=True)
class Attempt:
    controller: str
    command: str
    generation: str
    key: str
    at: int
    interval: int
    due: int
    state: str
    role: str
    host: str
    epoch: str
    rows: tuple

    def valid(self, now):
        return self.state == "success" and self.at <= now <= self.due + 60

    def record(self, scope, now):
        return dict(
            controller=self.controller,
            command=self.command,
            generation=self.generation,
            at=self.at,
            scope=scope,
            interval=self.interval,
            next_due=self.due,
            state=self.state,
            role=self.role,
            ingested_at=now,
            parser_version="aos8-v2.1",
            completeness=self.state == "success",
            reason="" if self.state == "success" else self.state,
        )


def _observe(worker, cached, now):
    """Worker locks also protect SSH. A busy worker cannot advance the deadline."""
    if not worker.lock.acquire(blocking=False):
        return cached
    try:
        proof = confirmed_md_strict(worker.session)
        usable = proof and not (worker.blocked or worker.maintenance_requested or worker.schedule.paused)
        role = (
            "WLC_VERIFIED"
            if proof
            else ("MM_BLOCKED" if worker.blocked == "MM_EXCLUDED" else "ROLE_UNKNOWN")
        )
        epoch = digest(list(proof)) if proof else ""
        generation = f"{worker.instance_id}:{worker.generation}"
        result = {}
        for cmd in (DB, ACTIVE, RADIO):
            reading = worker.outcomes.get(cmd)
            if not reading or reading.generation != worker.generation:
                continue
            at, state = reading.observed_at, reading.status
            info = (worker.radio_pipeline_snapshot or {}).get("commands", {}).get(cmd, {})
            skipped = worker.protection_skips.get(cmd)
            if skipped and skipped[2] == worker.generation and skipped[0] >= at:
                at, state = skipped[:2]
            if not usable:
                state = role if not proof else "blocked"
            if state == "success" and worker.latest.get(cmd) is not reading:
                state = "POLL_INCOMPLETE"
            if state == "success" and not isinstance(reading.data, (list, tuple)):
                state = "parse_error"
            key = digest([worker.controller, cmd, generation, reading.run_id, at, state, epoch])
            previous = cached.get(cmd)
            if previous and previous.key == key:
                result[cmd] = previous
                continue
            interval = int(info.get("scheduled_interval") or worker.schedule.nominal_interval(cmd, at))
            due = int(info.get("next_due_at") or at + interval)
            if due <= at:
                due = at + interval
            result[cmd] = Attempt(
                worker.controller,
                cmd,
                generation,
                key,
                at,
                interval,
                due,
                state,
                role,
                proof[0] if proof else "",
                epoch,
                tuple(reading.data) if state == "success" else (),
            )
        return result
    finally:
        worker.lock.release()


def _gap(rows, reason, now):
    for old in rows:
        if old["state"] != "UNKNOWN" or old["reason"] != reason:
            yield dict(
                uid=old["uid"],
                site=old["site"],
                scope=old["scope"],
                controller=old["controller"],
                at=max(now, old["at"]),
                interval=old["interval"],
                invalidate=True,
                ingested_at=now,
                state="UNKNOWN",
                reason=reason,
                deadline=now,
                exclusion="POLL_INCOMPLETE",
            )


def _assemble(tx, scope, sources, now, old_rows, conflicts):
    """Resolve physical membership once per new inventory, independent of stars."""
    previous = {r["uid"]: r for r in old_rows}
    inventory = defaultdict(list)
    unresolved_names, unresolved_ips = set(), set()
    known_serials = defaultdict(list)
    for prior in old_rows:
        if prior.get("serial") and prior.get("last_valid"):
            known_serials[prior["serial"]].append(prior["uid"])
    names, addresses = defaultdict(set), defaultdict(set)
    modes = defaultdict(set)
    anchors = defaultdict(list)
    positive_names, positive_ips = set(), set()
    serials = defaultdict(set)
    site = scope["site"]
    complete = True
    for controller, frame in sources.items():
        db = frame[DB]
        for row in db.rows:
            mac = row.get("mac") or ""
            if not MAC.fullmatch(mac) or mac == "00:00:00:00:00:00" or int(mac[:2], 16) & 1:
                complete = False
                # No target can be built from a serial or a display name.
                unresolved_names.add(row.get("name"))
                if row.get("ip"):
                    unresolved_ips.add(row["ip"])
                matches = known_serials.get(row.get("serial"), [])
                key = digest([db.key, row.get("serial"), row.get("name"), row.get("ip")])
                tx.add(
                    "observations",
                    key,
                    dict(
                        scope=scope["scope"],
                        at=db.at,
                        controller=controller,
                        state="UNKNOWN",
                        reason="IDENTITY_UNRESOLVED",
                        serial=row.get("serial"),
                        uid=matches[0] if len(matches) == 1 else None,
                        name=row.get("name"),
                        coverage_id=db.key,
                    ),
                )
                continue
            uid = site + ":" + mac.lower()
            inventory[uid].append((db, row))
            names[row["name"]].add(uid)
            if row.get("ip"):
                addresses[row["ip"]].add(uid)
            if row.get("serial"):
                serials[row["serial"]].add(uid)
        for row in frame[ACTIVE].rows:
            roles = row["roles"]
            if roles == "A" or isinstance(roles, (list, tuple, set, frozenset)) and "A" in roles:
                anchors[row["name"]].append((controller, row))
            if row.get("radios") or row.get("band_radios") or "A" in (roles or ()):
                positive_names.add(row["name"])
                positive_ips.add(row["ip"])
        radio = frame.get(RADIO)
        if radio and radio.valid(now):
            for row in radio.rows:
                if is_service_radio(row):
                    modes[(row["name"], row["ip"])].add("service")
                elif is_monitor_radio(row):
                    modes[(row["name"], row["ip"])].add("excluded")
    samples = []
    for uid, claims in inventory.items():
        prior = previous.get(uid, {})
        observed = max(x.at for x, _ in claims)
        db, row = max(claims, key=lambda item: item[0].at)
        name, ip = row["name"], row.get("ip")
        owners = anchors[name]
        active = {}
        reason = ""
        move = False
        if (
            name in unresolved_names
            or ip in unresolved_ips
            or len({(r["name"], r.get("ip")) for _, r in claims}) > 1
            or len({r.get("serial") for _, r in claims if r.get("serial")}) > 1
            or len({x.controller for x, _ in claims}) != len(claims)
            or len(names[name]) != 1
            or len(addresses[ip]) > 1
            or len(serials[row.get("serial")]) > 1
            or (row.get("serial") and prior.get("serial") and prior["serial"] != row["serial"])
            or any("N" in (r.get("db_flags") or "") for _, r in claims)
        ):
            reason = "IDENTITY_UNRESOLVED"
        elif len(owners) > 1 or (owners and owners[0][1]["ip"] != ip):
            reason = "OWNER_CONFLICT"
        elif not owners and (name in positive_names or ip in positive_ips):
            reason = "ACTIVE_CONFLICT"
        elif owners:
            owner, active = owners[0]
            claim = next(((d, r) for d, r in claims if d.controller == owner), None)
            if not claim or claim[1]["state_normalized"] != "UP":
                reason = "ACTIVE_CONFLICT"
            else:
                db, row = claim
                move = bool(prior and prior["controller"] != owner)
                if any(
                    r["state_normalized"] == "DOWN"
                    and (not move or d.at > db.at or d.controller != prior.get("controller"))
                    for d, r in claims
                ):
                    reason = "OWNER_CONFLICT"
        else:
            owner = prior.get("controller")
            candidates = [
                (d, r)
                for d, r in claims
                if d.controller == owner
                or (not owner and r.get("switch_ip") and r.get("switch_ip") == d.host)
            ]
            if len(candidates) != 1 or any(r["state_normalized"] != "DOWN" for _, r in claims):
                reason = "OWNER_UNCONFIRMED"
            else:
                db, row = candidates[0]
                if row.get("switch_ip") and row["switch_ip"] != db.host:
                    reason = "OWNER_CONFLICT"
        if (
            row.get("switch_ip")
            and row["switch_ip"] != db.host
            and any(f[DB].host == row["switch_ip"] for f in sources.values())
        ):
            reason = "OWNER_CONFLICT"
        flags = row.get("db_flags") or ""
        peer_flags = set().union(*(r.get("db_flags") or "" for _, r in claims))
        if "X" in peer_flags:
            reason = "MAINTENANCE_MODE"
        classes = modes[(name, ip)]
        if any(is_wips_model(r.get("model")) for _, r in claims):
            service = "excluded"
        elif "service" in classes or active.get("radios") or active.get("band_radios"):
            service = "service"
        elif "excluded" in classes:
            service = "excluded"
        elif (
            prior.get("service") == "service"
            and (
                now - prior.get("service_at", 0) <= 7 * 86400
                # A disconnected AP has no new radio rows. Only carry an
                # uninterrupted, independently confirmed DOWN over day seven.
                or (
                    prior.get("state") == row["state_normalized"] == "DOWN"
                    and observed <= prior["deadline"]
                    and prior.get("epoch") == db.epoch
                    and prior.get("controller") == db.controller
                    and prior.get("model") == row.get("model")
                )
            )
        ):
            service = "service"
        else:
            service = "unclassified"
        if service != "service" or peer_flags.intersection("DUL") or "S" in flags:
            reason = reason or ("SERVICE_UNVERIFIED" if service != "excluded" else "OUT_OF_SCOPE")
        if reason and service != "excluded":
            complete = False
        if uid in conflicts:
            reason = "SCOPE_CONFLICT"
            complete = False
        if not prior:
            other = tx.get("watermarks", uid)
            if other and other["scope"] != scope["scope"]:
                reason = "SCOPE_CONFLICT"
        sample = dict(
            uid=uid,
            site=site,
            scope=scope["scope"],
            at=observed,
            observed_at=db.at,
            ingested_at=now,
            state="UNKNOWN" if reason else row["state_normalized"],
            name=name,
            ip=ip,
            group=row.get("group"),
            serial=row.get("serial") or prior.get("serial"),
            model=row.get("model"),
            controller=db.controller,
            generation=db.generation,
            uptime=row.get("uptime_seconds"),
            uptime_source=row.get("uptime_source"),
            uptime_verified=scope["uptime_verified"],
            db_flags=flags,
            active_flags=active.get("active_flags") or "",
            epoch=db.epoch,
            service=service,
            service_at=observed if classes or active.get("radios") else prior.get("service_at", 0),
            trusted=not reason,
            break_continuity=bool(prior and prior.get("epoch") != db.epoch and not move),
            moved=move,
            reason=reason,
            interval=db.interval,
            deadline=db.due + 60,
            coverage_id=db.key,
            exclusion="MAINTENANCE_MODE" if "X" in peer_flags else "",
        )
        samples.append(sample)
    missing = [r for uid, r in previous.items() if uid not in inventory]
    if complete and not missing:
        eligible = [s for s in samples if s["service"] == "service"]
        counts = Counter(s["controller"] for s in eligible)
        groups = Counter(s["group"] for s in eligible if s["group"])
        for s in eligible:
            s.update(controller_total=counts[s["controller"]], group_total=groups.get(s["group"]))
    else:
        for s in samples:
            s.update(controller_total=None, group_total=None)
    samples.extend(_gap(missing, "INVENTORY_MISSING", now))
    return samples


def _record_active_edges(tx, scope, sources, now, conflicts):
    """Record presence changes without interpreting a missing Active row as DOWN."""
    frames = [frame[ACTIVE] for frame in sources.values()]
    first, last = min(f.at for f in frames), max(f.at for f in frames)
    if last - first > scope["skew"]:
        return 0
    new_missing = 0
    positives = defaultdict(list)
    by_ip = defaultdict(set)
    for frame in frames:
        for item in frame.rows:
            if item.get("radios") or item.get("band_radios") or "A" in (item.get("roles") or ()):
                positives[item.get("name")].append((frame, item.get("ip")))
                by_ip[item.get("ip")].add(item.get("name"))
    known = tx.rows("watermarks", scope=scope["scope"])
    names = Counter(row.get("name") for row in known if row.get("trusted") and row.get("service") == "service")
    addresses = Counter(row.get("ip") for row in known if row.get("trusted") and row.get("service") == "service")
    for row in known:
        uid, name, ip = row["uid"], row.get("name"), row.get("ip")
        owner = sources.get(row["controller"])
        pending = row.get("active_edge")
        if (
            uid in conflicts or not owner or not row.get("trusted")
            or row.get("service") != "service" or row.get("excluded") or row.get("exclusion")
            or not ip or names[name] != 1 or addresses[ip] != 1
            or owner[DB].epoch != row.get("epoch") or owner[DB].generation != row.get("generation")
            or first <= max(row["at"], (pending or {}).get("last", 0))
            or now > row["deadline"]
        ):
            continue
        matches = positives[name]
        expected_ip = all(p == ip for _, p in matches)
        if len(matches) > 1 or not expected_ip or by_ip[ip] - {name}:
            continue
        if matches and (matches[0][0].controller != row["controller"]
                        or matches[0][0].generation != row["generation"]):
            continue  # A peer claim is not a same-owner recovery.
        if pending and pending.get("binding") != [row["controller"], row["generation"], row["epoch"]]:
            pending = None
        cadence = max(f.interval for f in frames)
        if pending and pending.get("expired"):
            if matches:
                # The first verified new presence starts a clean baseline;
                # it is not a recovery for an episode lost across a gap.
                edge = dict(pending, closed=True, expired=False, last=last)
                tx.put("watermarks", uid, dict(row, active_edge=edge))
            continue
        if pending and not pending["closed"]:
            if last > min(pending["last"] + cadence + 60, pending["expires"]):
                edge = dict(pending, expired=not matches, closed=bool(matches), last=last,
                            reason="ACTIVE_CONFIRMATION_EXPIRED")
                tx.put("watermarks", uid, dict(row, active_edge=edge))
                continue  # Do not reinterpret a sample after a gap as a recovery.
            if not matches:
                tx.put("watermarks", uid, dict(row, active_edge=dict(pending, last=last)))
                continue
            incident = pending["incident"]
            edge = {**pending, "closed": True, "last": last}
            kind = "ACTIVE_RETURN"
        else:
            if row["state"] != "UP" or matches:
                continue
            incident = digest([uid, scope["scope"], owner[ACTIVE].key])
            edge = dict(at=last, last=last, incident=incident, closed=False,
                        expires=min(row["deadline"], last + 3 * cadence + 60),
                        binding=[row["controller"], row["generation"], row["epoch"]])
            kind = "ACTIVE_MISSING"
        wrote = tx.add("events", digest([incident, kind]), dict(
            kind=kind, uid=uid, scope=scope["scope"], site=scope["site"],
            controller=row["controller"], at=last, incident=incident,
            coverage_id=owner[ACTIVE].key,
        ))
        tx.put("watermarks", uid, dict(row, active_edge=edge))
        if wrote and kind == "ACTIVE_MISSING":
            new_missing += 1
    return new_missing


class StabilityRuntime:
    def __init__(self, store):
        self.store = store
        self.cache = {}
        self.last = {}
        self.next_dispatch = 0
        self.membership = None
        self.inventory_signature = None
        self.conflicts = set()
        self.publish = None
        self.publish_connection = None
        self.inventory_rechecks = Counter()
        self.desktop_inventory_requests = {}
        self.desktop_inventory_holds = {}
        self.desktop_inventory_last = {}
        self.service_inventory_requests = {}
        self.inventory_policy_version = None

    def _cancel_inventory_requests(self, scope=None, slots=()):
        keys = tuple(self.service_inventory_requests) if scope is None else (scope,)
        for key in keys:
            pending = self.service_inventory_requests.pop(key, None)
            if pending:
                pending[1].set()
                self.inventory_rechecks["scope_cancelled"] += 1
        if scope is None:
            self.desktop_inventory_requests.clear()
            self.desktop_inventory_holds.clear()
        else:
            for slot in slots:
                self.desktop_inventory_requests.pop(slot, None)
                self.desktop_inventory_holds.pop(slot, None)

    def suspend_inventory_rechecks(self):
        """Discard optional hints while leaving regular collection untouched."""
        self._cancel_inventory_requests()

    def _advance_group(self, scope, sources, now):
        """Stage ordinary scheduler slots only after all same-scope peers qualify."""
        entries, desktop = [], []
        if not 1 <= len(sources) <= 8:
            return "scope_size"
        with ExitStack() as locks:
            for slot in sorted(sources):
                worker = self.workers.get(slot)
                if worker is None or not worker.lock.acquire(blocking=False):
                    return "worker_busy"
                locks.callback(worker.lock.release)
                frame = sources[slot]
                proof = confirmed_md_strict(worker.session)
                if (not proof or tuple(proof)[0] != frame[DB].host or worker.maintenance_requested
                        or worker.blocked or worker.schedule.paused
                        or (not worker.desktop_schedule and DB in worker.disabled)
                        or frame[DB].generation != f"{worker.instance_id}:{worker.generation}"
                        or frame[ACTIVE].generation != frame[DB].generation
                        or frame[ACTIVE].epoch != frame[DB].epoch
                        or digest(list(proof)) != frame[DB].epoch
                        or not worker.outcomes.get(DB)
                        or worker.outcomes[DB].observed_at != frame[DB].at
                        or worker.outcomes[DB].status != "success"
                        or not worker.outcomes.get(ACTIVE)
                        or worker.outcomes[ACTIVE].observed_at != frame[ACTIVE].at
                        or worker.outcomes[ACTIVE].status != "success"):
                    return "peer_unavailable"
                mono = worker.clock()
                last = mono - (now - frame[DB].at)
                deadline = mono + 60
                if worker.desktop_schedule:
                    from .ap_inventory_advance import advance_status
                    protection = worker.schedule.protection
                    status = advance_status(now, frame[DB].at, frame[DB].due, frame[DB].interval,
                        self.desktop_inventory_last.get(slot, float("-inf")),
                        healthy=(protection.effective(mono) == "normal" and protection.last_cpu is not None
                                 and protection.last_cpu < 70 and protection.budget(mono, 300) <= 90),
                        deadline=now+60)
                    if status != "accepted":
                        return status
                    desktop.append((slot, frame[DB], frame[ACTIVE]))
                    continue
                status = worker.schedule._inventory_advance_status(mono, last, deadline)
                if status != "accepted":
                    return status
                entries.append((worker.schedule, mono, last, deadline))
            if desktop:
                if entries:
                    return "mixed_scheduler"
                for slot, inv, active in desktop:
                    pending = self.desktop_inventory_requests.get(slot)
                    if pending and pending[2] >= now:
                        self.inventory_rechecks["peer_coalesced"] += 1
                        continue
                    self.desktop_inventory_holds.pop(slot, None)
                    self.desktop_inventory_requests[slot] = (inv, active, min(now+180, active.due+60))
                    self.inventory_rechecks["peer_accepted"] += 1
                return "staged"
            pending = self.service_inventory_requests.get(scope)
            if pending and pending[0] > now and not pending[1].is_set():
                return "coalesced"
            revoked = Event()
            self.service_inventory_requests[scope] = (now + 60, revoked)
            results = [s.request_inventory_advance(mono, last, deadline=deadline, revoked=revoked)
                       for s, mono, last, deadline in entries]
            if any(value != "accepted" for value in results):
                self._cancel_inventory_requests(scope)
                return "peer_unavailable"
        for value in results:
            self.inventory_rechecks[f"peer_{value}"] += 1
        return "staged"

    def _record_desktop_hold(self, scope, sources, now, reason):
        """Publish a bounded, non-runnable status for an initial admission hold."""
        if reason not in {"protected", "cooldown", "stale", "minimum_gap", "scheduled_soon"}:
            return
        ready = (
            all((worker := self.workers.get(slot)) is not None and worker.desktop_schedule
                and DB in frame and ACTIVE in frame for slot, frame in sources.items())
        )
        if not ready:
            return
        # The batch was withheld. Do not let an older hint for a peer survive
        # the new hold, and never promote this status after CPU recovery.
        self._cancel_inventory_requests(scope, sources)
        for slot, frame in sources.items():
            inventory, active = frame[DB], frame[ACTIVE]
            self.desktop_inventory_holds[slot] = (
                (inventory, active, min(now + 60, active.due + 60)), reason)

    @staticmethod
    def _desktop_request_current(worker, session, request):
        inv, active, _ = request
        current = worker.outcomes.get(DB)
        active_current = worker.outcomes.get(ACTIVE)
        proof = confirmed_md_strict(worker.session)
        return bool(proof and session is not None and getattr(worker.session, "source", None) is session
                    and worker.desktop_schedule and not worker.blocked and not worker.maintenance_requested
                    and not worker.schedule.paused and digest(list(proof)) == inv.epoch
                    and inv.generation == f"{worker.instance_id}:{worker.generation}"
                    and current and current.observed_at == inv.at and current.status == "success"
                    and active_current and active_current.observed_at == active.at
                    and active_current.status == "success")

    def _desktop_advance_status(self, worker, now, last, due, interval, deadline):
        from .ap_inventory_advance import advance_status
        protection = worker.schedule.protection
        mono = worker.clock()
        return advance_status(now, last, due, interval,
            self.desktop_inventory_last.get(worker.controller, float("-inf")),
            healthy=(protection.effective(mono) == "normal" and protection.last_cpu is not None and
                     protection.last_cpu < 70 and protection.budget(mono, 300) <= 90),
            deadline=min(deadline, now + 60))

    def desktop_inventory_status(self, worker, now):
        """A safe snapshot of one WLC's pending recheck, without consuming it."""
        request = self.desktop_inventory_requests.get(worker.controller)
        initial_hold = self.desktop_inventory_holds.get(worker.controller)
        if request is None and initial_hold:
            request, initial_reason = initial_hold
        else:
            initial_reason = None
        source = getattr(worker.session, "source", None)
        if (not request or not request[0].at <= now < request[2]
                or not self._desktop_request_current(worker, source, request)):
            return None
        inv, _, deadline = request
        status = initial_reason or self._desktop_advance_status(
            worker, now, inv.at, inv.due, inv.interval, deadline)
        return {"state":"queued" if status == "accepted" else "held",
                "reason":"active_gap" if status == "accepted" else status,
                "scheduled_at":inv.due if now < inv.due <= now + inv.interval else None}

    def take_desktop_inventory_advance(self, worker, session, now, due, last, interval):
        """Consume a bound request inside an existing Desktop CPU-first routine round."""
        request = self.desktop_inventory_requests.pop(worker.controller, None)
        if not request:
            return False
        if not self._desktop_request_current(worker, session, request):
            self.inventory_rechecks["desktop_unavailable"] += 1
            return False
        status = self._desktop_advance_status(worker, now, last, due, interval, request[2])
        if status != "accepted":
            self.inventory_rechecks[f"desktop_{status}"] += 1
            return False
        self.desktop_inventory_last[worker.controller] = now
        self.inventory_rechecks["desktop_admitted"] += 1
        return True

    def _scope(self, tx, scope, sources, now, problem):
        name = scope["scope"]
        for frame in sources.values():
            for cmd in (DB, ACTIVE):
                attempt = frame.get(cmd)
                if attempt:
                    tx.add("coverage", attempt.key, attempt.record(name, now))
        old = tx.get("peers", name, {})
        if problem:
            if old.get("state") != problem:
                evaluate(tx, _gap(tx.rows("watermarks", scope=name), problem, now), now)
                tx.put("peers", name, dict(at=now, state=problem, scope=name))
            return
        stamps = [frame[DB].at for frame in sources.values()]
        snapshot = digest([frame[DB].key for frame in sources.values()])
        if old.get("snapshot") == snapshot:
            newly_missing = _record_active_edges(tx, scope, sources, now, self.conflicts)
            # Active refreshes cannot confirm or extend DOWN. A new positive
            # claim can invalidate it without inventing a recovery.
            positives = [
                r
                for f in sources.values()
                for r in f[ACTIVE].rows
                if r.get("radios") or r.get("band_radios") or "A" in (r.get("roles") or ())
            ]
            names, ips = {r["name"] for r in positives}, {r["ip"] for r in positives}
            down = tx.rows("watermarks", scope=name, state="DOWN")
            evaluate(
                tx,
                _gap((r for r in down if r["name"] in names or r["ip"] in ips), "ACTIVE_CONFLICT", now),
                now,
            )
            if self.conflicts:
                evaluate(
                    tx,
                    _gap(
                        (r for r in tx.rows("watermarks", scope=name) if r["uid"] in self.conflicts),
                        "SCOPE_CONFLICT",
                        now,
                    ),
                    now,
                )
            return newly_missing
        if max(stamps) - min(stamps) > scope["skew"]:
            # Allow the next peer its scheduled slot. A late peer cannot
            # silently extend its own original deadline.
            if now <= max(stamps) + scope["skew"]:
                return
            evaluate(tx, _gap(tx.rows("watermarks", scope=name), "PEER_SKEW", now), now)
            tx.put("peers", name, dict(at=now, state="PEER_SKEW", scope=name))
            return
        if min(stamps) < old.get("at", 0):
            if max(stamps) < old["at"] and old.get("state") == "success":
                evaluate(tx, _gap(tx.rows("watermarks", scope=name), "CLOCK_REVERSED", now), now)
                tx.put("peers", name, dict(at=now, state="CLOCK_REVERSED", scope=name))
            return
        batch = _assemble(tx, scope, sources, now, tx.rows("watermarks", scope=name), self.conflicts)
        if (
            old and old.get("at", 0) < tx.settings().get("analysis_since", 0)
        ) or self.store.stability.problem:
            for sample in batch:
                sample["break_continuity"] = True
        evaluate(tx, batch, now)
        tx.put("peers", name, dict(at=max(stamps), scope=name, snapshot=snapshot, state="success"))

    def port_lookup(self, uid, now):
        binding = binding_from_physical_id(uid)
        for worker in self.workers.values():
            if not worker.ap_ports or not confirmed_md_strict(worker.session):
                continue
            frame = worker.validated_detail_frame(now, blocking=False)
            for (_, key), item in (frame or {}).get("d07", {}).items():
                if key == binding:
                    return dict(
                        uid=uid,
                        at=item["received_at"],
                        controller=worker.controller,
                        approved=True,
                        verified=True,
                        port_change=any(
                            p.get("counter_boundary_hint") == "reported_port_context_changed"
                            for p in item["ports"]
                        ),
                    )
        return None

    def tick(self, workers, now):
        if not isinstance(self.store, Store) or not self.store.stability.enabled:
            self.last.clear()
            self._cancel_inventory_requests()
            return
        self.workers = workers
        ledger = self.store.stability
        if not self.store.observation_writes_allowed():
            ledger.problem = "DISK_PROTECTION"
            self._cancel_inventory_requests()
            self.last.clear()
            return
        if ledger.problem:
            self._cancel_inventory_requests()
            self.last.clear()
        with ledger.read() as tx:
            policy = tx.settings()
        if self.inventory_policy_version != policy["version"]:
            self._cancel_inventory_requests()
            self.inventory_policy_version = policy["version"]
        for name, (expires, revoked) in tuple(self.service_inventory_requests.items()):
            if expires <= now or revoked.is_set():
                self.service_inventory_requests.pop(name, None)
        for slot, (request, _) in tuple(self.desktop_inventory_holds.items()):
            if request[2] <= now:
                self.desktop_inventory_holds.pop(slot, None)
        groups = []
        for scope in policy["scopes"]:
            sources = {}
            issue = ""
            for name in scope["controllers"]:
                frame = _observe(workers[name], self.cache.get(name, {}), now) if name in workers else {}
                self.cache[name] = sources[name] = frame
                for cmd in (DB, ACTIVE):
                    item = frame.get(cmd)
                    if item and item.at < policy.get("analysis_since", 0):
                        issue = "AWAITING_NEW_ATTEMPT"
                    elif not item or not item.valid(now):
                        issue = (
                            item.state
                            if item and item.state != "success"
                            else "STALE"
                            if item
                            else "PEER_MISSING"
                        )
            db_times = [f[DB].at for f in sources.values() if DB in f]
            skew_late = bool(
                db_times
                and now > max(db_times) + scope["skew"]
                and max(db_times) - min(db_times) > scope["skew"]
            )
            signature = (
                policy["version"],
                issue,
                skew_late,
                tuple(f[c].key for f in sources.values() for c in (DB, ACTIVE) if c in f),
            )
            groups.append((scope, sources, issue, signature))
        # Resolve site-wide claims before the first per-cluster transaction.
        # Refresh the index only on receipt, expiry or a scope change.
        index_key = (
            policy["version"],
            tuple(
                (n, f[DB].key)
                for _, src, _, _ in groups
                for n, f in src.items()
                if DB in f and f[DB].valid(now)
            ),
        )
        if index_key != self.inventory_signature:
            seen = {}
            conflicts = set()
            for scope, sources, _, _ in groups:
                for frame in sources.values():
                    if DB not in frame or not frame[DB].valid(now):
                        continue
                    for r in frame[DB].rows:
                        if r.get("mac"):
                            uid = scope["site"] + ":" + r["mac"].lower()
                            if seen.setdefault(uid, scope["scope"]) != scope["scope"]:
                                conflicts.add(uid)
            if conflicts != self.conflicts:
                self.last.clear()
            self.inventory_signature = index_key
            self.conflicts = conflicts
        if self.membership != policy["scopes"]:
            membership = {(s["site"], s["scope"], c) for s in policy["scopes"] for c in s["controllers"]}
            with ledger.write() as tx:
                if tx.settings() != policy:
                    return
                withdrawn = (
                    r
                    for r in tx.rows("watermarks")
                    if (r["site"], r["scope"], r["controller"]) not in membership
                )
                evaluate(
                    tx, (dict(g, service="excluded") for g in _gap(withdrawn, "SCOPE_REMOVED", now)), now
                )
            self.membership = policy["scopes"]
        for scope, sources, issue, signature in groups:
            if issue or signature[2]:
                self._cancel_inventory_requests(scope["scope"], sources)
            if signature == self.last.get(scope["scope"]):
                continue
            with ledger.write() as tx:
                if tx.settings() != policy:
                    return
                if ledger.problem:
                    # Invalidate the last assessment before examining the cache.
                    # A new sample from this pulse can still set a fresh baseline.
                    marks = tx.rows("watermarks", scope=scope["scope"])
                    gaps = (
                        dict(gap, at=mark["at"])
                        for mark in marks
                        for gap in _gap([mark], "STORAGE_GAP", now)
                    )
                    evaluate(tx, gaps, now)
                new_missing = self._scope(tx, scope, sources, now, issue)
            if new_missing:
                self.inventory_rechecks["observed_ap_requests"] += new_missing
                self.inventory_rechecks["scope_requests"] += 1
                decision = self._advance_group(scope["scope"], sources, now)
                self._record_desktop_hold(scope["scope"], sources, now, decision)
                self.inventory_rechecks[decision] += 1
            self.last[scope["scope"]] = signature
        if now >= self.next_dispatch:
            from .ap_stability_actions import dispatch

            dispatch(ledger, now, publish=self.publish, port_lookup=self.port_lookup,
                     publish_connection=self.publish_connection)
            self.next_dispatch = now + 10
        ledger.problem = ""
