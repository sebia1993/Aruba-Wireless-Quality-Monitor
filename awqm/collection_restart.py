"""Process-local restart evidence. Never infer lost rows from a time difference."""
import sqlite3

from .internal_diagnostics import record_suppressed_exception


def restart_collection_gap(last_at, now, interval):
    if type(last_at) is not int or type(now) is not int or not 0 <= last_at <= now <= 253402300799:
        return None
    if type(interval) is not int or not 60 <= interval <= 3600:
        return None
    elapsed = now - last_at
    if elapsed < interval * 2:
        return None
    return {"last_at": last_at, "resumed_at": now, "seconds": elapsed}


def recover_at_startup(store):
    """Observe the existing mandatory replay once, before accepting new work."""
    previous = None
    try:
        previous = store.last_saved_observation()
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        # Optional health evidence must never inhibit or bypass recovery.
        record_suppressed_exception("collection_restart.read_last", exc)
    replayed = 0
    replayed_last = None
    ingest = store.on_radio_recovered

    def replay(samples):
        nonlocal replayed, replayed_last
        ingest(samples)
        # The store replays one full measurement time at a time, oldest first.
        if samples:
            replayed += len(samples)
            replayed_last = samples[-1].observed_at

    store.on_radio_recovered = replay
    try:
        store.recover()
    finally:
        store.on_radio_recovered = ingest
    # Only successful recovery reaches here, including the latest-row commit.
    return previous, replayed, replayed_last


def begin_history(store, source, evidence, now, interval):
    previous, replayed, replayed_last = evidence
    gap = restart_collection_gap(previous, now, interval)
    store.restart_gap = None
    if gap:
        store.restart_gap = dict(gap, source=source, replayed=replayed,
                                 replayed_last_at=replayed_last, first_at=None)


def full_restart_scope(view, filters):
    """The startup timestamp covers the entire store, never a single WLC."""
    if filters.get("service_scope", "all") != "all":
        return False
    if any(filters.get(k) for k in ("controller", "band", "q", "freshness", "risk_status",
                                    "cluster_group", "management_area", "rf_group", "noc_current")):
        return False
    scope = getattr(view, "observation_scope", None)
    return scope is None or (scope.mode == "all" and not any((
        scope.problem, scope.configured, scope.observed, scope.management_area)))
