"""Passive-only candidate evaluation. No connection, probe, alert or device command."""
from collections import deque
from dataclasses import dataclass, field
from statistics import median

from .hang_observations import ACTIVE, ASSOC, BSS, RADIO, cluster_peers, group_id, source_frame

MISSING = "H01_AP_MISSING"
RADIO_MISSING = "H02_RADIO_BSSID_MISSING"
CLIENT_DROP = "H03_CLIENT_ANOMALY"
SOURCES = (ACTIVE, RADIO, BSS, ASSOC)


@dataclass
class Baseline:
    last: float | None = None
    values: deque = field(default_factory=lambda: deque(maxlen=5))
    expected: set = field(default_factory=set)
    previous: set = field(default_factory=set)
    last_present: float | None = None
    config: tuple = ()


@dataclass
class Signal:
    reason: str
    source: str
    radio: str
    reference: object
    stage: str = "WATCH"
    consecutive: int = 0
    first: float | None = None
    last: float | None = None
    abnormal: bool | None = None

    def advance(self, bad, frame):
        if (bad != self.abnormal or self.last is None or frame.mono - self.last > 2.5 * frame.period):
            self.consecutive, self.first = 0, frame.mono
        self.abnormal, self.last = bad, frame.mono
        self.consecutive += 1
        sustained = self.consecutive >= 3 and frame.mono - self.first >= 180
        self.stage = ("SUSTAINED" if sustained else "WATCH") if bad else (
            "RECOVERED" if sustained else "RECOVERING")


