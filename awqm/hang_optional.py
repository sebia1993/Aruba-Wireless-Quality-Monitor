"""Contracts for field-qualified optional observations on an admitted MD.

No vendor field map ships as verified. An adapter must supply a verified
scope and normalized observations before any optional evidence can be used.
"""
from collections import deque
from dataclasses import dataclass, field, replace
from hashlib import sha256
import re
from threading import RLock


PATH_A = "PATH_A_BULK_FAIL"
PATH_B = "PATH_B_TARGETED"
PATH_C = "PATH_C_PASSIVE_ONLY"
DEMOTED = "PATH_A_AUTO_DEMOTED"
NOISE = {"STEERING", "LOAD_BALANCE", "LOW_RSSI", "CLIENT_CREDENTIAL"}
CANDIDATE = {"AP_TIMEOUT", "RESOURCE", "UNKNOWN_REJECTION"}
COMMON = {"AAA", "DHCP", "DNS"}


def verified_failure_request(base, *, ap_name=None, wired_mac=None, mac_syntax=False, quoted_names=False):
    """Render only the attested form; never execute a free-form target or grammar."""
    if base not in {"show ap debug association-failure", "show ap remote debug association-failure"}:
        raise ValueError("FAILURE_COMMAND_UNVERIFIED")
    if wired_mac and mac_syntax:
        if not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", wired_mac):
            raise ValueError("TARGET_MAC_INVALID")
        return f"{base} wired-mac {wired_mac.lower()}"
    if ap_name is None:
        if wired_mac:
            raise ValueError("TARGET_SYNTAX_UNVERIFIED")
        return base
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", ap_name):
        if (not quoted_names or not re.fullmatch(r"[A-Za-z0-9][ A-Za-z0-9_.-]{0,63}", ap_name)
                or ap_name.endswith(" ")):
            raise ValueError("TARGET_NAME_UNSAFE")
        ap_name = '"' + ap_name + '"'
    return f"{base} ap-name {ap_name}"


class ExecutedTargetTimeout(TimeoutError):
    """The verified adapter has sent this target command and timed out awaiting its reply."""
    def __init__(self, run_id, target, session):
        super().__init__("TARGET_COMMAND_TIMEOUT")
        self.run_id, self.target, self.session = run_id, target, session


class EligibilityLost(Exception):
    """Local authorization/identity changed before dispatch; no query was executed."""


@dataclass(frozen=True)
class Approval:
    owner: str
    key: str
    build: str
    scope: str
    revision: str
    expires: int
    bulk: bool = False
    targeted: bool = False
    bulk_opt_in: bool = False
    target_opt_in: bool = False
    idle_recurrence: bool = False
    count_recurrence: bool = False
    bulk_syntax: str = ""
    targeted_syntax: str = ""
    mac_syntax: bool = False
    quoted_names: bool = False
    opt_epoch: str = ""
    approved_target_aps: tuple[str, ...] = ()

    def binding(self):
        return sha256(repr(self).encode()).hexdigest()

    def path(self, policy, proof, build, utc, demoted):
        if (not policy.enabled or proof != (self.owner, self.key) or not self.scope or not self.revision
                or not self.build or self.build != build or utc >= self.expires):
            return PATH_C
        if self.bulk and self.bulk_syntax and self.bulk_opt_in and policy.allow_bulk_assoc_failure and not demoted:
            return PATH_A
        if self.targeted and self.targeted_syntax and self.target_opt_in and policy.allow_targeted_detail:
            return PATH_B
        return PATH_C


@dataclass(frozen=True)
class FailureRow:
    ap: str
    radio: str
    bssid: str
    client_token: str
    ssid: str
    reason: str
    idle: int | None = None
    counter: int | None = None
    stable_id: str = ""

    def identity(self):
        return self.ap, self.radio, self.bssid, self.client_token, self.reason, self.stable_id


@dataclass(frozen=True)
class FailureTable:
    owner: str
    session: str
    scope: str
    run: str
    utc: int
    duration: float
    byte_count: int
    row_count: int
    rows: tuple
    status: str = "complete"
    target: str | None = None


