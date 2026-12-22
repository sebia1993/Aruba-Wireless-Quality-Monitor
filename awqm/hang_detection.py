"""Passive-only candidate evaluation. No connection, probe, alert or device command."""
from collections import deque
from dataclasses import dataclass, field, replace
from hashlib import sha256
from statistics import median
import sqlite3

from .hang_observations import ACTIVE, ASSOC, BSS, RADIO, cluster_peers, group_id, source_frame

MISSING = "H01_AP_MISSING"
RADIO_MISSING = "H02_RADIO_BSSID_MISSING"
CLIENT_DROP = "H03_CLIENT_ANOMALY"
SOURCES = (ACTIVE, RADIO, BSS, ASSOC)
BASELINE_SAMPLE_COUNT = 5
CONTINUITY_PERIODS = 2.5


@dataclass
class Baseline:
    slot_bands: dict = field(default_factory=dict)
    samples: int = 0
    last: float | None = None
    values: deque = field(default_factory=lambda: deque(maxlen=BASELINE_SAMPLE_COUNT))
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
    owner: str = ""
    config: tuple = ()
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


@dataclass
class CommonGroup:
    anchor: str
    identifier: str
    members: set
    recovery: list = field(default_factory=list)


class PassiveRules:
    def __init__(self):
        self.sources = {}
        self.baselines = {}
        self.signals = {}
        self.rosters = {}
        self.pending = {}
        self.names = {}
        self.common = {}
        self.absent_since = {}

    def restore(self, states):
        # Only frozen abnormal references survive restart. Relearn normal
        # baselines and do not continue a pre-restart persistence timer.
        for record in states:
            saved = record.get("snapshot") or {}
            if saved.get("ap_name"):
                self.names[record["ap_key"]] = saved["ap_name"]
            for item in saved.get("passive_signals", ()):
                if item["reason"] in (MISSING, RADIO_MISSING, CLIENT_DROP):
                    s = Signal(**{k: item[k] for k in ("reason", "source", "radio", "reference", "stage")},
                               owner=item.get("owner", record.get("owner_wlc_ip", "")),
                               config=tuple(item.get("config", ())))
                    self.signals.setdefault(record["ap_key"], {})[(s.source, s.radio)] = s

    def correlate_detail(self, row):
        if row.get("entry_reason") != "H04_RADIO_ERROR":
            return row
        ap, radio, owner = row["ap_key"], row["radio_id"], row["owner_wlc_ip"]
        for source in (RADIO, BSS):
            signal = self.signals.get(ap, {}).get((source,radio))
            frame = self.sources.get((owner,source))
            if (signal and signal.reason == RADIO_MISSING and signal.stage == "SUSTAINED"
                    and frame and frame.complete and frame.session == row["session_gen"]
                    and frame.run != row["run_id"] and 0 <= row["observed_utc"]-frame.utc <= frame.period
                    and ap in frame.aps and frame.aps[ap].up and not frame.aps[ap].excluded):
                return {**row, "stage":"SUSPECTED", "diag_class":"AP03",
                        "evidence":{**row["evidence"],"corroborating_source":source,
                                    "corroborating_run":frame.run}}
        return row

    def reset_owner(self, owner):
        affected = set((self.rosters.get(owner) or {}))
        affected.update(k[2] for k in self.baselines if k[0] == owner)
        self.rosters.pop(owner, None)
        self.common.pop(owner, None)
        self.absent_since.pop(owner, None)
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
        packed = [{key: getattr(s, key) for key in ("reason","source","radio","reference","stage","owner","config")}
                  for s in signals.values()]
        snap = {"detection_path": "PATH_C_PASSIVE_ONLY", "packet_stall_quality": "UNKNOWN",
                "packet_stall_reason": "NO_VERIFIED_CLIENT_PACKET_COUNTERS",
                "new_join_quality": "UNKNOWN", "ap_name": self.names.get(ap),
                "passive_signals": packed, **evidence}
        source_name = {ACTIVE:"active", RADIO:"radio", BSS:"bss", ASSOC:"association"}.get(frame.source)
        if source_name:
            base = self.baselines.get((frame.owner,frame.source,ap))
            count = (self.rosters.get(frame.owner,{}).get(ap,(0,))[0] if frame.source == ACTIVE
                     else base.samples if base else 0)
            snap["source_sample_counts"] = {source_name:count if quality == "OBSERVED" and frame.complete else 0}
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
        signals = self.signals.get(ap, {})
        key = (frame.source, radio)
        s = signals.get(key)
        current_ap = frame.aps.get(ap)
        config = () if not current_ap else tuple(current_ap.config)
        if s is None:
            if not bad:
                return self._payload(ap, frame, **evidence)
            self.signals[ap] = signals
            s = signals[key] = Signal(reason, frame.source, radio, reference,
                                      owner=frame.owner, config=config)
        elif (s.owner and s.owner != frame.owner) or (s.config and config and s.config != config):
            s.last = None
            return self._payload(ap, frame, "UNKNOWN", reason="SOURCE_CONTEXT_CHANGED")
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
        if frame.source != ACTIVE:
            # Retire missing physical identities when the source is complete.
            # Their incident headers remain in SQLite until explicit resolution.
            for k in [k for k in self.baselines if k[:2] == source_key and k[2] not in frame.aps]:
                self.baselines.pop(k)
        for ap, value in frame.aps.items():
            if value.name:
                self.names[ap] = value.name
        if frame.source == ACTIVE:
            rows.extend(self._roster(frame, policy))
        for ap, value in frame.aps.items():
            if value.excluded or not value.up:
                if value.excluded:
                    # An explicit policy exclusion invalidates every passive
                    # baseline for this owner's physical AP, not just this table.
                    for source in SOURCES:
                        self.baselines.pop((frame.owner, source, ap), None)
                    signals = self.signals.get(ap, {})
                    for key, signal in tuple(signals.items()):
                        if signal.owner == frame.owner:
                            signals.pop(key)
                    if not signals:
                        self.signals.pop(ap, None)
                    self.rosters.get(frame.owner, {}).pop(ap, None)
                    self.pending.pop((frame.owner, ap), None)
                    self.absent_since.get(frame.owner, {}).pop(ap, None)
                else:
                    self.baselines.pop((frame.owner, frame.source, ap), None)
                rows.append(self._payload(ap, frame, "SUPPRESSED" if value.excluded else "UNKNOWN",
                                          reason="EXCLUDED_POLICY" if value.excluded else "AP_NOT_UP"))
                continue
            if frame.source == ACTIVE:
                continue
            base_key = (frame.owner, frame.source, ap)
            base = self.baselines.setdefault(base_key, Baseline())
            config = (value.config, value.radios)
            changed = False
            if base.config:
                old_group, old_slots = base.config
                by_slot = {r[0]:r[1:] for r in old_slots}
                changed = old_group != value.config or any(
                    r[0] in by_slot and r[1:] != by_slot[r[0]] for r in value.radios)
                if frame.source == ASSOC:
                    changed |= old_slots != value.radios
            if base.last is not None and (frame.mono - base.last > CONTINUITY_PERIODS * frame.period or changed):
                self.baselines[base_key] = base = Baseline()
                for s in self.signals.get(ap, {}).values():
                    if s.source == frame.source:
                        s.last = None
            base.last, base.config = frame.mono, config
            if frame.source == ASSOC and value.clients is not None:
                base.samples = min(2**31-1,base.samples+1)
                rows.append(self._client_count(ap, frame, base, value.clients))
            elif frame.source in (RADIO, BSS) and value.members is not None:
                base.samples = min(2**31-1,base.samples+1)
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
            self.absent_since.pop(owner, None)
            self.common.pop(owner, None)
            for ap in self.rosters.pop(owner, {}):
                signal = self.signals.get(ap, {}).get((ACTIVE, ""))
                if signal:
                    signal.last = None
            for key, (sample, _) in list(self.pending.items()):
                if owner == sample.owner or owner in (sample.peers or ()):
                    del self.pending[key]

    def _client_count(self, ap, frame, base, count):
        # The baseline is bounded to five consecutive observations. Its oldest
        # member may be five legal sample gaps behind the new reading, not
        # merely five ideal scheduler slots behind it.
        horizon = BASELINE_SAMPLE_COUNT * CONTINUITY_PERIODS * frame.period
        while base.values and frame.mono - base.values[0][0] > horizon:
            base.values.popleft()
        signal = self.signals.get(ap, {}).get((ASSOC, ""))
        reference = signal.reference if signal else (median(v for _, v in base.values) if len(base.values) >= BASELINE_SAMPLE_COUNT else None)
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
        value = frame.aps[ap]
        base.slot_bands.update((slot,band) for slot,band,_ in value.radios)
        service_slots = {slot for slot,_ in observed}
        held = {slot for slot,band in base.slot_bands.items() if band in value.held_bands} - service_slots
        if base.last_present is not None and frame.mono - base.last_present > 86400:
            base.expected.clear()
            base.previous.clear()
        if not self.signals.get(ap):
            base.expected.update(base.previous & observed)
        missing = {(slot,member) for slot,member in base.expected-observed if slot not in held}
        radios = {r for r, _ in missing}
        radios.update(k[1] for k in self.signals.get(ap, {}) if k[0] == frame.source)
        rows = []
        for radio in held:
            signal = self.signals.get(ap,{}).get((frame.source,radio))
            if signal:
                signal.last = None
        for radio in sorted(radios-held):
            signal = self.signals.get(ap, {}).get((frame.source, radio))
            reference = signal.reference if signal else sorted(v for r, v in missing if r == radio)
            bad = any((radio, member) not in observed for member in reference)
            rows.append(self._assess(ap, frame, RADIO_MISSING, radio, reference, bad,
                                     missing_count=sum((radio, member) not in observed for member in reference)))
        if not missing and observed:
            base.last_present = frame.mono
        base.previous = observed
        if rows:
            return rows
        if held and not observed:
            return [self._payload(ap,frame,"SUPPRESSED",reason="RADIO_MODE_EXCLUDED")]
        return [self._payload(ap, frame, observed_members=len(observed))]

    def _roster(self, frame, policy):
        states = self.rosters.setdefault(frame.owner, {})
        previous = set(states)
        present = set(frame.aps)
        absent_since = self.absent_since.setdefault(frame.owner, {})
        for ap, observed in frame.aps.items():
            absent_since.pop(ap, None)
            if not observed.up or observed.excluded or not observed.radios:
                states.pop(ap, None)
                self.pending.pop((frame.owner, ap), None)
            else:
                repeats, last = states.get(ap, (0, 0))
                if frame.mono - last > 2.5 * frame.period:
                    repeats = 0
                states[ap] = (min(2**31-1, repeats + 1), frame.mono)
                self.pending.pop((frame.owner, ap), None)
        missing = set()
        for ap in previous - present:
            repeats, at = states[ap]
            if repeats >= 2 and 0 <= frame.mono - at <= 86400:
                missing.add(ap)
                absent_since.setdefault(ap, frame.mono)
            else:
                states.pop(ap)
                absent_since.pop(ap,None)
                self.pending.pop((frame.owner,ap),None)
        size = len(states)
        # Pending peer grace needs timestamps, scope and run identity, not an
        # historical copy of every AP in each of many asynchronous frames.
        receipt = replace(frame, aps={})
        for ap in missing:
            k = (frame.owner, ap)
            prior = self.pending.get(k)
            if prior is None or prior[0].peers != receipt.peers:
                self.pending[k] = (receipt, size)
        rows = []
        confirmed = {}
        for ap in present:
            if self.signals.get(ap, {}).get((ACTIVE, "")) and states.get(ap):
                rows.append(self._assess(ap, frame, MISSING, "", True, False, roster_present=True))
        for (owner, ap), (first, prior_size) in list(self.pending.items()):
            if frame.owner != owner and frame.owner not in (first.peers or ()):
                continue
            owner_frame = self.sources.get((owner, ACTIVE))
            if owner_frame is None or first.peers is None or first.peers != owner_frame.peers:
                continue
            if frame.mono - owner_frame.mono > 2.5 * owner_frame.period:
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
                for node in (owner, transferred[0].owner):
                    for source in SOURCES:
                        self.baselines.pop((node, source, ap), None)
                row = self._payload(ap, transferred[0], previous_owner=owner, reason="OWNER_CHANGED")
                row["event_type"] = "OWNER_CHANGED"
                rows.append(row)
                self.rosters.get(owner, {}).pop(ap, None)
                self.absent_since.get(owner, {}).pop(ap, None)
            else:
                confirmed.setdefault((owner, first.run, prior_size), []).append(ap)
            del self.pending[(owner, ap)]
        for (owner, run, prior_size), members in confirmed.items():
            owner_frame = self.sources[(owner, ACTIVE)]
            radio = self.sources.get((owner, RADIO))
            # Use the 60-second nominal floor when a comparable effective
            # Radio period has not yet been observed.
            window = 2 * (radio.period if radio and radio.complete else 60)
            existing = self.common.get(owner)
            same_window = [ap for ap in members if
                           (existing and ap in existing.members)
                           or owner_frame.mono - self.absent_since[owner][ap] <= window]
            count = len(same_window)
            grouped = count >= policy.common_impact_min_aps and (
                count >= policy.common_impact_abs_aps or count >= prior_size * policy.common_impact_ratio)
            if grouped:
                bundle = self.common.setdefault(owner, CommonGroup(min(same_window),
                    sha256(f"{owner}|{run}".encode()).hexdigest()[:20], set(same_window)))
                bundle.recovery.clear()
                bundle.members.update(same_window)
                for ap in same_window:
                    row = self._payload(ap, owner_frame, "OBSERVED" if ap == bundle.anchor else "SUPPRESSED",
                                        reason="COMMON_WLC_IMPACT", affected_count=count,
                                        prior_service_aps=prior_size, common_group=bundle.identifier)
                    if ap == bundle.anchor:
                        row.update(entry_reason=MISSING, stage="WATCH")
                    rows.append(row)
            for ap in set(members) - (set(same_window) if grouped else set()):
                if existing and ap in existing.members:
                    rows.append(self._payload(ap, owner_frame, "SUPPRESSED", reason="COMMON_WLC_IMPACT",
                                              common_group=existing.identifier, affected_count=len(existing.members)))
                else:
                    rows.append(self._assess(ap, owner_frame, MISSING, "", True, True, roster_present=False))
        for ap in missing:
            if (frame.owner, ap) in self.pending:
                rows.append(self._payload(ap, frame, "UNKNOWN", reason="PEER_POLL_PENDING"))
        emitted = {r["ap_key"] for r in rows}
        for ap in present - emitted:
            if states.get(ap):
                rows.append(self._payload(ap, frame, roster_present=True))
        bundle = self.common.get(frame.owner)
        if bundle and all(ap in present and ap in states for ap in bundle.members):
            if bundle.recovery and frame.mono - bundle.recovery[-1] > 2.5 * frame.period:
                bundle.recovery.clear()
            bundle.recovery.append(frame.mono)
            done = len(bundle.recovery) >= 3 and frame.mono - bundle.recovery[0] >= 180
            row = self._payload(bundle.anchor, frame, reason="COMMON_ROSTER_PRESENT",
                                affected_count=len(bundle.members), common_group=bundle.identifier)
            row.update(entry_reason=MISSING, stage="RECOVERED" if done else "RECOVERING")
            if done:
                row["close_reason"] = "RECOVERED_OBSERVED"
                self.common.pop(frame.owner)
            rows.append(row)
        elif bundle:
            bundle.recovery.clear()
        retained = set(self.signals)
        for roster in self.rosters.values():
            retained.update(roster)
        for node_frame in self.sources.values():
            retained.update(node_frame.aps)
        self.names = {ap: name for ap, name in self.names.items() if ap in retained}
        return rows


