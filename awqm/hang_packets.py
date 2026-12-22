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


class PacketStalls:
    def __init__(self):
        self.samples = {}
        self.open = {}
        self.controls = {}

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
        return current[1] if current and current[0] == receipt and key not in self.open else None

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
        if previous is None and key not in self.open and len(self.samples) + len(self.open) >= 32768:
            # Only stale, unresolved-evidence-free samples may be evicted.
            # Never evict an open scope to manufacture a recovery.
            for stale, (_, sample, _) in list(self.samples.items()):
                if stale not in self.open and sample.utc + 900 < table.utc:
                    self.samples.pop(stale, None)
                    self.controls.pop(stale, None)
            if len(self.samples) + len(self.open) >= 32768:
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
            if active["context"] != context or not active["clients"] <= moved:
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
        if active and active["context"] != context:
            # A reconnect/counter reset is not evidence the original cohort
            # recovered. Do not replace the unresolved recovery baseline.
            active["normal"] = []
        else:
            cohort = stopped | active["clients"] if active else stopped
            self.open[key] = {"context":context, "clients":cohort, "normal":[]}
        stronger = independent_radio_error or confirmed_data_failure
        return dict(ap_key=table.ap, owner_wlc_ip=table.owner, session_gen=table.session,
                    radio_id=table.radio, source_cmd="verified-client-table", run_id=table.run,
                    observed_utc=table.utc, observation_quality="OBSERVED", entry_reason="H03_CLIENT_ANOMALY",
                    stage="SUSPECTED" if stronger else "WATCH",
                    evidence={"reason": "RECENT_ACTIVE_BIDIRECTIONAL_STALL", "distinct_clients": len(stopped),
                              "consecutive_intervals": min(qualified[c][0] for c in stopped),
                              "independent_radio_error": bool(independent_radio_error),
                              "confirmed_data_failure": bool(confirmed_data_failure)})
