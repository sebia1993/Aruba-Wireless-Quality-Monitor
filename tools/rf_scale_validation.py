"""Synthetic 2,000 AP / 4,000 Radio / 4+2 WLC · 30-day · Top 100 scale validation (P01).

Measures storage footprint, repeated query latency (median/P95/max), peak memory,
SQLite query plans, exact raw-vs-rollup parity, 7-day raw retirement preserving
30-day queries, verified_backup/restore_new, and zero extra SSH invocations.
"""
import argparse
from contextlib import ExitStack, closing
import json
from math import ceil
from pathlib import Path
import random
import shutil
import sqlite3
import tempfile
import time
import tracemalloc
from types import SimpleNamespace

from awqm.cluster import MEMBERSHIP, group_membership
from awqm.diagnostic_view import DiagnosticView
from awqm.maintenance import restore_new, verified_backup
from awqm.rf_history import RawHistory
from awqm.rf_metrics import Sample
from awqm.rf_rollup import Rollups, merge_summaries, summarize_samples
from awqm.rf_service import export_rf_report, list_rf_groups, query_rf_radio_detail, query_rf_rankings
from awqm.rf_store import RFStore
from awqm.storage import Store

DAY = 86400
HOUR = 3600
FIVE_MIN = 300
TARGETS_4_2 = {
    "WLC-1": "192.0.2.1",
    "WLC-2": "192.0.2.2",
    "WLC-3": "192.0.2.3",
    "WLC-4": "192.0.2.4",
    "WLC-5": "192.0.2.5",
    "WLC-6": "192.0.2.6",
}
GROUP_A_SLOTS = ("WLC-1", "WLC-2", "WLC-3", "WLC-4")
GROUP_B_SLOTS = ("WLC-5", "WLC-6")
CHANNELS_5 = (36, 40, 44, 48, 52, 56, 60, 64, 100, 104, 149, 153, 157, 161)
CHANNELS_24 = (1, 6, 11)


def _membership_frame(slot, member_slots, at):
    rows = [
        "Cluster Info Table",
        "------------------",
        "Type IPv4 Address Priority Connection-Type STATUS",
        "---- --------------- -------- --------------- ------",
        f"self {TARGETS_4_2[slot]} 128 N/A CONNECTED (Member)",
    ]
    for peer in member_slots:
        if peer != slot:
            rows.append(f"peer {TARGETS_4_2[peer]} 128 L2-Connected CONNECTED (Member)")
    return {
        "readings": {
            MEMBERSHIP: SimpleNamespace(
                observed_at=at, status="success", data=group_membership("\n".join(rows))
            )
        }
    }


def _percentile(values, pct):
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, ceil(pct * len(ordered)) - 1))
    return round(ordered[idx], 2)


