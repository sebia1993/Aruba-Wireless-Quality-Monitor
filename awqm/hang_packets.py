"""Evaluate attested bidirectional packet totals for the same wireless attachment."""
from dataclasses import dataclass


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

    def observe(self, table, minimum, *, independent_radio_error=False, confirmed_data_failure=False):
        key = table.owner, table.ap, table.radio
        context = table.session, table.bssid, table.counter_epoch
        previous = self.samples.get(key)
        if (not table.verified or not table.complete or not all(context) or not table.run
                or len(table.totals) > 10000 or any(not isinstance(k, tuple) or len(k) != 2 or not all(k)
                or len(v) != 2 or any(type(n) is not int or not 0 <= n < 2**64 for n in v)
                for k, v in table.totals.items())):
            self.samples.pop(key, None)
            if key in self.open:
                self.open[key]["normal"] = []
            return None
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
            if recovered:
                record["close_reason"] = "RECOVERED_OBSERVED"
                self.open.pop(key)
            return record
        self.open[key] = {"context":context, "clients":stopped, "normal":[]}
        stronger = independent_radio_error or confirmed_data_failure
        return dict(ap_key=table.ap, owner_wlc_ip=table.owner, session_gen=table.session,
                    radio_id=table.radio, source_cmd="verified-client-table", run_id=table.run,
                    observed_utc=table.utc, observation_quality="OBSERVED", entry_reason="H03_CLIENT_ANOMALY",
                    stage="SUSPECTED" if stronger else "WATCH",
                    evidence={"reason": "RECENT_ACTIVE_BIDIRECTIONAL_STALL", "distinct_clients": len(stopped),
                              "consecutive_intervals": min(qualified[c][0] for c in stopped),
                              "independent_radio_error": bool(independent_radio_error),
                              "confirmed_data_failure": bool(confirmed_data_failure)})