class PassiveRules:
    def __init__(self):
        self.sources = {}
        self.baselines = {}
        self.signals = {}
        self.rosters = {}
        self.pending = {}
        self.names = {}

    def restore(self, states):
        # Only frozen abnormal references survive restart. Relearn normal
        # baselines and do not continue a pre-restart persistence timer.
        for record in states:
            saved = record.get("snapshot") or {}
            if saved.get("ap_name"):
                self.names[record["ap_key"]] = saved["ap_name"]
            for item in saved.get("passive_signals", ()):
                if item["reason"] in (MISSING, RADIO_MISSING, CLIENT_DROP):
                    s = Signal(**{k: item[k] for k in ("reason", "source", "radio", "reference", "stage")})
                    self.signals.setdefault(record["ap_key"], {})[(s.source, s.radio)] = s

    def reset_owner(self, owner):
        affected = set((self.rosters.get(owner) or {}))
        affected.update(k[2] for k in self.baselines if k[0] == owner)
        self.rosters.pop(owner, None)
        for identity in [key for key in self.sources if key[0] == owner]:
            self.sources.pop(identity)
        for identity in [key for key in self.baselines if key[0] == owner]:
            self.baselines.pop(identity)
        for key, (sample, _) in list(self.pending.items()):
            if owner == sample.owner or owner in (sample.peers or ()):
                del self.pending[key]
        # No observations on the other side of maintenance, reconnect or a
        # failed table may extend the consecutive interval.
        for ap in affected:
            signals = self.signals.get(ap, {})
            for signal in signals.values():
                signal.last = None

    def _payload(self, ap, frame, quality="OBSERVED", signal=None, **evidence):
        signals = self.signals.get(ap, {})
        packed = [{key: getattr(s, key) for key in ("reason", "source", "radio", "reference", "stage")}
                  for s in signals.values()]
        snap = {"detection_path": "PATH_C_PASSIVE_ONLY", "packet_stall_quality": "UNKNOWN",
                "packet_stall_reason": "NO_VERIFIED_CLIENT_PACKET_COUNTERS",
                "new_join_quality": "UNKNOWN", "ap_name": self.names.get(ap),
                "passive_signals": packed, **evidence}
        item = dict(ap_key=ap, owner_wlc_ip=frame.owner, cluster_group=group_id(frame) or "",
                    session_gen=frame.session, source_cmd=frame.source, run_id=frame.run,
                    radio_id=signal.radio if signal else "", observed_utc=frame.utc,
                    observation_quality=quality, snapshot=snap, evidence=evidence)
        if signal:
            item.update(entry_reason=signal.reason, stage=signal.stage)
            # A measured recovery of one radio/indicator cannot close other evidence.
            live = [s.stage for s in signals.values() if s.stage != "RECOVERED"]
            if live:
                item["stage"] = next(stage for stage in ("SUSTAINED", "WATCH", "RECOVERING") if stage in live)
            elif signal.stage == "RECOVERED":
                item["close_reason"] = "RECOVERED_OBSERVED"
        return item

    def _assess(self, ap, frame, reason, radio, reference, bad, **evidence):
        signals = self.signals.setdefault(ap, {})
        key = (frame.source, radio)
        s = signals.get(key)
        if s is None:
            if not bad:
                return self._payload(ap, frame, **evidence)
            s = signals[key] = Signal(reason, frame.source, radio, reference)
        old_stage = s.stage
        s.advance(bad, frame)
        result = self._payload(ap, frame, signal=s, consecutive=s.consecutive,
                               valid_duration_seconds=frame.mono - s.first, **evidence)
        if result.get("stage") != s.stage and old_stage != s.stage:
            result["event_type"] = "SOURCE_" + s.stage
        if s.stage == "RECOVERED":
            del signals[key]
            result["snapshot"]["passive_signals"] = [x for x in result["snapshot"]["passive_signals"]
                                                      if (x["source"], x["radio"]) != key]
            if not signals:
                self.signals.pop(ap)
        return result

    def evaluate(self, frame, policy):
        source_key = (frame.owner, frame.source)
        previous = self.sources.get(source_key)
        if previous and previous.session != frame.session:
            self.reset_owner(frame.owner)
            previous = None
        if previous and (frame.run == previous.run or frame.utc < previous.utc or frame.mono <= previous.mono):
            return []
        self.sources[source_key] = frame
        if not frame.complete:
            aps = set((self.rosters.get(frame.owner) or {}))
            rows = [self._payload(ap, frame, "UNKNOWN", reason=frame.reason) for ap in aps]
            self.invalidate_source(frame.owner, frame.source)
            return rows
        rows = []
        for ap, value in frame.aps.items():
            if value.name:
                self.names[ap] = value.name
        if frame.source == ACTIVE:
            rows.extend(self._roster(frame, policy))
        for ap, value in frame.aps.items():
            if value.excluded or not value.up:
                self.baselines.pop((frame.owner, frame.source, ap), None)
                rows.append(self._payload(ap, frame, "SUPPRESSED" if value.excluded else "UNKNOWN",
                                          reason="EXCLUDED_POLICY" if value.excluded else "AP_NOT_UP"))
                continue
            if frame.source == ACTIVE:
                continue
            base_key = (frame.owner, frame.source, ap)
            base = self.baselines.setdefault(base_key, Baseline())
            config = (value.config, value.radios)
            if base.last is not None and (frame.mono - base.last > 2.5 * frame.period or config != base.config):
                self.baselines[base_key] = base = Baseline()
                for s in self.signals.get(ap, {}).values():
                    if s.source == frame.source:
                        s.last = None
            base.last, base.config = frame.mono, config
            if frame.source == ASSOC and value.clients is not None:
                rows.append(self._client_count(ap, frame, base, value.clients))
            elif frame.source in (RADIO, BSS) and value.members is not None:
                rows.extend(self._members(ap, frame, base, value.members))
            else:
                rows.append(self._payload(ap, frame, "UNKNOWN", reason="SERVICE_SCOPE_UNRESOLVED"))
        return rows

    def invalidate_source(self, owner, source):
        # A BSS parse failure cannot erase an independent Association baseline.
        for k in [k for k in self.baselines if k[:2] == (owner, source)]:
            self.baselines.pop(k)
            for signal in self.signals.get(k[2], {}).values():
                if signal.source == source:
                    signal.last = None
        if source == ACTIVE:
            for ap in self.rosters.pop(owner, {}):
                signal = self.signals.get(ap, {}).get((ACTIVE, ""))
                if signal:
                    signal.last = None
            for key, (sample, _) in list(self.pending.items()):
                if owner == sample.owner or owner in (sample.peers or ()):
                    del self.pending[key]

    def _client_count(self, ap, frame, base, count):
        while base.values and frame.mono - base.values[0][0] > max(900, 5 * frame.period):
            base.values.popleft()
        signal = self.signals.get(ap, {}).get((ASSOC, ""))
        reference = signal.reference if signal else (median(v for _, v in base.values) if len(base.values) >= 5 else None)
        if reference is None or reference < 5:
            result = self._payload(ap, frame, client_count=count, baseline=reference, baseline_samples=len(base.values))
        else:
            result = self._assess(ap, frame, CLIENT_DROP, "", reference, count <= reference * 0.2,
                                  client_count=count, baseline=reference, baseline_samples=len(base.values))
        if not self.signals.get(ap):
            base.values.append((frame.mono, count))
        return result

    def _members(self, ap, frame, base, members):
        observed = set(members)
        if base.last_present is not None and frame.mono - base.last_present > 86400:
            base.expected.clear()
            base.previous.clear()
        if not self.signals.get(ap):
            base.expected.update(base.previous & observed)
        missing = base.expected - observed
        radios = {r for r, _ in missing}
        radios.update(k[1] for k in self.signals.get(ap, {}) if k[0] == frame.source)
        rows = []
        for radio in sorted(radios):
            signal = self.signals.get(ap, {}).get((frame.source, radio))
            reference = signal.reference if signal else sorted(v for r, v in missing if r == radio)
            bad = any((radio, member) not in observed for member in reference)
            rows.append(self._assess(ap, frame, RADIO_MISSING, radio, reference, bad,
                                     missing_count=sum((radio, member) not in observed for member in reference)))
        if not missing and observed:
            base.last_present = frame.mono
        base.previous = observed
        return rows or [self._payload(ap, frame, observed_members=len(observed))]

    def _roster(self, frame, policy):
        states = self.rosters.setdefault(frame.owner, {})
        previous = set(states)
        present = set(frame.aps)
        for ap, observed in frame.aps.items():
            if not observed.up or observed.excluded or not observed.radios:
                states.pop(ap, None)
                self.pending.pop((frame.owner, ap), None)
            else:
                repeats, last = states.get(ap, (0, 0))
                if frame.mono - last > 2.5 * frame.period:
                    repeats = 0
                states[ap] = (min(2, repeats + 1), frame.mono)
                self.pending.pop((frame.owner, ap), None)
        missing = set()
        for ap in previous - present:
            repeats, at = states[ap]
            if repeats >= 2 and 0 <= frame.mono - at <= 86400:
                missing.add(ap)
            else:
                states.pop(ap)
        size = len(states)
        common = (len(missing) >= policy.common_impact_min_aps and
                  (len(missing) >= policy.common_impact_abs_aps or len(missing) >= size * policy.common_impact_ratio))
        for ap in missing:
            self.pending.setdefault((frame.owner, ap), (frame, len(missing) if common else 0))
        rows = []
        for ap in present:
            if self.signals.get(ap, {}).get((ACTIVE, "")) and states.get(ap):
                rows.append(self._assess(ap, frame, MISSING, "", True, False, roster_present=True))
        for (owner, ap), (first, grouped) in list(self.pending.items()):
            if frame.owner != owner and frame.owner not in (first.peers or ()):
                continue
            owner_frame = self.sources.get((owner, ACTIVE))
            if owner_frame is None or first.peers is None or first.peers != owner_frame.peers:
                continue
            peers = [self.sources.get((node, ACTIVE)) for node in first.peers]
            if any(p is None or not p.complete or p.mono <= first.mono or
                   frame.mono - p.mono > 2.5 * p.period for p in peers):
                continue
            transferred = [p for p in peers if ap in p.aps]
            if transferred:
                if len(transferred) != 1:
                    continue
                self.signals.pop(ap, None)
                for k in [k for k in self.baselines if k[2] == ap]:
                    self.baselines.pop(k)
                row = self._payload(ap, transferred[0], previous_owner=owner, reason="OWNER_CHANGED")
                row["event_type"] = "OWNER_CHANGED"
                rows.append(row)
                self.rosters.get(owner, {}).pop(ap, None)
            elif grouped:
                # Expose scope/count in the AP summary; retain independent open
                # incidents without generating one AP incident per member.
                rows.append(self._payload(ap, owner_frame, "SUPPRESSED", reason="COMMON_WLC_IMPACT",
                                          affected_count=grouped))
            else:
                rows.append(self._assess(ap, owner_frame, MISSING, "", True, True, roster_present=False))
            del self.pending[(owner, ap)]
        for ap in missing:
            if (frame.owner, ap) in self.pending:
                rows.append(self._payload(ap, frame, "UNKNOWN", reason="PEER_POLL_PENDING"))
        emitted = {r["ap_key"] for r in rows}
        for ap in present - emitted:
            if states.get(ap):
                rows.append(self._payload(ap, frame, roster_present=True))
        return rows


