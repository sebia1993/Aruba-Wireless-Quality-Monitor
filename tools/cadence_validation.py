"""Measure scheduled Radio coverage over three real 60-second fixture cycles."""
from dataclasses import fields
from pathlib import Path
import time

from awqm.engine import Engine
from awqm.maintenance import write_json
from awqm.model import Radio
from .scale_validation import mac, p95, workers
from awqm.storage import Store


def cadence_slot(observed, committed, offset, cycles):
    """Both a fresh observation and its durable publication must fit its own slot."""
    slot = (observed - offset) // 60
    if 0 <= slot < cycles and observed <= committed < offset + (slot + 1) * 60:
        return slot
    return None


def credit_publication(rid, observed, committed, offset, on_time, late):
    """Credit one durable observation per Radio and cycle, preferring on-time."""
    slot = cadence_slot(observed, committed, offset, len(on_time))
    if slot is not None:
        on_time[slot].add(rid)
        late[slot].discard(rid)
        return
    slot = (observed - offset) // 60
    if 0 <= slot < len(on_time) and committed >= observed and rid not in on_time[slot]:
        late[slot].add(rid)


def valid_publications(snapshot, published):
    """Match a new publication to its exact durable WLC, sample and RF data."""
    if snapshot["pending_writes"]:
        return {}
    radio_fields = [field.name for field in fields(Radio)]
    valid = {}
    for row in snapshot["radios"]:
        rid = row["radio_id"]
        if published.get(rid) != (row["controller"], row["observed_at"]):
            continue
        sample = Radio(**{name: row[name] for name in radio_fields})
        if sample.valid:
            valid[rid] = sample.observed_at
    return valid


def cadence_test(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=False)
    site = "synthetic-cadence"
    epoch = int(time.time())
    start = None

    def clock():
        return 0 if start is None else time.monotonic() - start

    def wall():
        return epoch + clock()

    fleet = workers(clock, wall, offsets=True, anomaly_stride=20)
    store = Store(root / "data", mode="diagnostic")
    engine = Engine(fleet, store, site=site, clock=clock, wall=wall)
    cycles = 3
    owners = {f"{site}:{mac(2, n)}:{radio}": (n - 1) // 500
              for n in range(1, 2001) for radio in (0, 1)}
    slots = [[set() for _ in range(cycles)] for _ in fleet]
    late = [[set() for _ in range(cycles)] for _ in fleet]
    seen = {}
    delays = {}
    failures = set()
    unqualified = 0
    max_clients = 0
    start = time.monotonic()
    try:
        while clock() < 45 + 60 * cycles:
            state = engine.pulse() or {}
            if engine.error:
                break
            committed = clock()
            max_clients = max(max_clients, state.get("active_clients", 0))
            for controller, outcome in state.get("controllers", {}).items():
                if outcome.get("command") == "show ap radio-summary" and outcome["status"] != "success":
                    failures.add((controller, outcome.get("observed_at"), outcome["status"]))
            fresh = {rid: (fleet[owners[rid]].controller, at) for rid, at in engine.published_radios
                     if seen.get(rid) != at}
            valid = {}
            if fresh:
                snapshot = store.snapshot()
                if not snapshot["pending_writes"]:
                    valid = valid_publications(snapshot, fresh)
                    unqualified += len(fresh) - len(valid)
                    seen.update((rid, at) for rid, (_, at) in fresh.items())
            for rid, observed_at in valid.items():
                index = owners[rid]
                observed = observed_at - epoch
                batch = index, observed
                delays[batch] = max(delays.get(batch, 0), committed - observed)
                credit_publication(rid, observed, committed, index * 15, slots[index], late[index])
            time.sleep(.1)
        data = store.snapshot()
        anomalies = len({r["ap_id"] for r in data["radios"] if r["utilization"] == 80})
        counts = [[len(bucket) for bucket in series] for series in slots]
        total = sum(map(sum, counts))
        late_total = sum(len(bucket) for series in late for bucket in series)
        expected = len(owners) * cycles
        latency = p95(list(delays.values()))
        report = {"kind": "synthetic_real_elapsed_radio_cadence", "elapsed_seconds": round(clock(), 3),
                  "slot_seconds": 60, "cycles": cycles, "controller_offsets_seconds": [0, 15, 30, 45],
                  "expected_radio_slots": expected, "valid_on_time": total, "missing_or_late": expected - total,
                  "valid_late": late_total, "unconfirmed_at_end": expected - total - late_total,
                  "unqualified_publications": unqualified,
                  "on_time_ratio": total / expected, "valid_counts_by_wlc_and_cycle": counts,
                  "observed_radio_failures": len(failures),
                  "scheduler_skips_all_commands": [w.schedule.skipped for w in fleet],
                  "max_active_clients": max_clients, "high_utilization_aps": anomalies,
                  "pending_writes": data["pending_writes"], "db_publication_batches": len(delays),
                  "observation_to_publication_p95_upper_seconds": latency,
                  "result": "pass" if (not engine.error and total / expected >= .95 and max_clients == 20000
                         and anomalies == 100 and not data["pending_writes"] and latency is not None and latency <= 5)
                         else "fail"}
        write_json(root / "cadence-result.json", report)
        return report
    finally:
        engine.close()
