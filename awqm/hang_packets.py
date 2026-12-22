"""Evaluate attested bidirectional packet totals for the same wireless attachment."""
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class PacketSample:
    owner: str
    session: str
    ap: str
    radio: str
    bssid: str
    counter_epoch: str
    run: str
    utc: int
    mono: float
    # Keys bind a local opaque client token to its particular association.
    totals: dict
    verified: bool
    complete: bool


@dataclass(frozen=True,repr=False)
class PacketCohort:
    """One exact, independently qualified multi-BSSID read from an approved adapter."""
    owner: str
    session: str
    ap: str
    run: str
    utc: int
    mono: float
    samples: tuple


class PacketStalls:
    def __init__(self):
        self.samples = {}
        self.open = {}
        self.controls = {}
        self.cohorts = {}
        self.shared = {}

    def observe_cohort(self,cohort,expected,minimum,*,radio_error,data_failure,reset_history=False,shared_scopes=frozenset(),new_incident=False):
        """Commit one bounded exact BSS receipt atomically, or no sample changes.

        A complete cohort must cover every independently bound BSSID once,
        with no ambiguous simultaneous attachment for a client.
        """
        from copy import deepcopy
        if (type(cohort) is not PacketCohort or type(expected) is not frozenset
                or not 1<=len(expected)<=256
                or type(shared_scopes) is not frozenset or not shared_scopes<=expected
                or any(type(pair) is not tuple or len(pair)!=2
                       or any(type(x) is not str or not 0<len(x)<=256 for x in pair) for pair in expected)
                or type(cohort.samples) is not tuple
                or len(expected)!=len(cohort.samples) or type(cohort.utc) is not int
                or cohort.utc<=0 or type(cohort.mono) not in (int,float)
                or not 0<=cohort.mono<float("inf")
                or any(type(x) is not str or not 0<len(x)<=256
                       for x in (cohort.owner,cohort.session,cohort.ap,cohort.run))):
            return None
        keys=set();clients=set()
        for row in cohort.samples:
            if (type(row) is not PacketSample or row.verified is not True or row.complete is not True
                    or (row.owner,row.session,row.ap,row.run,row.utc,row.mono)!=
                       (cohort.owner,cohort.session,cohort.ap,cohort.run,cohort.utc,cohort.mono)
                    or any(type(x) is not str or not 0<len(x)<=256 for x in (row.radio,row.bssid,row.counter_epoch))
                    or type(row.totals) is not dict or len(row.totals)>10000
                    or any(type(c) is not tuple or len(c)!=2 or
                           any(type(x) is not str or not 0<len(x)<=256 for x in c)
                           or type(v) not in (tuple,list) or len(v)!=2
                           or any(type(x) is not int or not 0<=x<2**64 for x in v)
                           for c,v in row.totals.items())):
                return None
            pair=(row.radio,row.bssid)
            if pair not in expected or pair in keys:return None
            keys.add(pair)
            current={key[0] for key in row.totals}
            if len(current)!=len(row.totals) or clients & current:return None
            clients|=current
            if len(clients)>10000:return None
        if keys!=expected:return None
        # Copies of the maps are bounded. Only the active entries this attempt
        # might mutate in place require deep isolation.
        shadow=PacketStalls()
        shadow.samples=self.samples.copy();shadow.controls=self.controls.copy()
        shadow.open=self.open.copy();shadow.cohorts=self.cohorts.copy();shadow.shared=self.shared.copy()
        if reset_history is True or new_incident is True:
            for key in [key for key in shadow.shared if key[:2]==(cohort.owner,cohort.ap)]:
                shadow.shared.pop(key,None)
            for key in [key for key in shadow.samples if key[:2]==(cohort.owner,cohort.ap)]:
                shadow.samples.pop(key,None);shadow.controls.pop(key,None)
            for key in [key for key in shadow.open if key[:2]==(cohort.owner,cohort.ap)]:
                if new_incident is True:
                    shadow.open.pop(key,None)
                else:
                    shadow.open[key]=deepcopy(shadow.open[key])
                    shadow.open[key]["invalidated"]=True
                    shadow.open[key]["normal"]=[]
        events=[]
        for row in cohort.samples:
            key=(row.owner,row.ap,row.radio,row.bssid)
            shared_now=(row.radio,row.bssid) in shared_scopes
            local_prior=key in shadow.open
            suppressed_only=shared_now and not local_prior
            if local_prior:
                shadow.open[key]=deepcopy(shadow.open[key])
            elif key in shadow.shared:
                prior=shadow.shared.pop(key)
                if suppressed_only:
                    # Process shared measurements in isolated custody; this
                    # scope has never opened a durable AP-local incident.
                    if prior is not None:shadow.open[key]=deepcopy(prior)
                else:
                    # Loss of common-service proof does not promote a stale
                    # suppressed sequence into a local incident.
                    shadow.samples.pop(key,None);shadow.controls.pop(key,None)
            record=shadow.observe(row,minimum,independent_radio_error=radio_error(row) is True,
                                  confirmed_data_failure=data_failure(row) is True)
            if suppressed_only:
                pending=shadow.open.pop(key,None)
                shadow.shared[key]=pending
                record=None
            elif shared_now and record and record["stage"] in ("WATCH","SUSPECTED"):
                # Already published local scope remains unresolved, but this
                # observation cannot create a new local report under shared proof.
                record=None
            value=shadow.samples.get(key)
            if value is None or (value[1].session,value[1].run,value[1].utc,value[1].mono)!=(row.session,row.run,row.utc,row.mono):
                return None
            # A replayed identical receipt must not renew its publication.
            old=self.samples.get(key)
            if old and old[1].session==row.session and (old[1].run==row.run or old[1].utc>=row.utc):
                return None
            if record:events.append(record)
        # Multiple BSSIDs on the same Radio/run must not collide as
        # separate durable AP/radio events or claim AP-wide recovery while
        # any other cohort scope is still open.
        ap_open=tuple(key for key in shadow.open if key[:2]==(cohort.owner,cohort.ap))
        grouped={}
        for event in events:
            if event["stage"]=="RECOVERED" and ap_open:continue
            if event["stage"]=="RECOVERING" and (len(ap_open)!=1 or ap_open[0][2]!=event["radio_id"]):continue
            grouped.setdefault(event["radio_id"],[]).append(event)
        events=[]
        for radio,records in sorted(grouped.items()):
            chosen=max(records,key=lambda r:{"SUSPECTED":4,"WATCH":3,"RECOVERING":2,"RECOVERED":1}[r["stage"]])
            if chosen["stage"] in ("WATCH","SUSPECTED") and len(records)>1:
                stopped=set()
                for row in cohort.samples:
                    if row.radio!=radio or (row.radio,row.bssid) in shared_scopes:continue
                    key=(row.owner,row.ap,row.radio,row.bssid)
                    _,table,qualified=shadow.samples[key]
                    stopped.update(c[0] for c,(n,first) in qualified.items()
                                   if n>=3 and table.mono-first>=180)
                chosen={**chosen,"evidence":{**chosen["evidence"],"distinct_clients":len(stopped),
                    "consecutive_intervals":min(r["evidence"]["consecutive_intervals"] for r in records)}}
            events.append(chosen)
        cohort_key=(cohort.owner,cohort.ap)
        shadow.cohorts={key:value for key,value in shadow.cohorts.items() if 0<=cohort.utc-value[2]<=150}
        shadow.cohorts[cohort_key]=(cohort.session,cohort.run,cohort.utc,expected)
        self.samples,self.controls,self.open,self.cohorts,self.shared=shadow.samples,shadow.controls,shadow.open,shadow.cohorts,shadow.shared
        return events

    def activity_control(self, table, *, now):
        """Measured bilateral activity, not an AP/SSID-wide health diagnosis.

        Internal callers supply the exact authorized reading and must bind it
        to the current publication. Identifiers and counters never leave here.
        """
        if (type(table) is not PacketSample or table.verified is not True
                or table.complete is not True or type(now) is not int or type(table.utc) is not int
                or not 0 <= now-table.utc <= 150):
            return None
        key = table.owner, table.ap, table.radio, table.bssid
        if not all(type(x) is str and x for x in key):
            return None
        current = self.controls.get(key)
        receipt = table.session,table.counter_epoch,table.run,table.utc,table.mono
        return current[1] if current and current[0] == receipt and key not in self.open and self.shared.get(key) is None else None

    def observe(self, table, minimum, *, independent_radio_error=False, confirmed_data_failure=False):
        key = table.owner, table.ap, table.radio, table.bssid
        context = table.session, table.bssid, table.counter_epoch
        previous = self.samples.get(key)
        totals = table.totals
        valid = (table.verified and table.complete and all(context) and bool(table.run)
                 and type(table.utc) is int and table.utc > 0
                 and type(table.mono) in (float, int) and 0 <= table.mono < float("inf")
                 and type(minimum) is int and 1 <= minimum <= 10000
                 and isinstance(totals, dict) and len(totals) <= 10000
                 and all(isinstance(k, tuple) and len(k) == 2
                         and all(isinstance(part, str) and part for part in k)
                         and isinstance(v, (tuple, list)) and len(v) == 2
                         and all(type(n) is int and 0 <= n < 2**64 for n in v)
                         for k, v in totals.items()))
        if valid and len({client for client, _ in totals}) != len(totals):
            # Two attachments claiming one token in the same BSSID cannot
            # count as two distinct clients or establish a clean baseline.
            valid = False
        if not valid:
            self.samples.pop(key, None)
            self.controls.pop(key, None)
            if key in self.open:
                self.open[key]["normal"] = []
            return None
        if previous is None and key not in self.open and len(self.samples) + len(self.open) + len(self.shared) >= 32768:
            # Shared-only evidence never opened a durable local incident.
            # Reclaim expired suppressed scopes (even pending shared stalls)
            # without manufacturing a local recovery or promoting old samples.
            for stale in list(self.shared):
                sample=self.samples.get(stale)
                if stale not in self.open and (sample is None or sample[1].utc+900<table.utc):
                    self.shared.pop(stale,None)
                    self.samples.pop(stale,None);self.controls.pop(stale,None)
            # Only stale, unresolved-evidence-free samples may be evicted.
            # Never evict an open scope to manufacture a recovery.
            for stale, (_, sample, _) in list(self.samples.items()):
                if stale not in self.open and stale not in self.shared and sample.utc + 900 < table.utc:
                    self.samples.pop(stale, None)
                    self.controls.pop(stale, None)
            if len(self.samples) + len(self.open) + len(self.shared) >= 32768:
                return None
        # Store an independent immutable-value snapshot; parser buffers may be
        # reused after this call.
        table = replace(table, totals={k:tuple(v) for k,v in totals.items()})
        if previous and previous[0] == context and (previous[1].run == table.run or
                    table.utc <= previous[1].utc or table.mono <= previous[1].mono):
            return None
        qualified = {}
        # 60s is the minimum admissible interval, 150s the continuity limit.
        if previous and previous[0] == context and table.mono - previous[1].mono < 60:
            return None
        moved = set()
        if previous and previous[0] == context and table.mono - previous[1].mono <= 150:
            prior, counts = previous[1], previous[2]
            for client, totals in table.totals.items():
                old = prior.totals.get(client)
                if old is None or totals[0] < old[0] or totals[1] < old[1]:
                    continue
                if totals != old:
                    qualified[client] = (0, table.mono)
                    if totals[0] > old[0] and totals[1] > old[1]:
                        moved.add(client)
                elif client in counts:
                    qualified[client] = (counts[client][0] + 1, counts[client][1])
        self.samples[key] = context, table, qualified
        self.controls.pop(key,None)
        if (moved and table.verified is True and table.complete is True
                and previous[1].verified is True and previous[1].complete is True
                and abs((table.utc-previous[1].utc)-(table.mono-previous[1].mono)) <= 5):
            receipt=(table.session,table.counter_epoch,table.run,table.utc,table.mono)
            self.controls[key] = receipt,len(moved)
        stopped = {client for client, (intervals, first) in qualified.items()
                   if intervals >= 3 and table.mono - first >= 180}
        active = self.open.get(key)
        if len(stopped) < minimum:
            if not active:
                return None
            if active.get("invalidated") or active.get("recovery_blocked") or active["context"] != context or not active["clients"] <= moved:
                active["normal"] = []
                return None
            normal = active["normal"]
            normal.append(table.mono)
            recovered = len(normal) >= 3 and table.mono-normal[0] >= 180
            record = dict(ap_key=table.ap, owner_wlc_ip=table.owner, session_gen=table.session,
                          radio_id=table.radio, source_cmd="verified-client-table", run_id=table.run,
                          observed_utc=table.utc, observation_quality="OBSERVED", entry_reason="H03_CLIENT_ANOMALY",
                          stage="RECOVERED" if recovered else "RECOVERING",
                          evidence={"reason":"ORIGINAL_ATTACHMENTS_MOVING", "distinct_clients":len(active["clients"])})
            another_scope_open = any(other != key and other[:2] == key[:2] for other in self.open)
            if recovered:
                self.open.pop(key)
                record["close_reason"] = "RECOVERED_OBSERVED"
            # The incident state is AP-wide. A different affected Radio/BSSID
            # can still be stopped, so suppress partial AP-recovery status.
            return None if another_scope_open else record
        if active and active.get("invalidated"):
            # Only fresh fully qualified stops may establish a new pattern.
            # The old unresolved incident is not thereby recovered; an
            # operator must resolve it before automatic recovery is possible.
            self.open[key]={"context":context,"clients":stopped,"normal":[],"recovery_blocked":True}
        elif active and active["context"] != context:
            # A reconnect/counter reset is not evidence the original cohort
            # recovered. Do not replace the unresolved recovery baseline.
            active["normal"] = []
        else:
            cohort = stopped | active["clients"] if active else stopped
            self.open[key] = {"context":context, "clients":cohort, "normal":[],
                              **({"recovery_blocked":True} if active and active.get("recovery_blocked") else {})}
        stronger = independent_radio_error or confirmed_data_failure
        return dict(ap_key=table.ap, owner_wlc_ip=table.owner, session_gen=table.session,
                    radio_id=table.radio, source_cmd="verified-client-table", run_id=table.run,
                    observed_utc=table.utc, observation_quality="OBSERVED", entry_reason="H03_CLIENT_ANOMALY",
                    stage="SUSPECTED" if stronger else "WATCH",
                    evidence={"reason": "RECENT_ACTIVE_BIDIRECTIONAL_STALL", "distinct_clients": len(stopped),
                              "consecutive_intervals": min(qualified[c][0] for c in stopped),
                              "independent_radio_error": bool(independent_radio_error),
                              "confirmed_data_failure": bool(confirmed_data_failure)})