class PassiveMonitor:
    """Single writer adapter shared by the desktop and service engines."""
    def __init__(self, store, targets, policy, optional=None):
        self.store, self.targets, self.policy = store, targets, policy
        self.optional = optional
        self.rules = None
        self.attempts = {}

    def accept(self, engine, name, result=None):
        worker = engine.workers[name]
        policy = self.policy()
        if not policy.enabled:
            self.rules = None
            self.attempts.clear()
            return
        from .hang_roles import confirmed_md
        proof = confirmed_md(worker.session)
        if engine.paused or worker.maintenance_requested or worker.blocked or not proof or proof[0] != self.targets[name]:
            if self.rules:
                self.rules.reset_owner(self.targets[name])
            return
        if (self.optional and result and result.command == "AP_HANG_OPTIONAL" and result.status == "success"
                and result.generation == worker.generation and result.data):
            self.store.hang.record_observations(result.data)
        now = int(engine.wall())
        incoming = [worker.outcomes[c] for c in SOURCES if c in worker.outcomes
                    and worker.outcomes[c] is not self.attempts.get((name, c))]
        if not incoming:
            return
        peers = cluster_peers(engine, name, self.targets, now)
        for reading in sorted(incoming, key=lambda r: r.observed_at):
            if not reading.run_id or reading.received_mono is None:
                if self.rules:
                    self.rules.invalidate_source(self.targets[name], reading.command)
                self.attempts[(name, reading.command)] = reading
                continue
            frame = source_frame(engine.site, self.targets[name], worker, reading, policy, now, peers)
            if self.rules is None:
                self.rules = PassiveRules()
                self.rules.restore(self.store.hang.open_states())
            try:
                observations = self.rules.evaluate(frame, policy)
                if observations:
                    incident_ids = self.store.hang.record_observations(observations)
                    if self.optional:
                        for row, incident in zip(observations, incident_ids):
                            self.optional.observe_candidate(row, incident, frame.mono)
            except Exception:
                self.rules = None
                raise
            self.attempts[(name, reading.command)] = reading