class FailureEvidence:
    """One baseline per current session and scope, with an explicit persistent demotion latch."""
    def __init__(self, is_demoted, demote):
        self.is_demoted, self.demote = is_demoted, demote
        self.tables = {}
        self.seen = {}
        self.common_impacts = {}

    def common_impact(self,owner,ap,session,binding,ssids,*,at,now):
        # Only a fresh independently emitted multi-AP shared-service receipt
        # may override a local packet pattern. No inference from absence.
        for label in ssids:
            value=self.common_impacts.get((owner,ap,label))
            if value and value[0]==(binding,session) and 0<=now-value[1]<=150 and abs(at-value[1])<=150:
                return True
        return False

    def ingest(self, approval, policy, proof, build, table, current, open_aps):
        """current maps (physical AP, actual radio, BSSID) to confirmed Up.

        Receiving a fresh report never establishes a failure time on the device.
        The caller commits resulting events to the single writer.
        """
        if table.owner != approval.owner or not table.run:
            return []
        slot = (table.owner, approval.revision)
        mode = approval.path(policy, proof, build, table.utc, self.is_demoted(*slot))
        targeted = table.target is not None
        if targeted:
            if (not approval.targeted or not approval.target_opt_in or not policy.allow_targeted_detail
                    or mode == PATH_C or table.target not in open_aps):
                return []
        elif mode != PATH_A:
            return []
        key = (table.owner, table.target)
        if (table.status != "complete" or table.scope != approval.scope or not table.session
                or not 0 <= table.duration <= policy.bulk_fail_max_sec
                or not 0 <= table.byte_count <= policy.bulk_fail_max_bytes
                or table.row_count != len(table.rows) or not 0 <= table.row_count <= policy.bulk_fail_max_rows):
            if not targeted:
                self.demote(*slot, "SCOPE_OR_COST_UNVERIFIED")
            self.tables.pop(key, None)
            return []
        records = {row.identity(): row for row in table.rows}
        if len(records) != len(table.rows) or any(targeted and row.ap != table.target for row in table.rows):
            if not targeted:
                self.demote(*slot, "FAILURE_TABLE_AMBIGUOUS")
            self.tables.pop(key, None)
            return []
        context = (approval.binding(), table.session, table.scope)
        old = self.tables.get(key)
        if old and old[0] == context and (table.run == old[1] or table.utc <= old[2]):
            return []
        # Never accept a reappearing row/event after output rotation. Bind a
        # stable event ID within the observed AP/Radio/BSSID, not to mutable
        # reason text. These keys are local only and are never serialized.
        continuing = old is not None and old[0] == context
        history = old[4] if continuing else set()
        id_history = old[5] if continuing else set()
        unstable_counters = old[6].copy() if continuing else set()
        prior = old[3] if continuing else None

        def attachment(row):
            return row.ap, row.radio, row.bssid

        by_id = {}
        for row in table.rows:
            if row.stable_id:
                by_id.setdefault((*attachment(row), row.stable_id), []).append(row)
        keys = set(by_id)
        if max(len(history | records.keys()), len(id_history | keys)) > policy.bulk_fail_max_rows * 2:
            if not targeted:
                self.demote(*slot, "FAILURE_IDENTITY_HISTORY_FULL")
            self.tables.pop(key, None)
            return []
        self.tables[key] = (context, table.run, table.utc, records,
                            history | records.keys(), id_history | keys, unstable_counters)
        if prior is None:
            return []
        events = []
        emitted_ids = set()
        for identity, row in records.items():
            prev = prior.get(identity)
            if (prev is not None and prev.counter is not None and
                    (row.counter is None or row.counter < prev.counter)):
                unstable_counters.add(identity)
            if not current.get(attachment(row)) or not row.client_token or row.reason not in CANDIDATE | COMMON:
                continue
            quantity = None
            if row.stable_id:
                stable = (*attachment(row), row.stable_id)
                duplicates = by_id[stable]
                if (stable in id_history or stable in emitted_ids or
                        any(other.client_token != row.client_token for other in duplicates)):
                    continue
                # Shared-service evidence takes priority over a local symptom
                # when the same attempt appears more than once.
                if row.reason not in COMMON and any(other.reason in COMMON for other in duplicates):
                    continue
                emitted_ids.add(stable)
                quantity = ("event", 1)
                repeated = False
            else:
                fresh = prev is None and identity not in history
                counter_rise = (approval.count_recurrence and prev is not None and row.counter is not None
                                and prev.counter is not None and 0 <= prev.counter < row.counter)
                idle_restart = (approval.idle_recurrence and prev is not None and row.idle is not None
                                and prev.idle is not None and 0 <= row.idle < prev.idle)
                repeated = counter_rise or idle_restart
                if not (fresh or repeated):
                    continue
                if counter_rise and identity not in unstable_counters and row.counter < 2**64:
                    quantity = ("delta", row.counter-prev.counter)
            fingerprint = sha256(repr((table.owner, context, identity, row.counter if repeated else None,
                                        row.idle if repeated else None)).encode()).digest()
            if fingerprint in self.seen and table.utc - self.seen[fingerprint] <= 900:
                continue
            self.seen[fingerprint] = table.utc
            events.append((row, quantity))
        self.seen = {k: t for k, t in self.seen.items() if 0 <= table.utc - t <= 900}
        affected = {}
        group_clients = {}
        ap_clients = {}
        quantities = {}
        local_reasons = {}
        for row, quantity in events:
            if row.reason in COMMON:
                group = row.ssid,row.reason
                affected.setdefault(group,set()).add(row.ap)
                group_clients.setdefault(group,set()).add(row.client_token)
            else:
                scope = attachment(row)
                ap_clients.setdefault(scope,set()).add(row.client_token)
                quantities.setdefault(scope,[]).append(quantity)
                local_reasons.setdefault(scope[:2],set()).add(row.reason)
        # Only newly attributed, current, independently verified failures
        # spanning multiple physical APs may establish shared-service scope.
        # Keep evidence local and short-lived; never publish the SSID/AP keys.
        self.common_impacts={key:value for key,value in self.common_impacts.items()
                             if 0<=table.utc-value[1]<=150}
        if not targeted:
            for (ssid,reason),aps in affected.items():
                if len(aps)<2:continue
                for ap in aps:
                    if len(self.common_impacts)>=32768:break
                    self.common_impacts[table.owner,ap,ssid]=((approval.binding(),table.session),table.utc)
        grouped = set()
        local_groups = {}
        for scope in ap_clients:
            local_groups.setdefault(scope[:2], []).append(scope)
        local_emitted = set()
        result = []
        for row, _ in events:
            group = (row.ssid, row.reason)
            ap, radio = row.ap, row.radio
            measurements = {}
            reason = row.reason
            if reason in COMMON:
                if len(affected[group]) < 2 or group in grouped:
                    continue
                grouped.add(group)
                # A shared service group has its own durable identity, independent of
                # result ordering, the participating APs and the per-session client salt.
                ap = "service-group:"+sha256(repr((table.owner,*group)).encode()).hexdigest()
                radio = ""
                measurements["distinct_clients"] = len(group_clients[group])
            else:
                key = (ap, radio)
                if key in local_emitted:
                    continue
                local_emitted.add(key)
                # One durable event per AP/radio/run. Counts remain separate for
                # each BSSID; the anonymous order applies to this run ONLY.
                # Never persist raw BSSID, client tokens or event identifiers.
                scopes=sorted(local_groups[key])
                measurements["observed_bssid_count"]=len(scopes)
                measurements["distinct_clients"]=len(set().union(*(ap_clients[scope] for scope in scopes)))
                reasons=local_reasons[key]
                reason=next(r for r in ("AP_TIMEOUT","RESOURCE","UNKNOWN_REJECTION") if r in reasons)
                if len(scopes)<=64:
                    counts=[]
                    for scope in scopes:
                        clients=ap_clients[scope]
                        observations=quantities[scope]
                        counts_row={"distinct_clients":len(clients)}
                        if all(q is not None for q in observations):
                            modes={q[0] for q in observations}
                            if modes=={"event"} or (modes=={"delta"} and len(observations)==len(clients)):
                                count=sum(q[1] for q in observations)
                                if len(clients)<=count<2**64:
                                    counts_row["failed_attempts"]=count
                        counts.append(counts_row)
                    measurements["attachment_counts"]=counts
                    if len(counts)==1:
                        measurements.update(counts[0])
                else:
                    # Preserve aggregate evidence, but never imply the bounded
                    # per-attachment detail is complete above its storage limit.
                    measurements["attachment_counts_incomplete"]=True
            result.append(dict(ap_key=ap, radio_id=radio, owner_wlc_ip=table.owner,
                               session_gen=table.session, run_id=table.run, observed_utc=table.utc,
                               source_cmd="targeted-association-failure" if targeted else "bulk-association-failure",
                               observation_quality="OBSERVED", stage="WATCH", entry_reason="WLC_ASSOC_FAILURE",
                               event_type="WLC_ASSOC_FAILURE",
                               diag_class="COMMON_SERVICE" if reason in COMMON else "UNKNOWN",
                               evidence={"reason":reason,
                                         "affected_count":len(affected.get(group, ())) or 1,
                                         "detection_path":PATH_B if targeted else PATH_A,
                                         **measurements}))
        return result