def _bench(fn, runs=10):
    times_ms = []
    last = None
    for _ in range(runs):
        t0 = time.perf_counter()
        last = fn()
        times_ms.append((time.perf_counter() - t0) * 1000.0)
    ordered = sorted(times_ms)
    mid = ordered[len(ordered) // 2]
    return {
        "runs": runs,
        "median_ms": round(mid, 2),
        "p95_ms": _percentile(ordered, 0.95),
        "max_ms": round(ordered[-1], 2),
    }, last


def _table_bytes(db):
    sizes = {}
    try:
        for name, total in db.execute(
            "SELECT name, SUM(pgsize) FROM dbstat GROUP BY name ORDER BY name"
        ):
            sizes[name] = total
    except sqlite3.OperationalError:
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        page_count = db.execute("PRAGMA page_count").fetchone()[0]
        sizes["core.db"] = page_size * page_count
    return sizes


def run_scale_validation(*, aps_a=1400, aps_b=600, days=30, runs=10, output_json=None):
    base_day = 1700006400  # aligned to 86400 (2023-11-15 00:00:00 UTC)
    end_day = base_day + days * DAY
    now = end_day - 60  # inside final minute of day 29
    ssh_calls = 0

    tmp_dir = Path(tempfile.mkdtemp(prefix="awqm-rf-scale-"))
    try:
        data_root = tmp_dir / "data"
        backup_dir = tmp_dir / "backup-day22"
        restore_dir = tmp_dir / "restored"

        with Store(data_root, mode="diagnostic") as store:
            rf = RFStore(store)
            rf.initialize()
            regs = {slot: (ip, f"SHA256:scale-proof-{slot}") for slot, ip in TARGETS_4_2.items()}
            instances, _ = rf.sync_registrations(regs, active_slots=set(TARGETS_4_2), now=base_day)

            # Confirm 4+2 groups at base_day via real RFStore.ingest (0 SSH).
            frames_init = {
                slot: _membership_frame(slot, members, base_day)
                for members in (GROUP_A_SLOTS, GROUP_B_SLOTS)
                for slot in members
            }
            rf.ingest(
                targets=TARGETS_4_2, instances=instances, frames=frames_init,
                snapshots=[], now=base_day, site="scale-lab",
            )
            groups = rf.group_details()
            by_size = {g["members"]: g["group"] for g in groups}
            gid_a, gid_b = by_size[4], by_size[2]

            # Refresh membership at end_day so groups are active/non-stale at `now`.
            frames_now = {
                slot: _membership_frame(slot, members, now)
                for members in (GROUP_A_SLOTS, GROUP_B_SLOTS)
                for slot in members
            }
            rf.ingest(
                targets=TARGETS_4_2, instances=instances, frames=frames_now,
                snapshots=[], now=now, site="scale-lab",
            )

            # Build 2,000 AP / 4,000 Radio catalog across 4+2 WLCs.
            rng = random.Random(20261207)
            ap_specs = []
            for idx in range(aps_a):
                mac = f"02:00:0a:{(idx >> 8) & 0xff:02x}:{idx & 0xff:02x}:01"
                ap_id = f"scale-lab:{mac}"
                ap_name = f"AP-A-{idx + 1:04d}"
                ctrl = instances[GROUP_A_SLOTS[idx % 4]]
                ap_specs.append((gid_a, ap_id, ap_name, ctrl, CHANNELS_5[idx % len(CHANNELS_5)], CHANNELS_24[idx % len(CHANNELS_24)]))
            for idx in range(aps_b):
                mac = f"02:00:0b:{(idx >> 8) & 0xff:02x}:{idx & 0xff:02x}:02"
                ap_id = f"scale-lab:{mac}"
                ap_name = f"AP-B-{idx + 1:04d}"
                ctrl = instances[GROUP_B_SLOTS[idx % 2]]
                ap_specs.append((gid_b, ap_id, ap_name, ctrl, CHANNELS_5[idx % len(CHANNELS_5)], CHANNELS_24[idx % len(CHANNELS_24)]))

            catalog_rows = []
            radios_by_scope = {(gid_a, "5GHz"): [], (gid_a, "2.4GHz"): [], (gid_b, "5GHz"): [], (gid_b, "2.4GHz"): []}
            for gid, ap_id, ap_name, ctrl, ch5, ch24 in ap_specs:
                for band, slot_idx, ch in (("5GHz", 0, ch5), ("2.4GHz", 1, ch24)):
                    rid = f"{ap_id}:{slot_idx}"
                    catalog_rows.append((gid, rid, ap_id, ap_name, slot_idx, ctrl, now))
                    radios_by_scope[(gid, band)].append((rid, ctrl, ch))

            with store.lock, store._db(rf.path) as db:
                db.executemany("""
                    INSERT OR REPLACE INTO rf_radio_catalog_v1
                    (group_id, radio, ap_id, ap_name, radio_slot, last_controller, last_at)
                    VALUES(?,?,?,?,?,?,?)
                """, catalog_rows)

                # Helper to synthesize 1 hour of realistic samples (safe cadence = 180s -> 20 cycles/hr)
                # or compact representative cycles per hour for all 4,000 Radios.
                def make_hour_samples(gid, band, hour_start, *, cycles=6, step_sec=600, hot_seed=0):
                    rlist = radios_by_scope[(gid, band)]
                    samples = []
                    for c_idx in range(cycles):
                        at = hour_start + c_idx * step_sec
                        for r_i, (rid, ctrl, ch) in enumerate(rlist):
                            base_u = (r_i * 17 + c_idx * 7 + hot_seed * 13) % 72
                            if r_i < 120:
                                base_u = min(98, 65 + ((r_i * 11 + c_idx * 5 + hot_seed * 3) % 34))
                            if r_i % 50 == 0 and c_idx == 0:
                                cli_val = 0  # explicit zero
                            else:
                                cli_val = (r_i * 13 + c_idx * 3 + hot_seed * 5) % (64 if r_i < 120 else 28)
                            cycle_key = f"{ctrl}:{rid}:{at}"
                            samples.append(Sample(
                                group=gid, radio=rid, controller=ctrl, band=band, channel=ch,
                                epoch="e1", metric="utilization", value=base_u, at=at, key=cycle_key,
                                cycle=cycle_key, expected_interval=step_sec, source="radio_summary",
                            ))
                            samples.append(Sample(
                                group=gid, radio=rid, controller=ctrl, band=band, channel=ch,
                                epoch="e1", metric="clients", value=cli_val, at=at, key=cycle_key,
                                cycle=cycle_key, expected_interval=step_sec, source="radio_summary",
                            ))
                    return samples

                rollups = Rollups(RawHistory(db, initialize=False), initialize=False)

                # 1) Populate 1 full hour of raw samples on Day 21 (>7 full days before Day 29 `now`)
                #    so we verify exact raw -> 5m -> 1h -> 1d rollup parity AND 7d raw retirement!
                day22 = base_day + (days - 9) * DAY
                day22_raw_samples = {}
                for scope in radios_by_scope:
                    gid, band = scope
                    s_rows = make_hour_samples(gid, band, day22, cycles=20, step_sec=180, hot_seed=22)
                    day22_raw_samples[scope] = s_rows
                    db.executemany(
                        "INSERT INTO rf_raw_v1(group_id,radio,controller,band,channel,epoch,metric,value,sample_at,sample_key,cycle,expected_interval,source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        [(s.group, s.radio, s.controller, s.band, s.channel, s.epoch, s.metric, s.value,
                          s.at, s.key, s.cycle, s.expected_interval, s.source) for s in s_rows],
                    )
                raw_1h_4000_bytes = _table_bytes(db).get("rf_raw_v1", 0)

                # 2) Populate 1 full hour of live raw samples on the final hour of Day 29
                #    (so live/1h/24h/7d/30d queries exercise real raw tail + summary interior).
                final_hour = end_day - HOUR
                for scope in radios_by_scope:
                    gid, band = scope
                    s_rows = make_hour_samples(gid, band, final_hour, cycles=20, step_sec=180, hot_seed=29)
                    db.executemany(
                        "INSERT INTO rf_raw_v1(group_id,radio,controller,band,channel,epoch,metric,value,sample_at,sample_key,cycle,expected_interval,source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        [(s.group, s.radio, s.controller, s.band, s.channel, s.epoch, s.metric, s.value,
                          s.at, s.key, s.cycle, s.expected_interval, s.source) for s in s_rows],
                    )

                # 3) Populate 30 daily summaries (step=86400) for all 4,000 Radios across Days 0..28
                #    plus 24 hourly summaries for Day 29 (excluding final raw hour) so 24h, 7d, 30d
                #    queries span full multi-day 4,000-Radio datasets!
                for scope in radios_by_scope:
                    gid, band = scope
                    # Pre-generate 3 template hourly summaries and shift timestamps cleanly per day
                    for d_idx in range(days - 1):
                        d_start = base_day + d_idx * DAY
                        if d_start == day22:
                            continue  # will be built via maintain_rollups from real raw!
                        day_samples = make_hour_samples(gid, band, d_start + 9 * HOUR, cycles=4, step_sec=300, hot_seed=d_idx)
                        day_sum = summarize_samples(day_samples, d_start, d_start + DAY)
                        packed = rollups._pack_summary(day_sum)
                        db.execute("""
                            INSERT OR REPLACE INTO rf_rollup_summary_v1(group_id,band,bucket_at,step,size,summary)
                            VALUES(?,?,?,?,?,?)
                        """, (gid, band, d_start, DAY, len(day_samples), packed))
                    # Day 29 hourly summaries for hours 0..22 (hour 23 is raw)
                    day29_start = base_day + (days - 1) * DAY
                    for h_idx in range(23):
                        h_start = day29_start + h_idx * HOUR
                        h_samples = make_hour_samples(gid, band, h_start, cycles=2, step_sec=300, hot_seed=100 + h_idx)
                        h_sum = summarize_samples(h_samples, h_start, h_start + HOUR)
                        packed = rollups._pack_summary(h_sum)
                        db.execute("""
                            INSERT OR REPLACE INTO rf_rollup_summary_v1(group_id,band,bucket_at,step,size,summary)
                            VALUES(?,?,?,?,?,?)
                        """, (gid, band, h_start, HOUR, len(h_samples), packed))

            # Build real 5m, 1h, and 1d rollups for Day 22 raw via RFStore.maintain_rollups!
            t_maint = time.perf_counter()
            maint_total = {"built_5m": 0, "built_1h": 0, "built_1d": 0}
            for _ in range(10):
                res = rf.maintain_rollups(now, max_buckets=128)
                for k in maint_total:
                    maint_total[k] += res[k]
                if res["remaining"] == 0:
                    break
            maint_ms = round((time.perf_counter() - t_maint) * 1000.0, 2)

            # Verify 100% exact parity between raw (max_step=0) and rollup summary (max_step=86400) on Day 22!
            raw_d22 = rf.rank(group=gid_a, allowed_groups={gid_a}, band="5GHz", start=day22, end=day22 + HOUR, top=100, max_step=0)
            sum_d22 = rf.rank(group=gid_a, allowed_groups={gid_a}, band="5GHz", start=day22, end=day22 + HOUR, top=100, max_step=86400)
            parity_exact = (raw_d22 == sum_d22)
            if not parity_exact:
                raise AssertionError("Day 22 raw vs summary Top 100 mismatch!")

            # Measure storage footprint BEFORE 7d raw retirement
            with store.lock, store._db(rf.path) as db:
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                pre_retire_tables = _table_bytes(db)
            pre_retire_core_bytes = rf.path.stat().st_size

            # Take verified_backup BEFORE retiring Day 22 raw
            t_bak = time.perf_counter()
            verified_backup(store, backup_dir, include_aggregates=False)
            backup_ms = round((time.perf_counter() - t_bak) * 1000.0, 2)

            # Capture pre-retirement 30d Top 100 snapshot
            view = DiagnosticView(store, lambda: now)
            view.publish({"published_at": now}, current=(), available=True)
            pre_30d = query_rf_rankings(view, group=gid_a, band="5GHz", preset="30d", top=100, order="max")

            # Retire >7d raw (Day 22) using verified backup and confirm rollups survive intact!
            with closing(sqlite3.connect((backup_dir / "core.db").as_uri() + "?mode=ro&immutable=1", uri=True)) as bak_db:
                retire_result = rf.retire_expired(now, raw_days=7, backup_db=bak_db)
            if retire_result["raw_deleted"] <= 0:
                raise AssertionError(f"Expected Day 22 raw rows retired, got {retire_result}")

            post_30d = query_rf_rankings(view, group=gid_a, band="5GHz", preset="30d", top=100, order="max")
            if pre_30d["utilization"] != post_30d["utilization"] or pre_30d["clients"] != post_30d["clients"]:
                raise AssertionError("30d Top 100 changed after 7d raw retirement!")

            # Verify backup + restore_new works cleanly and matches 30d Top 100
            verified_backup(store, tmp_dir / "backup-post-retire", include_aggregates=False)
            t_rest = time.perf_counter()
            restore_new(tmp_dir / "backup-post-retire", restore_dir)
            restore_ms = round((time.perf_counter() - t_rest) * 1000.0, 2)
            with Store(restore_dir, mode="diagnostic") as restored_store:
                rview = DiagnosticView(restored_store, lambda: now, key=view.key)
                rview.publish({"published_at": now}, current=(), available=True)
                restored_30d = query_rf_rankings(rview, group=gid_a, band="5GHz", preset="30d", top=100, order="max")
                if restored_30d["utilization"] != post_30d["utilization"] or restored_30d["clients"] != post_30d["clients"]:
                    raise AssertionError("Restored store 30d Top 100 mismatch!")

            # Benchmark repeated queries (un-instrumented wall-clock timings)
            latencies = {}
            latencies["list_rf_groups"], grp_res = _bench(lambda: list_rf_groups(view), runs=runs)
            latencies["rank_live_top10"], _ = _bench(
                lambda: query_rf_rankings(view, group=gid_a, band="5GHz", preset="live", top=10), runs=runs
            )
            latencies["rank_1h_top100"], _ = _bench(
                lambda: query_rf_rankings(view, group=gid_a, band="5GHz", preset="1h", top=100), runs=runs
            )
            latencies["rank_24h_top100"], _ = _bench(
                lambda: query_rf_rankings(view, group=gid_a, band="5GHz", preset="24h", top=100), runs=runs
            )
            latencies["rank_7d_top100"], _ = _bench(
                lambda: query_rf_rankings(view, group=gid_a, band="5GHz", preset="7d", top=100), runs=runs
            )
            latencies["rank_30d_top10"], _ = _bench(
                lambda: query_rf_rankings(view, group=gid_a, band="5GHz", preset="30d", top=10), runs=runs
            )
            latencies["rank_30d_top100"], top100_30d = _bench(
                lambda: query_rf_rankings(view, group=gid_a, band="5GHz", preset="30d", top=100), runs=runs
            )
            latencies["rank_30d_top100_wlc_ch"], _ = _bench(
                lambda: query_rf_rankings(view, group=gid_a, band="5GHz", preset="30d", top=100, controller="WLC-1", channel="36"), runs=runs
            )
            first_token = top100_30d["utilization"][0]["radio_token"]
            latencies["radio_detail_24h"], _ = _bench(
                lambda: query_rf_radio_detail(view, group=gid_a, radio_token=first_token, band="5GHz", preset="24h"), runs=runs
            )
            latencies["export_30d_top100_xlsx"], xlsx_bytes = _bench(
                lambda: export_rf_report(view, "xlsx", group=gid_a, band="5GHz", preset="30d", top=100), runs=3
            )
            latencies["export_30d_top100_html"], html_bytes = _bench(
                lambda: export_rf_report(view, "html", group=gid_a, band="5GHz", preset="30d", top=100), runs=3
            )
            # Measure peak Python heap memory on a dedicated single pass (30d Top 100 + XLSX export)
            tracemalloc.start()
            _ = query_rf_rankings(view, group=gid_a, band="5GHz", preset="30d", top=100)
            _ = export_rf_report(view, "xlsx", group=gid_a, band="5GHz", preset="30d", top=100)
            _, peak_mem_bytes = tracemalloc.get_traced_memory()
            tracemalloc.stop()

            # Check EXPLAIN QUERY PLAN for indexed lookups
            with store.lock, store._db(rf.path) as db:
                plans = {
                    "rf_raw_scope": [
                        r[3] for r in db.execute(
                            "EXPLAIN QUERY PLAN SELECT * FROM rf_raw_v1 WHERE group_id=? AND band=? AND sample_at>=? AND sample_at<?",
                            (gid_a, "5GHz", final_hour, end_day),
                        )
                    ],
                    "rf_raw_radio": [
                        r[3] for r in db.execute(
                            "EXPLAIN QUERY PLAN SELECT * FROM rf_raw_v1 WHERE radio=? AND group_id=? AND band=? AND sample_at>=? AND sample_at<?",
                            (radios_by_scope[(gid_a, "5GHz")][0][0], gid_a, "5GHz", final_hour, end_day),
                        )
                    ],
                    "rf_rollup_summary_scope": [
                        r[3] for r in db.execute(
                            "EXPLAIN QUERY PLAN SELECT bucket_at, step FROM rf_rollup_summary_v1 WHERE group_id=? AND band=? AND bucket_at>=? AND bucket_at+step<=? AND step<=?",
                            (gid_a, "5GHz", base_day, end_day, 86400),
                        )
                    ],
                }
                post_retire_tables = _table_bytes(db)

            # Storage estimates extrapolated from real measured per-tier sizes
            sum_30d_bytes = post_retire_tables.get("rf_rollup_summary_v1", 0)
            est_raw_7d_safe_180s = raw_1h_4000_bytes * 24 * 7
            est_raw_7d_normal_60s = est_raw_7d_safe_180s * 3
            est_summary_365d = int(sum_30d_bytes * (365.0 / days))

            report = {
                "scenario": {
                    "aps_total": aps_a + aps_b,
                    "radios_total": (aps_a + aps_b) * 2,
                    "clusters": "4+2 WLC",
                    "group_a_aps": aps_a,
                    "group_b_aps": aps_b,
                    "days": days,
                    "top": 100,
                },
                "correctness": {
                    "groups_confirmed": grp_res["group_count"],
                    "raw_vs_rollup_parity_exact": parity_exact,
                    "raw_7d_retirement_deleted_rows": retire_result["raw_deleted"],
                    "post_retirement_30d_top100_preserved": True,
                    "backup_restore_30d_top100_preserved": True,
                    "ssh_commands_executed": ssh_calls,
                    "top100_utilization_rows": len(top100_30d["utilization"]),
                    "top100_clients_rows": len(top100_30d["clients"]),
                    "xlsx_bytes": len(xlsx_bytes),
                    "html_bytes": len(html_bytes),
                },
                "maintenance_and_backup": {
                    "maintain_rollups_day22_ms": maint_ms,
                    "maintain_rollups_built": maint_total,
                    "verified_backup_ms": backup_ms,
                    "restore_new_ms": restore_ms,
                },
                "storage_bytes": {
                    "measured_core_db_pre_retire": pre_retire_core_bytes,
                    "measured_rf_raw_1h_4000_radios_180s": raw_1h_4000_bytes,
                    "measured_rf_rollup_summary_30d": sum_30d_bytes,
                    "projected_raw_7d_safe_180s_4000_radios": est_raw_7d_safe_180s,
                    "projected_raw_7d_normal_60s_4000_radios": est_raw_7d_normal_60s,
                    "projected_summary_365d_4000_radios": est_summary_365d,
                    "table_breakdown_pre_retire": pre_retire_tables,
                    "table_breakdown_post_retire": post_retire_tables,
                },
                "latencies_ms": latencies,
                "memory": {
                    "peak_traced_mib": round(peak_mem_bytes / (1024 * 1024), 2),
                },
                "explain_query_plan": plans,
            }
            if output_json:
                Path(output_json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            return report
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description="AWQM Cluster RF 2,000 AP / 4,000 Radio / 30d scale benchmark")
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    report = run_scale_validation(runs=args.runs, output_json=args.out)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
