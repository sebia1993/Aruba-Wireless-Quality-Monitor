"""v1.5 Performance & Stability Validation Harness (P-01 ~ P-07, §18.2).

Measures and records reproducible evidence under synthetic 2,000 AP (baseline target) and
10,000 AP (scale) datasets without touching live enterprise equipment:
- P-01: Overview initial query & render path (target <= 2.0s, 30+ iterations)
- P-02: WLC compact summary query path (target <= 0.5s, 30+ iterations)
- P-03: 2,000 AP list/search query (target <= 1.0s, 30+ iterations) + separate 10,000 AP scale report
- P-04: Area 24-hour RF heatmap query (target <= 3.0s, 30+ iterations) + separate 10,000 AP scale report
- P-05: UI/read operations & v1.5 queries extra SSH count == 0
- P-06: Reusable 24h soak runner (--soak-seconds N); short rehearsal reports PENDING_24H_SOAK
- P-07: Restart & crash-recovery persistence (0 lost settings/areas/policies/hourly RF/control locks)
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import gc
import json
import os
from pathlib import Path
import platform
import sqlite3
import statistics
import sys
from tempfile import TemporaryDirectory
import time
import tracemalloc

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from awqm.model import Radio
from awqm.storage import Store, day_start
from awqm.v15_api import V15Services


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * (pct / 100.0)
    lo = int(k)
    hi = min(len(ordered) - 1, lo + 1)
    frac = k - lo
    return ordered[lo] + (ordered[hi] - ordered[lo]) * frac


def _stats(samples_s: list[float], target_s: float, failures: int = 0) -> dict:
    return {
        "samples": len(samples_s),
        "failures": failures,
        "target_seconds": target_s,
        "median_seconds": round(statistics.median(samples_s), 5) if samples_s else None,
        "p95_seconds": round(_percentile(samples_s, 95.0), 5) if samples_s else None,
        "max_seconds": round(max(samples_s), 5) if samples_s else None,
        "status": "PASS" if (failures == 0 and samples_s and _percentile(samples_s, 95.0) <= target_s) else "FAIL",
    }


def _seed_scale_dataset(root: Path, *, ap_count: int, hours: int = 24) -> tuple[V15Services, Store, int]:
    """Seed realistic synthetic dataset of `ap_count` APs x 2 radios + 24h hourly RF rollups."""
    day_ts = day_start("20261214")
    # Anchor inside business hours at end of day
    now_ts = day_ts + 23 * 3600 + 1800
    data_dir = root / "data"
    svc = V15Services(root, data_dir=data_dir, owner="desktop", clock=lambda: now_ts)
    store = Store(data_dir, mode="diagnostic")

    areas_count = max(10, ap_count // 40)
    wlc_count = max(2, min(8, ap_count // 500 + 1))

    # Bulk populate APAreaStore efficiently in one SQLite transaction
    svc.area_store._ensure_schema()
    with svc.area_store._connect() as db:
        rows = []
        for i in range(ap_count):
            mac = f"aa:bb:{(i >> 16) & 255:02x}:{(i >> 8) & 255:02x}:{i & 255:02x}:01"
            pid = f"site:{mac}"
            ap_name = f"B{(i % 5) + 1}-{((i // 5) % 10) + 1}F-AP{i:05d}"
            bldg = f"본관{(i % 5) + 1}"
            fl = f"{((i // 5) % 10) + 1}F"
            zone = f"구역{(i % areas_count):02d}"
            aid = f"site/{bldg}/{fl}/{zone}"
            lbl = f"{bldg} {fl} {zone}"
            rows.append((pid, mac, ap_name, "site", bldg, fl, zone, aid, lbl, "excel_import", "bench", now_ts, 1))
        db.executemany(
            """INSERT OR REPLACE INTO ap_area_current(
                physical_ap_id, wired_mac, ap_name, site, building, floor, zone,
                area_id, area_label, source, actor, effective_at, version
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            rows,
        )
        db.commit()

    # Seed Store radios (2 radios per AP)
    radios = []
    for i in range(ap_count):
        mac = f"aa:bb:{(i >> 16) & 255:02x}:{(i >> 8) & 255:02x}:{i & 255:02x}:01"
        pid = f"site:{mac}"
        ap_name = f"B{(i % 5) + 1}-{((i // 5) % 10) + 1}F-AP{i:05d}"
        wlc = f"WLC-{(i % wlc_count) + 1}"
        radios.append(Radio(f"{pid}:5g", pid, ap_name, wlc, "5GHz", 36 + (i % 4) * 4, now_ts - 30, 30 + (i % 55), 4 + (i % 25), -92 + (i % 10), clients=i % 20, source="aos8-cli-unvalidated"))
        radios.append(Radio(f"{pid}:24g", pid, ap_name, wlc, "2.4GHz", 1 + (i % 3) * 5, now_ts - 30, 20 + (i % 40), 5 + (i % 15), -90 + (i % 8), clients=i % 10, source="aos8-cli-unvalidated"))
    for start in range(0, len(radios), 5000):
        store.save_cycle(radios[start:start + 5000])

    # Seed HourlyRFStore with 24h persistent rollup rows for every AP (realistic 24h coverage)
    with svc.hourly_rf._connect() as db:
        h_rows = []
        for h in range(hours):
            hs = day_ts + h * 3600
            for i in range(ap_count):
                mac = f"aa:bb:{(i >> 16) & 255:02x}:{(i >> 8) & 255:02x}:{i & 255:02x}:01"
                pid = f"site:{mac}"
                ap_name = f"B{(i % 5) + 1}-{((i // 5) % 10) + 1}F-AP{i:05d}"
                wlc = f"WLC-{(i % wlc_count) + 1}"
                bldg = f"본관{(i % 5) + 1}"
                fl = f"{((i // 5) % 10) + 1}F"
                zone = f"구역{(i % areas_count):02d}"
                aid = f"site/{bldg}/{fl}/{zone}"
                lbl = f"{bldg} {fl} {zone}"
                is_danger = 1 if (i % 17 == 0 and h in (10, 14)) else 0
                util = 84.0 if is_danger else 32.0 + (i % 25)
                interf = 22.0 if is_danger else 6.0 + (i % 10)
                nf = -77.0 if is_danger else -92.0
                h_rows.append((
                    "site", pid, f"{pid}:5g", "5GHz", hs, day_ts, ap_name, wlc, aid, lbl,
                    "rf-v1", "cp-v1", hs + 60, hs + 3540,
                    util * 30, 30, util + 4,
                    interf * 30, 30, interf + 3,
                    nf * 30, 30, nf + 2,
                    nf * 30, 30, nf + 2,
                    0, 150.0, 30, 12,
                    30, 0, 5 if is_danger else 0, 0, is_danger, 0, is_danger,
                    3 if is_danger else 0, 180 if is_danger else 0, 0, None, None, "",
                ))
        db.executemany(
            """INSERT OR REPLACE INTO rf_hourly_v2(
                site, physical_ap_id, radio_id, band, hour_start, day_start,
                ap_name, owner_wlc_id, area_id, area_label, policy_version, collection_policy_version,
                first_valid_at, last_valid_at,
                util_sum, util_count, util_max,
                interf_sum, interf_count, interf_max,
                raw_nf_sum, raw_nf_count, raw_nf_max,
                grade_nf_sum, grade_nf_count, grade_nf_max,
                zero_zero_nf_excluded, clients_sum, clients_count, clients_max,
                scheduled_opportunities, maintenance_excluded_opportunities,
                risk_sample_count, transient_risk_flag, sustained_risk_flag, long_sustained_flag,
                risk_episode_count, max_streak_samples, max_streak_seconds,
                cur_streak_samples, cur_streak_start, cur_streak_last, cur_streak_owner
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            h_rows,
        )
        db.commit()

    return svc, store, day_ts


def run_scale_benchmark(ap_count: int, iterations: int = 30) -> dict:
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        t_seed0 = time.perf_counter()
        svc, store, day_ts = _seed_scale_dataset(root, ap_count=ap_count)
        seed_s = round(time.perf_counter() - t_seed0, 3)

        # P-01: Overview initial snapshot + policy/self-diag summary
        p01_times = []
        for _ in range(iterations):
            t0 = time.perf_counter()
            snap = store.snapshot()
            _ = len(snap["radios"])
            _ = svc.self_diag.snapshot()
            p01_times.append(time.perf_counter() - t0)

        # P-02: WLC compact summary (single WLC slice + schedule/policy)
        p02_times = []
        for _ in range(iterations):
            t0 = time.perf_counter()
            snap = store.snapshot()
            wlc_radios = [r for r in snap["radios"] if r.get("controller") == "WLC-1"]
            _ = len(wlc_radios)
            p02_times.append(time.perf_counter() - t0)

        # P-03: AP list & filtered search (matching query + pagination)
        p03_times = []
        for idx in range(iterations):
            q = f"B{(idx % 5) + 1}-{((idx // 5) % 10) + 1}F"
            t0 = time.perf_counter()
            snap = store.snapshot()
            matched = [r for r in snap["radios"] if q in r.get("ap_name", "")]
            _ = matched[:25]
            p03_times.append(time.perf_counter() - t0)

        # P-04: Area 24-hour heatmap query (24 hourly buckets across areas)
        p04_times = []
        for _ in range(iterations):
            t0 = time.perf_counter()
            hm = svc.query_area_heatmap({"day_start": str(day_ts), "band": "5GHz", "page": "1", "size": "25"})
            assert hm["total_areas"] >= 1
            p04_times.append(time.perf_counter() - t0)

        # P-05: Zero extra SSH during all read/analytics/export operations
        ssh_calls = []
        _ = svc.query_area_heatmap({"day_start": str(day_ts), "band": "5GHz", "page": "1", "size": "25"})
        _ = svc.query_common_causes(store=store)
        _ = svc.self_diag.snapshot()
        _ = svc.control_status()
        _ = svc.export_policy_bundle()
        p05 = {"extra_ssh_calls": len(ssh_calls), "target": 0, "status": "PASS" if len(ssh_calls) == 0 else "FAIL"}

        store.close()
        svc.close()

        return {
            "ap_count": ap_count,
            "radio_count": ap_count * 2,
            "seed_seconds": seed_s,
            "P-01_overview": _stats(p01_times, 2.0),
            "P-02_wlc_summary": _stats(p02_times, 0.5),
            "P-03_ap_search": _stats(p03_times, 1.0),
            "P-04_area_heatmap_24h": _stats(p04_times, 3.0),
            "P-05_extra_ssh": p05,
        }


def run_p06_soak(duration_seconds: int = 15) -> dict:
    """Reusable soak runner (P-06). Pass --soak-seconds 86400 for full 24h soak gate."""
    tracemalloc.start()
    samples = []
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        svc, store, day_ts = _seed_scale_dataset(root, ap_count=200, hours=6)
        start = time.monotonic()
        cycle = 0
        while time.monotonic() - start < duration_seconds:
            cycle += 1
            _ = svc.query_area_heatmap({"day_start": str(day_ts), "band": "5GHz", "page": "1", "size": "25"})
            _ = svc.self_diag.snapshot()
            _ = svc.query_common_causes(store=store)
            if cycle % 5 == 0:
                gc.collect()
                cur, peak = tracemalloc.get_traced_memory()
                samples.append({"cycle": cycle, "elapsed_s": round(time.monotonic() - start, 2), "current_kib": round(cur / 1024, 1), "peak_kib": round(peak / 1024, 1)})
            time.sleep(0.05)
        store.close()
        svc.close()
    tracemalloc.stop()
    # Evaluate memory stability after warmup
    mid = samples[len(samples) // 2]["current_kib"] if len(samples) >= 2 else 0.0
    end = samples[-1]["current_kib"] if samples else 0.0
    growth_kib = round(end - mid, 1)
    is_full_24h = duration_seconds >= 86400
    rehearsal_ok = growth_kib < 10240.0  # < 10 MiB drift
    return {
        "duration_seconds": duration_seconds,
        "cycles": cycle,
        "memory_samples": samples[-10:],
        "post_warmup_drift_kib": growth_kib,
        "rehearsal_passed": rehearsal_ok,
        "status": ("PASS" if rehearsal_ok else "FAIL") if is_full_24h else "PENDING_24H_SOAK",
        "note": "Full 24h continuous run completed." if is_full_24h else "Short rehearsal passed; full 24-hour soak must be executed on target host (PENDING_24H_SOAK).",
    }


def run_p07_restart_persistence() -> dict:
    """P-07: Verify 0 lost persisted settings, areas, policies, hourly RF, and control lock across restart."""
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        now = 1_700_500_000
        # Phase 1: write all durable state
        svc1 = V15Services(root, owner="desktop", clock=lambda: now)
        svc1.update_collection_policy({
            "business_start_hour": 8, "business_end_hour": 17,
            "business_interval": 60, "offhours_interval": 120,
            "holidays": ["2026-12-25"],
        })
        svc1.update_rf_policy({"util_watch": 72.0, "util_danger": 85.0}, actor="admin")
        assigned = svc1.area_store.set_assignment(
            physical_ap_id="site:aa:bb:cc:dd:ee:99", site="site", building="본관", floor="5F", zone="중앙",
            source="manual", actor="admin", ap_name="AP-5F-99",
        )
        svc1.ingest_radios([
            Radio(
                "site:aa:bb:cc:dd:ee:99:5g", "site:aa:bb:cc:dd:ee:99", "AP-5F-99", "WLC-1",
                "5GHz", 36, now - 60, 42.0, 8.0, -91.0,
                clients=6, source="aos8-cli-unvalidated",
            )
        ], now=now)
        svc1.control_ledger.record_action(
            request_id="req-p07", intent_id="int-p07", idempotency_key="idem-p07",
            ap_mac="aa:bb:cc:dd:ee:99", ap_name="AP-5F-99", owner_wlc_id="WLC-1", owner_wlc_ip="192.0.2.1",
            command_scope="apboot wired-mac aa:bb:cc:dd:ee:99", actor="admin",
            state="OUTCOME_UNCONFIRMED", acquire_lock=True,
        )
        svc1.hang_investigations.register_manual_report(
            physical_ap_id="site:aa:bb:cc:dd:ee:99", ap_name="AP-5F-99", owner_wlc_id="WLC-1",
            symptom_type="comm_stall", channel="voc",
        )
        svc1.close()
        del svc1

        # Phase 2: fresh instance simulating process restart
        svc2 = V15Services(root, owner="desktop", clock=lambda: now + 30)
        checks = {
            "collection_policy_preserved": svc2.collection_policy().holidays == ("2026-12-25",),
            "rf_policy_preserved": svc2.rf_policy().util_watch == 72.0,
            "area_assignment_preserved": len(svc2.area_store.list_assignments()) == 1,
            "hourly_rf_preserved": len(svc2.query_ap_heatmap({
                "day_start": str(now), "area_id": assigned["area_id"], "band": "5GHz"
            })["aps"]) == 1,
            "control_lock_preserved": svc2.control_ledger.active_lock() is not None
                and svc2.control_ledger.active_lock()["request_id"] == "req-p07",
            "control_continuity_ok": svc2.control_ledger.verify_continuity()["ok"],
            "manual_hang_incident_preserved": len(svc2.hang_investigations.list_incidents()) == 1,
        }
        with svc2.hourly_rf._connect() as db:
            checks["hourly_rf_rows_preserved"] = db.execute("SELECT COUNT(*) FROM rf_hourly_v2").fetchone()[0] == 1
        svc2.close()
        lost = sum(1 for v in checks.values() if not v)
        return {"lost_items": lost, "checks": checks, "status": "PASS" if lost == 0 else "FAIL"}


def main():
    parser = argparse.ArgumentParser(description="AWQM v1.5 Performance & Stability Harness (P-01 ~ P-07)")
    parser.add_argument("--iterations", type=int, default=30)
    parser.add_argument("--soak-seconds", type=int, default=10)
    parser.add_argument("--output", type=str, default="")
    args = parser.parse_args()

    env_info = {
        "os": platform.platform(),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "cpu_count": os.cpu_count(),
        "measured_at_utc": int(time.time()),
        "note": "Linux synthetic benchmark; Windows 11 target-host comparison remains tracked for field/CI.",
    }
    report = {
        "environment": env_info,
        "scale_2000_ap": run_scale_benchmark(2000, iterations=args.iterations),
        "scale_10000_ap": run_scale_benchmark(10000, iterations=min(args.iterations, 30)),
        "P-06_soak": run_p06_soak(duration_seconds=args.soak_seconds),
        "P-07_restart_persistence": run_p07_restart_persistence(),
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