@dataclass
class Investigation:
    incident: str
    owner: str
    ap: str
    session: str
    revision: str
    created: float
    steps: deque
    attempts: int = 0
    last: dict = field(default_factory=dict)


class OptionalSlots:
    """Reserve a bounded optional slot at the end of an existing worker turn.

    This planner owns no SSH session. A field adapter must perform the same
    admission/target check immediately before executing its catalog command.
    """
    def __init__(self):
        self.queue = {}
        self.active = {}
        self.reading = {}
        self.stops = {}
        self.cooldown = {}
        self.last_slot = {}
        self.lock = RLock()

    def enqueue(self, incident, owner, ap, session, revision, now, profile, *, recent_activity=False, supported=None):
        plans = {"JOIN": ("targeted_failure", "radio_stats", "radio_stats"),
                 # A baseline plus observed movement plus three valid flat
                 # intervals needs five separate receipts. The existing
                 # eight-attempt/15-minute/CPU budgets remain unchanged.
                 "DATA": ("client_table",) * 5 + ("radio_stats",) * 2 if recent_activity else
                         ("radio_stats", "targeted_failure"),
                 "UPLINK": ("port_status",) * 3, "CRASH": ("crash_info",)}
        with self.lock:
            self._expire(now)
            jobs = self.queue.setdefault(owner, deque())
            crash = profile == "CRASH"
            cooldown_key = (owner,incident,"crash") if crash else (owner,incident)
            if (profile not in plans or len(jobs) >= 20 or cooldown_key in self.cooldown
                    or any(j.incident == incident and (not crash or j.steps[0] == "crash_info") for j in jobs)
                    or (not crash and owner in self.active and self.active[owner].incident == incident)):
                return False
            steps = deque(s for s in plans[profile] if supported is None or s in supported)
            if not steps:
                return False
            job = Investigation(incident, owner, ap, session, revision, now, steps)
            if profile == "CRASH":
                jobs.appendleft(job)
            else:
                jobs.append(job)
            return True

    def _stop(self, job, reason, step=None):
        missing = step or (job.steps[0] if job.steps else None)
        if missing:
            key = (job.owner, job.incident, job.session, job.created, reason)
            self.stops[key] = (job.ap, missing)
            if len(self.stops) > 1024:
                self.stops.pop(next(iter(self.stops)))

    def cancel(self, owner, reason="INVESTIGATION_STOPPED"):
        with self.lock:
            for job in self.queue.pop(owner, ()):
                self._stop(job, reason)
            job = self.active.pop(owner, None)
            if job:
                self._stop(job, reason)
            if owner in self.reading:
                job, step = self.reading[owner]
                self._stop(job, reason, step)

    def flush_stops(self, store, owner):
        with self.lock:
            pending = {key: value for key, value in self.stops.items() if key[0] == owner}
        if pending:
            store.record_investigation_stops(pending)
            with self.lock:
                for key, value in pending.items():
                    if self.stops.get(key) == value:
                        del self.stops[key]

    def stop_read(self, owner, reason, now):
        with self.lock:
            if owner not in self.reading:
                return
            job, step = self.reading[owner]
            self._stop(job, reason, step)
            if self.active.get(owner) is job:
                del self.active[owner]
            self.cooldown[(owner, job.incident)] = now + 600

    def reserve_bulk(self, owner, now, protection, policy):
        with self.lock:
            if (owner in self.reading or owner in self.active or self.queue.get(owner)
                    or now - self.last_slot.get(owner, -1e12) < 60
                    or protection.effective(now) != "normal" or protection.last_cpu is None
                    or protection.last_cpu >= 70):
                return None
            timeout = min(10, policy.bulk_fail_max_sec, 10 - protection.budget(now, 60, True),
                          150 - protection.budget(now, 300))
            if timeout < 1:
                return None
            self.last_slot[owner] = now
            return timeout

    def _expire(self, now):
        for owner, jobs in self.queue.items():
            for job in jobs:
                if now - job.created >= 900:
                    self._stop(job, "INVESTIGATION_EXPIRED")
                    self.cooldown[(owner, job.incident)] = now + 600
            self.queue[owner] = deque(j for j in jobs if 0 <= now - j.created < 900)
        for owner, job in list(self.active.items()):
            if now - job.created >= 900:
                self._stop(job, "INVESTIGATION_EXPIRED")
                self.cooldown[(owner, job.incident)] = now + 600
                del self.active[owner]
        self.cooldown = {key: end for key, end in self.cooldown.items() if now < end}

    def reserve(self, owner, session, revision, now, protection, permits, *, has_priority_work=False,
                hold_until_reply=False):
        with self.lock:
            self._expire(now)
            if (owner in self.reading or has_priority_work or protection.effective(now) != "normal" or protection.last_cpu is None
                    or protection.last_cpu >= 70 or now - self.last_slot.get(owner, -1e12) < 60):
                return None
            seconds = min(10 - protection.budget(now, 60, True), 150 - protection.budget(now, 300))
            if seconds < 1:
                return None
            jobs = self.queue.get(owner)
            preempt = jobs and jobs[0].steps[0] == "crash_info" and owner in self.active
            if preempt:
                job = jobs.popleft()
            else:
                job = self.active.get(owner)
                if job is None:
                    if not jobs or len(self.active.keys() | self.reading.keys()) >= 2:
                        return None
                    job = self.active[owner] = jobs.popleft()
            step = job.steps[0]
            if job.session != session or job.revision != revision or not permits(job, step):
                self._stop(job, "INVESTIGATION_SCOPE_CHANGED")
                self.cooldown[(owner, job.incident)] = now + 600
                if not preempt:
                    self.active.pop(owner, None)
                return None
            if now - job.last.get(step, -1e12) < (120 if step == "port_status" else 60):
                return None
            self.last_slot[owner] = job.last[step] = now
            job.attempts += 1
            job.steps.popleft()
            if hold_until_reply:
                # The final step may leave the queue before its reply arrives.
                # Other WLC workers must still count this AP against the fleet cap.
                self.reading[owner] = (job, step)
            if preempt or not job.steps or job.attempts >= 8:
                if job.attempts >= 8 and job.steps:
                    self._stop(job, "INVESTIGATION_ATTEMPT_LIMIT")
                if not preempt:
                    self.active.pop(owner, None)
                cooldown_key = (owner,job.incident,"crash") if step == "crash_info" else (owner,job.incident)
                self.cooldown[cooldown_key] = now + 600
            return job.ap, step, min(10, seconds, 900 - (now - job.created))