class PassiveMonitor:
    """Single writer adapter shared by the desktop and service engines."""
    def __init__(self, store, targets, policy, optional=None):
        from .hang_support import DetailEvidence
        self.store, self.targets, self.policy = store, targets, policy
        self.ledger = None
        self.admitted = set()
        self.support = DetailEvidence()
        self.optional = optional
        self.cluster_aliases = {}
        self.rules = None
        self.attempts = {}
        self.alert_publish = None

    def suspend(self):
        if self.ledger is not None:
            for owner in self.admitted:
                if self.optional:
                    self.optional.slots.cancel(owner)
                    self.optional.slots.flush_stops(self.ledger, owner)
                self.ledger.invalidate_owner(owner)
        self.admitted.clear()

    def resume(self):
        from .hang_store import HangStore
        self.ledger = HangStore.resume_if_installed(self.store)

    def _connection_links(self, rows, worker, proof, now):
        """Use only existing, exact same-session, confirmed physical AP Down evidence."""
        from .ap_stability_store import digest
        from .hang_roles import confirmed_md_strict

        ledger = getattr(self.store, "stability", None)
        if not ledger or not ledger.enabled or not proof or confirmed_md_strict(worker.session) != proof:
            return {}
        generation = f"{worker.instance_id}:{worker.generation}"
        epoch = digest(list(proof))
        controller = worker.controller
        links = {}
        try:
            with ledger.read() as tx:
                policy = tx.settings()
                if not policy["enabled"]:
                    return {}
                for index, row in enumerate(rows):
                    if (row.get("observation_quality") != "OBSERVED"
                            or row.get("stage") not in ("SUSPECTED", "SUSTAINED")
                            or not row.get("entry_reason") or row.get("owner_wlc_ip") != proof[0]
                            or row.get("session_gen") != generation):
                        continue
                    ap = row.get("ap_key")
                    when = row.get("observed_utc")
                    if not isinstance(ap, str) or type(when) is not int:
                        continue
                    mark = tx.get("watermarks", ap, {})
                    since, deadline = mark.get("first_down"), mark.get("deadline")
                    if (mark.get("state") != "DOWN" or mark.get("trusted") is not True
                            or mark.get("service") != "service" or mark.get("controller") != controller
                            or mark.get("epoch") != epoch or mark.get("generation") != generation
                            or not mark.get("incident") or mark.get("kind") != "STATE_DOWN"
                            or type(since) is not int or type(deadline) is not int
                            or not policy.get("analysis_since",0) <= min(since,when)
                            or not max(since,when) <= now <= deadline
                            or not any(k["site"] == mark.get("site") and k["scope"] == mark.get("scope")
                                       and controller in k["controllers"] for k in policy["scopes"])):
                        continue
                    starts = tx.rows("events", uid=ap, incident=mark["incident"], controller=controller,
                                     since=since, until=since, kind="STATE_DOWN", limit=2)
                    if (len(starts) != 1 or starts[0].get("segment") != mark.get("segment")
                            or type(starts[0].get("weight")) is not int or starts[0]["weight"] != 1):
                        continue
                    if when < since:
                        # Delayed radio evidence before Down is related only
                        # if the confirmed episode already owns the same
                        # previously committed Active-list disappearance.
                        edge = mark.get("connection_episode")
                        if (row["entry_reason"] != "H02_RADIO_BSSID_MISSING"
                                or type(edge) is not str or len(edge) != 64
                                or starts[0].get("connection_episode") != edge
                                or not 0 <= now - when <= 150):
                            continue
                        missing = tx.get("events", digest([edge,"ACTIVE_MISSING"]), {})
                        at = missing.get("at")
                        if (missing.get("kind") != "ACTIVE_MISSING" or missing.get("uid") != ap
                                or missing.get("incident") != edge or missing.get("controller") != controller
                                or missing.get("site") != mark["site"] or missing.get("scope") != mark["scope"]
                                or not missing.get("coverage_id") or type(at) is not int
                                or not policy.get("analysis_since",0) <= at <= when < since):
                            continue
                    links[index] = mark["incident"]
        except (OSError, sqlite3.Error):
            # Unavailable companion evidence cannot link unrelated alerts.
            return {}
        return links

    def _remember_hang_edges(self, rows, ids, worker, proof, now):
        """Save exact work already evidenced by Hang; never change alert admission."""
        from .ap_stability_detector import _matching_open_edge
        from .ap_stability_store import digest
        from .hang_roles import confirmed_md_strict

        ledger = getattr(self.store, "stability", None)
        generation = f"{worker.instance_id}:{worker.generation}"
        candidates = [(row, incident) for row, incident in zip(rows, ids)
                      if incident and row.get("entry_reason") == "H02_RADIO_BSSID_MISSING"
                      and row.get("observation_quality") == "OBSERVED"
                      and row.get("stage") in ("SUSPECTED", "SUSTAINED")
                      and row.get("session_gen") == generation
                      and type(row.get("observed_utc")) is int
                      and 0 <= now - row["observed_utc"] <= 150]
        if (not ledger or not ledger.enabled or not candidates or not proof
                or confirmed_md_strict(worker.session) != proof):
            return
        expected = [worker.controller, generation, digest(list(proof))]
        try:
            with ledger.write() as tx:
                settings = tx.settings()
                if not settings["enabled"]:
                    return
                for row, incident in candidates:
                    if row.get("owner_wlc_ip") != proof[0]:
                        continue
                    uid, when = row["ap_key"], row["observed_utc"]
                    mark = tx.get("watermarks", uid, {})
                    edge = _matching_open_edge(tx, mark, when)
                    if (not edge or expected != edge["binding"]
                            or not settings.get("analysis_since",0) <= edge["at"] <= when <= now <= edge["expires"]
                            or not any(scope["site"] == mark["site"] and scope["scope"] == mark["scope"]
                                       and worker.controller in scope["controllers"] for scope in settings["scopes"])):
                        continue
                    tx.add("receipts", digest(["hang-active-edge", edge["incident"], incident]),
                           dict(kind="HANG_EDGE_CANDIDATE", at=when, uid=uid, incident=edge["incident"],
                                hang_incident=incident, site=mark["site"], scope=mark["scope"], binding=expected))
        except (OSError, sqlite3.Error):
            # A failed secondary association must not replace a real Hang alert.
            return

    def _commit(self, rows, worker, proof, mono):
        now = int(worker.wall())
        links = self._connection_links(rows, worker, proof, now)
        linked = [
            dict(row, evidence={**(row.get("evidence") or {}), "connection_incident": links[i]})
            if i in links else row for i, row in enumerate(rows)
        ]
        ids = self.store.hang.record_observations(linked)
        self._remember_hang_edges(rows, ids, worker, proof, now)
        if self.optional:
            for index, (row, incident) in enumerate(zip(rows, ids)):
                if index not in links:
                    self.optional.observe_candidate(row,incident,mono,worker=worker,proof=proof)
        policy = self.policy()
        if not self.alert_publish or not policy.enabled or policy.mode != "alert":
            return
        cooldown = max(60, 60 * policy.alert_suppression_minutes)
        owner, session = proof[0], f"{worker.instance_id}:{worker.generation}"
        for index, (row, incident) in enumerate(zip(rows, ids)):
            if index in links:
                continue
            if (not incident or not row.get("entry_reason") or row.get("observation_quality") != "OBSERVED"
                    or row.get("stage") not in {"SUSPECTED", "SUSTAINED"}
                    or row.get("owner_wlc_ip") != owner or row.get("session_gen") != session
                    or not 0 <= now - row["observed_utc"] <= 150):
                continue
            try:
                if not self.store.hang.reserve_alert(row["ap_key"], incident, owner, session, now, cooldown):
                    continue
            except (OSError, sqlite3.Error):
                # A failed durable admission is not permission to emit again.
                continue
            evidence = row.get("evidence") or {}
            stalled = row["entry_reason"] == CLIENT_DROP and evidence.get("reason") == "RECENT_ACTIVE_BIDIRECTIONAL_STALL"
            symptom = ("comm_stall" if stalled else {
                MISSING: "ap_drop", RADIO_MISSING: "radio_bss_loss", CLIENT_DROP: "client_drop",
                "H04_RADIO_ERROR": "radio_error",
            }.get(row["entry_reason"], "other"))
            count = evidence.get("distinct_clients") if stalled else None
            delivered = self.alert_publish(dict(kind="hang_suspect", incident_id=incident,
                                                stage="AP 이상 의심", expires_at=now + 60,
                                                observed_at=row["observed_utc"], symptom_type=symptom,
                                                observed_clients=count if type(count) is int and 0 < count <= 10000 else None,
                                                masked_tray=True))
            if not delivered:
                try:
                    self.store.hang.release_alert(incident, now)
                except (OSError, sqlite3.Error):
                    # Fail closed until the durable reservation expires.
                    pass

    def accept(self, engine, name, result=None):
        worker = engine.workers[name]
        policy = self.policy()
        if not policy.enabled:
            if self.admitted and self.ledger:
                for owner in self.admitted:
                    if self.optional:
                        self.optional.slots.cancel(owner, "INVESTIGATION_DISABLED")
                        self.optional.slots.flush_stops(self.ledger, owner)
                    self.ledger.invalidate_owner(owner)
            self.admitted.clear()
            self.rules = None
            self.attempts.clear()
            self.support.last.clear()
            if self.optional:
                self.optional.report_cursors.clear()
            return
        from .hang_roles import confirmed_md
        proof = confirmed_md(worker.session)
        if engine.paused or worker.maintenance_requested or worker.blocked or not proof or proof[0] != self.targets[name]:
            if self.targets[name] in self.admitted:
                if self.optional:
                    self.optional.slots.cancel(self.targets[name])
                    self.optional.slots.flush_stops(self.ledger, self.targets[name])
                self.ledger.invalidate_owner(self.targets[name])
                self.admitted.discard(self.targets[name])
            self.support.reset_owner(self.targets[name])
            if self.rules:
                self.rules.reset_owner(self.targets[name])
            return
        if self.ledger is None:
            self.ledger = self.store.hang
        self.ledger.raw_retention_days = policy.raw_retention_days
        self.admitted.add(self.targets[name])
        if self.optional:
            self.optional.slots.flush_stops(self.ledger, proof[0])
            self.optional.reconcile_reports(self.ledger,worker,proof,worker.clock())
        if (self.optional and result and result.command == "AP_HANG_OPTIONAL" and result.status == "success"
                and result.generation == worker.generation and result.data and self.optional.still_allowed(worker,result.hang_scope)):
            rows = [self.rules.correlate_detail(row) for row in result.data] if self.rules else result.data
            self._commit(rows,worker,proof,worker.clock())
        now = int(engine.wall())
        support = self.support.cached(engine, name, worker, policy, proof, result, now)
        if self.optional:
            support.extend(self.optional.cached_crash_edges(worker,proof,result))
        if support:
            try:
                rows = [self.rules.correlate_detail(row) for row in support] if self.rules else support
                self._commit(rows,worker,proof,worker.clock())
            except Exception:
                self.support.reset_owner(self.targets[name])
                raise
        incoming = [worker.outcomes[c] for c in SOURCES if c in worker.outcomes
                    and worker.outcomes[c] is not self.attempts.get((name, c))]
        if not incoming:
            return
        peers = cluster_peers(engine, name, self.targets, now)
        wait_reasons = self.optional.wait_reasons(worker, proof) if self.optional else {}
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
                for item in observations:
                    reason=wait_reasons.get(item["ap_key"])
                    if (reason is None and self.optional
                            and callable(getattr(type(self.optional),"passive_hold_reason",None))):
                        reason=self.optional.passive_hold_reason(worker,proof,item["ap_key"])
                    item["snapshot"]["investigation_wait_reason"] = reason
                if self.optional:
                    observations.extend(self.optional.confirm_timeouts(frame))
                if observations:
                    self._commit(observations,worker,proof,frame.mono)
            except Exception:
                self.rules = None
                raise
            self.attempts[(name, reading.command)] = reading