def target_timeout_evidence(requests, owner, ap, session, normal_before, normal_after, peer_response):
    if not (normal_before and normal_after and peer_response):
        return None
    eligible = sorted({(run, at) for run, at, node, target, epoch, status in requests
                       if node == owner and target == ap and epoch == session and status == "TARGET_TIMEOUT"})
    return ("H05_TARGET_TIMEOUT" if any(a[0] != b[0] and abs(a[1] - b[1]) >= 60
                                         for a in eligible for b in eligible) else None)


class OptionalRuntime:
    """Run only a site-verified decoder/command adapter on an existing serial worker.

    The adapter is a trusted build dependency, never loaded from configuration.
    Field evidence, the resulting reason map and approved wire grammar must be
    provided before the application can construct one for a real installation.
    """
    def __init__(self, adapter, policy):
        from .hang_packets import PacketStalls
        from .hang_support import DetailEvidence
        self.adapter, self.policy = adapter, policy
        self.slots = OptionalSlots()
        self.failures = FailureEvidence(adapter.is_demoted, adapter.demote)
        self.packets = PacketStalls()
        self.support = DetailEvidence()
        self.cached_support = DetailEvidence()
        self.results_lock = RLock()
        self.timeouts = {}
        self.bindings = {}
        self.packet_rosters = {}
        self.packet_incidents = {}
        self.report_cursors = {}
        self.crash_runs = {}

    def target_approval(self, worker, proof):
        from .hang_roles import confirmed_md_strict
        policy = self.policy()
        if (not policy.enabled or not policy.allow_targeted_detail or worker.blocked
                or worker.maintenance_requested or not proof or confirmed_md_strict(worker.session) != proof):
            return None
        approval = self.adapter.approval(proof[0])
        if (not approval or not approval.targeted or not approval.target_opt_in or not approval.targeted_syntax
                or approval.path(policy,proof,self.adapter.verified_build(worker),worker.wall(),
                                 self.adapter.is_demoted(proof[0],approval.revision)) == PATH_C):
            return None
        return approval

    def observe_candidate(self, row, incident, now, *, worker, proof, approval=None):
        crash = row.get("event_type") == "CRASH_EDGE" and row.get("evidence",{}).get("crash_transition") == "N_TO_Y"
        if (not incident or not proof or row.get("diag_class") == "COMMON_SERVICE" or row.get("owner_wlc_ip") != proof[0]
                or row.get("session_gen") != f"{worker.instance_id}:{worker.generation}"
                or not crash and (not row.get("entry_reason") or row.get("stage") != "WATCH")
                or row.get("evidence",{}).get("reason") == "COMMON_WLC_IMPACT"):
            return
        approval = approval or self.target_approval(worker,proof)
        if not approval:
            return
        ap,session = row["ap_key"],row["session_gen"]
        supported = {step for step in self.adapter.supported_steps(approval)
                     if self.adapter.target_permits(worker,incident,ap,step,session)}
        if not supported:
            return
        profile = "JOIN"
        if crash:
            run = row.get("run_id")
            if not run or "crash_info" not in supported:
                return
            profile = "CRASH"
            key = (proof[0],session,ap,run)
            if key in self.crash_runs:
                return
        elif row["entry_reason"] == "H03_CLIENT_ANOMALY" or row.get("symptom_type") == "DATA_STALL":
            profile = "DATA"
        recent = (profile == "DATA" and self.adapter.has_prior_packet_activity(proof[0],ap,session) is True)
        queued = self.slots.enqueue(incident,proof[0],ap,session,approval.binding(),now,profile,
                                    recent_activity=recent,supported=supported)
        if queued and crash:
            self.crash_runs = {k:t for k,t in self.crash_runs.items() if 0 <= now-t < 900}
            if len(self.crash_runs) >= 1024:
                self.crash_runs.pop(next(iter(self.crash_runs)))
            self.crash_runs[key] = now
        if queued:
            return True
        with self.slots.lock:
            active = self.slots.active.get(proof[0])
            return ((proof[0],incident) in self.slots.cooldown or active is not None and active.incident == incident
                    or any(j.incident == incident for j in self.slots.queue.get(proof[0],())))

    def reconcile_reports(self, store, worker, proof, now):
        owner, session = proof[0], f"{worker.instance_id}:{worker.generation}"
        previous = self.report_cursors.get(owner)
        if previous and previous[0] == session and 0 <= now-previous[3] < 5:
            return
        approval = self.target_approval(worker,proof)
        if not approval:
            self.report_cursors[owner] = (session,None,0,now,{})
            return
        binding = approval.binding()
        utc = worker.wall()
        cursor, pending = 0, {}
        if previous and previous[:2] == (session,binding):
            cursor = previous[2]
            pending = {key:r for key,r in previous[4].items() if 0 <= utc-r["created_utc"] < 900}
        if len(pending) < 32:
            for report in store.recent_reports(owner,session,cursor,utc,32-len(pending)):
                cursor = report["action_id"]
                pending[cursor] = report
        eligible = self.adapter.open_targets(owner) if pending else set()
        for key,report in list(pending.items()):
            row = dict(ap_key=report["ap_key"],owner_wlc_ip=owner,session_gen=session,stage="WATCH",
                       entry_reason="OPERATOR_REPORT",symptom_type=report["symptom_type"])
            if (row["ap_key"] not in eligible or
                    self.observe_candidate(row,report["incident_id"],now,worker=worker,proof=proof,approval=approval)):
                del pending[key]
        self.report_cursors[owner] = (session,binding,cursor,now,pending)

    def cached_crash_edges(self, worker, proof, reading):
        """Accept only an admitted field decoder's normalized markers from an existing receipt."""
        from .hang_support import DetailSample
        from itertools import islice
        decoder = getattr(self.adapter,"cached_crash_markers",None)
        if (not callable(decoder) or not reading or reading.status != "success" or not reading.run_id
                or reading.received_mono is None or reading.generation != worker.generation):
            return []
        approval = self.target_approval(worker,proof)
        if not approval or "crash_info" not in self.adapter.supported_steps(approval):
            return []
        session = f"{worker.instance_id}:{worker.generation}"
        open_aps = self.adapter.open_targets(proof[0])
        if not open_aps:
            return []
        rows = []
        for s in islice(decoder(worker,reading,open_aps),128):
            if (not isinstance(s,DetailSample) or not s.verified or not s.context or s.source != "crash_marker"
                    or (s.owner,s.session,s.run,s.utc,s.mono) !=
                       (proof[0],session,reading.run_id,reading.observed_at,reading.received_mono)
                    or not 0 <= worker.wall()-s.utc <= 150 or s.ap not in open_aps):
                continue
            with self.results_lock:
                row = self.cached_support.observe(replace(s,context=approval.binding()+":"+s.context))
            if row:
                rows.append(row)
        return rows if self.target_approval(worker,proof) == approval else []

    def confirm_timeouts(self, frame):
        from .hang_observations import ACTIVE, RADIO
        if not frame.complete or frame.source not in (ACTIVE, RADIO):
            return []
        results = []
        with self.results_lock:
            for key, attempts in list(self.timeouts.items()):
                owner, ap, session, binding = key
                if owner != frame.owner:
                    continue
                policy, approval = self.policy(), self.adapter.approval(owner)
                if (frame.session != session or frame.mono-attempts[-1][1] > 300 or not policy.enabled
                        or not policy.allow_targeted_detail or not approval or not approval.target_opt_in
                        or approval.binding() != binding or ap not in self.adapter.open_targets(owner)
                        or callable(getattr(type(self.adapter),"target_frame_permits",None))
                        and not self.adapter.target_frame_permits(frame,ap)):
                    del self.timeouts[key]
                    continue
                target = frame.aps.get(ap)
                if (frame.source != RADIO or not 0 < frame.mono - attempts[-1][1] <= 150
                        or not target or not target.up or target.excluded):
                    continue
                # RADIO frames with a verified, active service row prove that
                # another AP responded on this owner/session. Inventory slots,
                # excluded bands and unmeasured entries do not prove a response.
                healthy_peer = any(
                    key != ap and peer.up and not peer.excluded and peer.members
                    and any((slot, "") in peer.members and band not in peer.held_bands
                            for slot, band, _ in peer.radios)
                    for key, peer in frame.aps.items()
                )
                if target_timeout_evidence(attempts, owner, ap, session, True, True, healthy_peer):
                    results.append(dict(ap_key=ap, owner_wlc_ip=owner, session_gen=session, source_cmd=frame.source,
                                        run_id=frame.run, observed_utc=frame.utc, observation_quality="OBSERVED",
                                        entry_reason="H05_TARGET_TIMEOUT", stage="WATCH",
                                        evidence={"reason":"TARGET_TIMEOUT_WITH_HEALTHY_WLC",
                                                  "independent_attempts":len(attempts)}))
                    del self.timeouts[key]
        return results

    def still_allowed(self, worker, scope):
        from .hang_roles import confirmed_md_strict
        proof = confirmed_md_strict(worker.session)
        if not scope or not proof or worker.maintenance_requested or worker.blocked:
            return False
        binding, step, target = scope
        approval, policy = self.adapter.approval(proof[0]), self.policy()
        if not approval or approval.binding() != binding:
            return False
        mode = approval.path(policy, proof, self.adapter.verified_build(worker), worker.wall(),
                             self.adapter.is_demoted(proof[0], approval.revision))
        if step == "bulk_failure":
            return mode == PATH_A and self.adapter.bulk_scope_ready(worker)
        return (mode != PATH_C and policy.allow_targeted_detail and approval.target_opt_in
                and target in self.adapter.open_targets(proof[0])
                and (not callable(getattr(type(self.adapter),"target_result_permits",None))
                     or self.adapter.target_result_permits(worker,target)))

    def current_packet_impact(self,worker,ap):
        """Local read model only; never enqueue or perform an optional query."""
        from .hang_roles import confirmed_md_strict
        from .hang_impact_matrix import packet_impact_projection
        proof=confirmed_md_strict(worker.session)
        if not proof or type(ap) is not str:
            return None
        try:
            approval=self.target_approval(worker,proof)
            mapping=getattr(type(self.adapter),"packet_impact_bindings",None)
            if (approval is None or ap not in approval.approved_target_aps or not callable(mapping)
                    or "client_table" not in self.adapter.supported_steps(approval)):
                return None
            binding=approval.binding()
            scope=(binding,"client_table",ap)
            if not self.still_allowed(worker,scope):
                return None
            session=f"{worker.instance_id}:{worker.generation}"
            now=int(worker.wall())
            with self.results_lock:
                if self.bindings.get(proof[0])!=binding:
                    return None
                roster=self.adapter.packet_impact_bindings(worker,ap)
                if type(roster) is not tuple or not 0<len(roster)<=256:
                    return None
                if any(type(row) is not tuple or len(row)!=5 for row in roster):
                    return None
                receipt=self.packets.cohorts.get((proof[0],ap))
                if self.packet_rosters.get((proof[0],ap))!=(binding,session,roster):
                    return None
                expected=frozenset((row[0],row[3]) for row in roster)
                if (receipt is None or receipt[0]!=session or receipt[3]!=expected
                        or len(expected)!=len(roster) or not 0<=now-receipt[2]<=150):
                    return None
                _,run,at,_=receipt
                policy=self.policy()
                shared=frozenset(row[2] for row in roster if approval.bulk_opt_in and policy.allow_bulk_assoc_failure
                    and not self.adapter.is_demoted(proof[0],approval.revision)
                    and self.failures.common_impact(proof[0],ap,session,binding,
                        {row[2]},at=at,now=now))
                result=packet_impact_projection(self.packets,tuple(row[:4] for row in roster),
                    owner=proof[0],ap=ap,session=session,run=run,at=at,
                    now=now,minimum=policy.h03_min_active_clients,shared_ssids=shared)
                if (result is None or self.adapter.packet_impact_bindings(worker,ap)!=roster
                        or not self.still_allowed(worker,scope) or session!=f"{worker.instance_id}:{worker.generation}"):
                    return None
                axes={(row[0],row[1]):row[4] for row in roster}
                return {"impact":result["impact"],"cells":[{"band":row["band"],
                    "channel":axes[row["radio"],row["band"]],"ssid":row["ssid"],"state":row["state"]}
                    for row in result["cells"]],"at":at}
        except (OSError,ValueError,TypeError,KeyError,AttributeError):
            return None

    def passive_hold_reason(self,worker,proof,ap):
        # A new observation may precede the creation of an incident/queue.
        # Use only the real adapter's non-dispatching reason projection.
        describe=getattr(type(self.adapter),"target_hold_reason",None)
        return self.adapter.target_hold_reason(worker,proof,ap) if callable(describe) else None

    def wait_reasons(self, worker, proof):
        owner = proof[0]
        with self.slots.lock:
            jobs = list(self.slots.queue.get(owner, ()))
            if owner in self.slots.active:
                jobs.append(self.slots.active[owner])
            if not jobs:
                return {}
            approval, policy = self.adapter.approval(owner), self.policy()
            if (not approval or not approval.target_opt_in or not policy.allow_targeted_detail
                    or approval.path(policy, proof, self.adapter.verified_build(worker), worker.wall(),
                                     self.adapter.is_demoted(owner, approval.revision)) == PATH_C):
                return {}
            now, protection = worker.clock(), worker.schedule.protection
            level = protection.effective(now)
            if level == "unknown":
                reason = "CPU_UNKNOWN"
            elif level != "normal" or protection.last_cpu >= 70:
                reason = "CPU_PROTECTED"
            elif protection.budget(now,60,True) >= 10 or protection.budget(now,300) >= 150:
                reason = "WLC_BUDGET"
            elif now - self.slots.last_slot.get(owner, -1e12) < 60:
                reason = "SLOT_INTERVAL"
            else:
                reason = "QUEUED"
            return {j.ap:reason for j in jobs if j.revision == approval.binding() and 0 <= now-j.created < 900
                    and j.session == f"{worker.instance_id}:{worker.generation}"}

    def idle_turn(self, worker):
        from .hang_roles import confirmed_md_strict
        from .hang_packets import PacketSample,PacketCohort
        from .hang_support import DetailSample
        from .worker import Reading
        policy = self.policy()
        proof = confirmed_md_strict(worker.session)
        if proof is None:
            return None
        owner, _ = proof
        if not policy.enabled or not (policy.allow_bulk_assoc_failure or policy.allow_targeted_detail):
            self.slots.cancel(owner, "INVESTIGATION_DISABLED")
            return None
        now, utc = worker.clock(), int(worker.wall())
        approval = self.adapter.approval(owner)
        if (approval is None or not policy.enabled or worker.maintenance_requested or worker.blocked
                or worker.schedule.paused or worker.jobs.pending(utc)):
            self.slots.cancel(owner)
            return None
        build = self.adapter.verified_build(worker)
        mode = approval.path(policy, proof, build, utc, self.adapter.is_demoted(owner, approval.revision))
        if mode == PATH_C:
            self.slots.cancel(owner)
            return None
        session = f"{worker.instance_id}:{worker.generation}"
        prot = worker.schedule.protection
        def permits(job, step):
            return (approval.targeted and approval.target_opt_in and policy.allow_targeted_detail
                    and self.adapter.target_permits(worker, job.incident, job.ap, step, session))
        reservation = self.slots.reserve(owner, session, approval.binding(), now, prot, permits, hold_until_reply=True)
        incident = None
        if reservation:
            target, step, timeout = reservation
            with self.slots.lock:
                pending = self.slots.reading.get(owner)
                if pending is not None:
                    incident = pending[0].incident
        elif mode == PATH_A:
            if not self.adapter.bulk_scope_ready(worker):
                return None
            timeout = self.slots.reserve_bulk(owner, now, prot, policy)
            if timeout is None:
                return None
            target, step = None, "bulk_failure"
        else:
            return None
        # No other work can dispatch on this worker while it is in idle_turn.
        # Check revocation after queue selection and again in the admitted SSH wrapper.
        try:
            if (confirmed_md_strict(worker.session) != proof or self.policy() != policy
                    or self.adapter.approval(owner) != approval or worker.maintenance_requested):
                self.slots.cancel(owner)
                return None
            wire = None
            if step == "bulk_failure":
                wire = verified_failure_request(approval.bulk_syntax)
            elif step == "targeted_failure":
                if approval.mac_syntax:
                    mac = ":".join(target.rsplit(":",6)[-6:])
                    wire = verified_failure_request(approval.targeted_syntax,wired_mac=mac,mac_syntax=True)
                else:
                    name = self.adapter.verified_ap_name(worker,target)
                    if not name:
                        return None
                    wire = verified_failure_request(approval.targeted_syntax,ap_name=name,
                                                    quoted_names=approval.quoted_names)
            if (target is not None and callable(getattr(type(self.adapter),"target_result_permits",None))
                    and not self.adapter.target_result_permits(worker,target)):
                raise EligibilityLost("HANG_SITE_TARGET_SCOPE_INVALID")
            table = self.adapter.read_verified(worker, step, target, timeout, wire_command=wire)
        except EligibilityLost:
            self.slots.stop_read(owner, "INVESTIGATION_SCOPE_CHANGED", now)
            return None
        except (TimeoutError, PermissionError, OSError) as exc:
            if self.adapter.approval(owner) != approval or self.policy() != policy:
                return None
            if step == "bulk_failure":
                self.adapter.demote(owner, approval.revision, "FAILURE_TABLE_UNAVAILABLE")
            elif isinstance(exc, PermissionError):
                self.slots.stop_read(owner, "INVESTIGATION_PERMISSION_DENIED", now)
            elif (isinstance(exc, ExecutedTargetTimeout) and exc.target == target and target
                  and exc.session == session and exc.run_id):
                from .hang_observations import ACTIVE, RADIO, complete
                if any(complete(worker.outcomes.get(cmd), worker, utc, age)
                       for cmd, age in ((ACTIVE,150),(RADIO,90))):
                    with self.results_lock:
                        rows = self.timeouts.setdefault((owner, target, session, approval.binding()), deque(maxlen=8))
                        rows.append((exc.run_id, now, owner, target, session, "TARGET_TIMEOUT"))
            return None
        finally:
            if reservation:
                with self.slots.lock:
                    self.slots.reading.pop(owner, None)
            prot.account(now, worker.clock(), True)
        scope = (approval.binding(), step, target)
        if self.policy() != policy or not self.still_allowed(worker, scope):
            return None
        if table.owner != owner or table.session != session or not table.run:
            return None
        with self.results_lock:
            if self.bindings.get(owner) != scope[0]:
                self.bindings[owner] = scope[0]
                for cache in (self.failures.tables,self.failures.common_impacts,self.packets.samples,self.packets.open,self.packets.shared,self.packets.controls,self.packets.cohorts,self.packet_rosters,self.packet_incidents,self.support.last):
                    for key in [k for k in cache if k[0] == owner]:
                        del cache[key]
            if isinstance(table, FailureTable):
                if table.target != target:
                    return None
                events = self.failures.ingest(approval, policy, proof, build, table,
                                              self.adapter.current_bssids(worker), self.adapter.open_targets(owner))
            elif type(table) is PacketCohort and step=="client_table" and table.ap==target:
                self.packets.cohorts.pop((owner,target),None)
                previous_roster=self.packet_rosters.get((owner,target))
                mapping=getattr(type(self.adapter),"packet_impact_bindings",None)
                if (not callable(mapping) or target not in approval.approved_target_aps
                        or "client_table" not in self.adapter.supported_steps(approval)
                        or type(table.utc) is not int or not 0<=int(worker.wall())-table.utc<=150):
                    return None
                roster=self.adapter.packet_impact_bindings(worker,target)
                if (type(roster) is not tuple or not 1<=len(roster)<=256
                        or any(type(r) is not tuple or len(r)!=5 or any(type(x) is not str or not x for x in r[:4])
                               for r in roster)):
                    return None
                expected=frozenset((r[0],r[3]) for r in roster)
                current=self.adapter.current_bssids(worker)
                if (len(expected)!=len(roster) or any(current.get((target,radio,bss)) is not True for radio,bss in expected)
                        or self.adapter.packet_impact_bindings(worker,target)!=roster or not self.still_allowed(worker,scope)):
                    return None
                shared={r[2] for r in roster if approval.bulk_opt_in and policy.allow_bulk_assoc_failure
                        and not self.adapter.is_demoted(owner,approval.revision)
                        and self.failures.common_impact(owner,target,session,scope[0],
                            {r[2]},at=table.utc,now=int(worker.wall()))}
                shared_scopes=frozenset((r[0],r[3]) for r in roster if r[2] in shared)
                previous_incident=self.packet_incidents.get((owner,target))
                checker=getattr(type(self.adapter),"packet_incident_transition",None)
                changed=False
                if callable(checker):
                    local_unresolved=any(key[:2]==(owner,target) for key in self.packets.open)
                    if self.adapter.packet_incident_transition(owner,target,session,previous_incident,incident,
                            require_operator_close=local_unresolved) is not True:
                        return None
                    changed=previous_incident is not None and previous_incident!=incident
                if (owner,target) not in self.packet_rosters and len(self.packet_rosters)>=32768:
                    return None
                events=self.packets.observe_cohort(table,expected,policy.h03_min_active_clients,
                        radio_error=self.adapter.has_verified_radio_error,
                        data_failure=self.adapter.has_confirmed_data_failure,shared_scopes=shared_scopes,new_incident=changed,
                        reset_history=(previous_roster is not None and previous_roster!=(scope[0],session,roster))
                        or (previous_roster is None and any(key[:2]==(owner,target) for key in self.packets.samples)))
                if events is None:return None
                # A label/channel remap with the same BSSID cannot relabel a
                # prior packet cohort. Keep the exact admitted chart roster.
                if (owner,target) not in self.packet_rosters and len(self.packet_rosters)>=32768:
                    self.packets.cohorts.pop((owner,target),None)
                    return None
                self.packet_rosters[owner,target]=(scope[0],session,roster)
                if callable(checker):self.packet_incidents[owner,target]=incident
            elif isinstance(table, PacketSample) and step == "client_table" and table.ap == target:
                # A cohort-capable adapter must prove the entire current chart.
                # Reject singleton output without dropping the last valid roster
                # or changing its baselines. A later remap still resets evidence.
                if (callable(getattr(type(self.adapter),"packet_impact_bindings",None))
                        or (owner,target) in self.packet_rosters):
                    self.packets.cohorts.pop((owner,target),None)
                    return None
                confirmation = self.adapter.current_bssids(worker).get((table.ap, table.radio, table.bssid))
                if not confirmation:
                    return None
                self.packets.cohorts.pop((owner,target),None)
                self.packet_rosters.pop((owner,target),None)
                record = self.packets.observe(table, policy.h03_min_active_clients,
                      independent_radio_error=self.adapter.has_verified_radio_error(table) is True,
                      confirmed_data_failure=self.adapter.has_confirmed_data_failure(table) is True)
                events = [record] if record else []
            elif isinstance(table, DetailSample) and table.ap == target and table.source == step:
                if target not in self.adapter.open_targets(owner):
                    return None
                record = self.support.observe(table)
                events = [record] if record else []
            else:
                return None
        return Reading("AP_HANG_OPTIONAL", "success", table.utc, events, generation=worker.generation,
                       run_id=table.run, received_mono=worker.clock(), hang_scope=scope)
