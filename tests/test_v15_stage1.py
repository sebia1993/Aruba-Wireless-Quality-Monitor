"""Stage 1 v1.5 verification tests: UI-001, UI-013, UI-014A, UI-017, UI-021, FIX-02, FIX-05."""
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest

from awqm.cluster import (
    ClusterMonitor,
    extract_cluster_profile_name,
    group_membership,
    redact_cluster_output,
)
from awqm.collection_policy import (
    CollectionPolicy,
    DEFAULT_POLICY,
    KST,
    active_base_interval,
    expected_opportunities_for_hour,
    is_kst_business_time,
    load_collection_policy,
    next_transition_at,
    save_collection_policy,
)
from awqm.collection_success import ScheduledCollectionTracker
from awqm.control_ledger import ControlLedger, ControlLockBusy, ControlRestoreBlocked
from awqm.data_rollback import rollback as rollback_data
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.freshness import evaluate_freshness, format_age_ko
from awqm.hang_roles import (
    MM,
    RoleGate,
    RoleHeld,
    UNTRUSTED,
    confirmed_md,
    confirmed_md_strict,
)
from awqm.scheduler import DEFAULT_POLLS, Scheduler
from awqm.self_diagnostics import SelfDiagnosticsStore, compute_storage_forecast
from awqm.service_config import load_hang_policy, set_hang_pilot
from awqm.worker import ControllerWorker


def _kst_ts(y, m, d, hh, mm=0, ss=0):
    return int(datetime(y, m, d, hh, mm, ss, tzinfo=KST).timestamp())


class Stage1CollectionPolicyTests(unittest.TestCase):
    def test_t013_kst_business_hours_weekend_holiday_and_transitions(self):
        policy = CollectionPolicy(holidays=("2026-12-25",))
        t_0759 = _kst_ts(2026, 12, 14, 7, 59)  # Mon
        t_0800 = _kst_ts(2026, 12, 14, 8, 0)
        t_1659 = _kst_ts(2026, 12, 14, 16, 59)
        t_1700 = _kst_ts(2026, 12, 14, 17, 0)
        t_sat = _kst_ts(2026, 12, 19, 10, 0)   # Sat
        t_hol = _kst_ts(2026, 12, 25, 10, 0)   # Fri holiday

        self.assertFalse(is_kst_business_time(t_0759, policy))
        self.assertEqual(active_base_interval(t_0759, policy), 120)
        self.assertTrue(is_kst_business_time(t_0800, policy))
        self.assertEqual(active_base_interval(t_0800, policy), 60)
        self.assertTrue(is_kst_business_time(t_1659, policy))
        self.assertFalse(is_kst_business_time(t_1700, policy))
        self.assertEqual(active_base_interval(t_1700, policy), 120)
        self.assertFalse(is_kst_business_time(t_sat, policy))
        self.assertEqual(active_base_interval(t_sat, policy), 120)
        self.assertFalse(is_kst_business_time(t_hol, policy))
        self.assertEqual(active_base_interval(t_hol, policy), 120)

        self.assertEqual(next_transition_at(t_0759, policy), _kst_ts(2026, 12, 14, 8, 0))
        self.assertEqual(next_transition_at(t_0800, policy), _kst_ts(2026, 12, 14, 17, 0))
        self.assertEqual(next_transition_at(t_hol, policy), _kst_ts(2026, 12, 28, 8, 0))

    def test_t013_scheduler_unified_standard_60_120_and_long_period_2x_scale(self):
        policy = CollectionPolicy(holidays=("2026-12-25",))
        wall_box = [_kst_ts(2026, 12, 14, 10, 0)]  # Mon 10:00 KST (business)
        sched = Scheduler(start=0, polls=DEFAULT_POLLS, mode="standard", wall=lambda: wall_box[0], policy=policy)
        sched.protection.cpu(30, 0)
        sched.protection.cpu(30, 10)
        sched.protection.cpu(30, 20)

        by_name = {p.name: p for p in DEFAULT_POLLS}
        self.assertEqual(sched.interval(by_name["show cpuload"], 25), 30)
        self.assertEqual(sched.interval(by_name["show ap radio-summary"], 25), 60)
        self.assertEqual(sched.interval(by_name["show ap active details"], 25), 120)
        self.assertEqual(sched.interval(by_name["show ap database long"], 25), 600)

        # Off-hours (Mon 18:00 KST): cpuload stays 30, others scale 2x (inventory = 1200s -> FIX-04 case)
        wall_box[0] = _kst_ts(2026, 12, 14, 18, 0)
        self.assertEqual(sched.interval(by_name["show cpuload"], 25), 30)
        self.assertEqual(sched.interval(by_name["show ap radio-summary"], 25), 120)
        self.assertEqual(sched.interval(by_name["show ap active details"], 25), 240)
        self.assertEqual(sched.interval(by_name["show ap bss-table"], 25), 600)
        self.assertEqual(sched.interval(by_name["show ap database long"], 25), 1200)

        # Holiday (Fri 10:00 KST): treated as off-hours
        wall_box[0] = _kst_ts(2026, 12, 25, 10, 0)
        self.assertEqual(sched.interval(by_name["show ap radio-summary"], 25), 120)
        self.assertEqual(sched.interval(by_name["show ap database long"], 25), 1200)

        # Explicit safe opt-in preserves 180s/300s base and scales 2x off-hours
        safe_sched = Scheduler(start=0, polls=DEFAULT_POLLS, mode="safe", wall=lambda: wall_box[0], policy=policy)
        safe_sched.protection.cpu(30, 0)
        self.assertEqual(safe_sched.interval(by_name["show ap radio-summary"], 5), 360)

    def test_t013_expected_opportunities_and_persistence(self):
        policy = CollectionPolicy(holidays=("2026-12-25",))
        biz_hr = _kst_ts(2026, 12, 14, 9, 0)
        off_hr = _kst_ts(2026, 12, 14, 20, 0)
        self.assertEqual(expected_opportunities_for_hour(biz_hr, 60, policy), 60)
        self.assertEqual(expected_opportunities_for_hour(off_hr, 60, policy), 30)
        self.assertEqual(expected_opportunities_for_hour(off_hr, 600, policy), 3)

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(load_collection_policy(root), DEFAULT_POLICY)
            save_collection_policy(root, policy)
            loaded = load_collection_policy(root)
            self.assertEqual(loaded.holidays, ("2026-12-25",))
            self.assertEqual(loaded.policy_version, policy.policy_version)

            web = DeviceWeb(Profiles(root))
            try:
                resp = web.dispatch({"action": "collection_policy"})
                self.assertTrue(resp["ok"])
                self.assertEqual(resp["policy"]["holidays"], ["2026-12-25"])
                upd = web.dispatch({
                    "action": "collection_policy",
                    "policy": {
                        "business_start_hour": 9,
                        "business_end_hour": 18,
                        "business_interval": 60,
                        "offhours_interval": 180,
                        "differentiated": True,
                        "holidays": ["2026-12-25", "2027-01-01"],
                    },
                })
                self.assertTrue(upd["ok"])
                self.assertEqual(upd["policy"]["business_start_hour"], 9)
                self.assertEqual(upd["policy"]["offhours_interval"], 180)
            finally:
                web.close()


class Stage1ClusterAndCoreOnlyTests(unittest.TestCase):
    def test_t001_cluster_alias_and_profile_extraction_preserve_redaction(self):
        raw = (
            'Cluster Enabled, Profile Name = "prod-cluster-a"\n'
            "VRRP Passphrase: top-secret-value\n"
            "Cluster Info Table\n"
            "------------------\n"
            "Type IPv4 Address Priority Connection-Type STATUS\n"
            "---- --------------- -------- --------------- ------\n"
            "self 198.51.100.10 128 N/A CONNECTED (Leader)\n"
            "peer 198.51.100.11 128 L2-Connected CONNECTED (Member)\n"
        )
        raw_peer = (
            'Cluster Enabled, Profile Name = "prod-cluster-a"\n'
            "Cluster Info Table\n"
            "------------------\n"
            "Type IPv4 Address Priority Connection-Type STATUS\n"
            "---- --------------- -------- --------------- ------\n"
            "self 198.51.100.11 128 N/A CONNECTED (Member)\n"
            "peer 198.51.100.10 128 L2-Connected CONNECTED (Leader)\n"
        )
        from awqm.cluster import MEMBERSHIP
        from awqm.worker import Reading
        redacted = redact_cluster_output(MEMBERSHIP, raw)
        self.assertNotIn("prod-cluster-a", redacted)
        self.assertNotIn("top-secret-value", redacted)
        self.assertEqual(extract_cluster_profile_name(raw), "prod-cluster-a")

        rows1 = group_membership(raw)
        rows2 = group_membership(raw_peer)
        mon = ClusterMonitor(
            {"WLC-1": "192.0.2.1", "WLC-2": "192.0.2.2"},
            aliases={"WLC-1": "198.51.100.10", "WLC-2": "198.51.100.11"},
        )
        snap = {
            "WLC-1": {"connected": True, "readings": {MEMBERSHIP: Reading(MEMBERSHIP, "success", 1000, rows1)}},
            "WLC-2": {"connected": True, "readings": {MEMBERSHIP: Reading(MEMBERSHIP, "success", 1000, rows2)}},
        }
        rep = mon.report(snap, 1000)
        by_ctrl = {n["controller"]: n for n in rep["nodes"]}
        self.assertEqual(by_ctrl["WLC-1"]["state"], "connected_observed")
        self.assertEqual(by_ctrl["WLC-1"]["role"], "leader")
        self.assertEqual(by_ctrl["WLC-2"]["role"], "member")
        self.assertEqual(by_ctrl["WLC-1"]["membership_affiliation"], "confirmed")
        self.assertEqual(len(rep["cluster_groups"]), 1)
        self.assertEqual(set(rep["cluster_groups"][0]["controllers"]), {"WLC-1", "WLC-2"})

    def test_v141_02_core_only_keeps_unapproved_detail_blocked_and_allows_approved_investigation(self):
        w = ControllerWorker("WLC-1", lambda: None, core_only=True, cluster_in_core=True, enable_cluster=True)
        self.assertTrue(w.enable_cluster)
        with self.assertRaises(ValueError):
            w.submit_detail("auto-1", "show ap debug client-table", "AP-1")
        with self.assertRaises(ValueError):
            w.submit_approved_investigation("hang-approved-1", "show ap debug client-table", "AP-1", approval_id="")
        job = w.submit_approved_investigation(
            "hang-approved-1", "show ap debug client-table", "AP-1", approval_id="appr-123"
        )
        self.assertEqual(job.target, "AP-1")


class Stage1HangPolicyAndRoleIsolationTests(unittest.TestCase):
    def test_t014a_path_c_default_enabled_on_new_and_legacy_upgrade_and_explicit_disable(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pol = load_hang_policy(root)
            self.assertTrue(pol.enabled)
            self.assertFalse(pol.allow_bulk_assoc_failure)
            self.assertFalse(pol.allow_targeted_detail)

            cfg = root / "config"
            cfg.mkdir()
            (cfg / "hang-pilot.json").write_text(json.dumps({"enabled": False}), encoding="utf8")
            self.assertTrue(load_hang_policy(root).enabled)

            set_hang_pilot(root, False)
            self.assertFalse(load_hang_policy(root).enabled)

    def test_t014a_missing_role_scope_does_not_block_collection_and_strict_blocks_optional(self):
        class DummyShell:
            def __init__(self, fp):
                self.host_key_fingerprint = fp
                self.closed = False

            def run(self, cmd, **kw):
                return "ok"

            def close(self):
                self.closed = True

        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "roles.sqlite3"
            keys = {"WLC-1": ("SHA256:aaa",)}
            gate = RoleGate(
                db,
                trusted_keys=lambda slot, ip: keys.get(slot, ()),
                probe=None,
                allow_passive_unmapped=True,
                allow_tofu=True,
            )
            ticket = gate.prepare("WLC-1", "192.0.2.1")
            self.assertIsNotNone(ticket)
            self.assertTrue(ticket.passive_only)
            admitted = gate.admit(DummyShell("SHA256:aaa"), ticket)
            self.assertEqual(confirmed_md(admitted), ("192.0.2.1", "SHA256:aaa"))
            self.assertIsNone(confirmed_md_strict(admitted))
            readiness = gate.readiness_status("WLC-1", "192.0.2.1", policy_enabled=True)
            self.assertEqual(readiness["hang_state"], "observing_path_c")
            admitted.close()

            gate.reject_key("WLC-1", "192.0.2.1")
            with self.assertRaises(RoleHeld) as ctx:
                gate.prepare("WLC-1", "192.0.2.1")
            self.assertEqual(ctx.exception.role, UNTRUSTED)
            self.assertEqual(ctx.exception.reason, "key_changed")

            with closing(sqlite3.connect(db)) as conn:
                conn.execute("UPDATE controller_role SET role=?, reason='verified' WHERE slot='WLC-1'", (MM,))
                conn.commit()
            with self.assertRaises(RoleHeld) as ctx2:
                gate.prepare("WLC-1", "192.0.2.1")
            self.assertEqual(ctx2.exception.role, MM)


class Stage1FreshnessAndSelfDiagTests(unittest.TestCase):
    def test_t017_freshness_six_states_and_frozen_historical(self):
        now = 1_700_000_000
        self.assertEqual(evaluate_freshness(last_observed_at=now - 30, now=now, interval_seconds=60)["state"], "normal")
        self.assertEqual(evaluate_freshness(last_observed_at=now - 100, now=now, interval_seconds=60)["state"], "delayed")
        self.assertEqual(evaluate_freshness(last_observed_at=now - 200, now=now, interval_seconds=60)["state"], "stale")
        self.assertEqual(evaluate_freshness(last_observed_at=None, now=now, interval_seconds=60, first_due_at=now + 30)["state"], "waiting")
        self.assertEqual(evaluate_freshness(last_observed_at=None, now=now, interval_seconds=60, first_due_at=now - 30)["state"], "uncollected")
        self.assertEqual(evaluate_freshness(last_observed_at=None, now=now, interval_seconds=60, last_attempt_status="transport_error")["state"], "failed")
        self.assertEqual(evaluate_freshness(last_observed_at=now - 10, now=now, interval_seconds=60, deferred_reason="cpu_protection")["state"], "deferred")
        self.assertEqual(evaluate_freshness(last_observed_at=now - 10, now=now, interval_seconds=60, approval_required=True)["state"], "approval_required")
        self.assertEqual(evaluate_freshness(last_observed_at=now - 10, now=now, interval_seconds=60, unsupported=True)["state"], "unsupported")
        self.assertEqual(evaluate_freshness(last_observed_at=now + 60, now=now, interval_seconds=60)["state"], "clock_check_needed")
        hist = evaluate_freshness(last_observed_at=now - 300, now=now, interval_seconds=60, historical_ref_at=now - 290)
        self.assertEqual(hist["state"], "normal")
        self.assertEqual(hist["age_seconds"], 10.0)
        self.assertEqual(format_age_ko(95), "1분 35초 전")

    def test_t021_self_diagnostics_and_storage_forecast(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            data_dir.mkdir()
            (data_dir / "core.db").write_bytes(b"x" * 4096)
            (data_dir / "core.db-wal").write_bytes(b"w" * 1024)
            from types import SimpleNamespace
            now_box = [1_700_000_000]
            store = SelfDiagnosticsStore(
                root,
                clock=lambda: now_box[0],
                usage=lambda _: SimpleNamespace(total=100 * 1024**3, used=20 * 1024**3, free=80 * 1024**3),
            )
            store.record_storage_failure("disk_full", at=now_box[0])
            now_box[0] += 60
            store.update_queues(routine_pending=2)
            snap = store.snapshot()
            self.assertEqual(snap["storage"]["total_db_bytes"], 5120)
            self.assertEqual(snap["storage_failures"]["count_24h"], 1)
            self.assertEqual(snap["queues"]["routine_pending"], 2)
            plateau = compute_storage_forecast(
                [{"date": f"2026-12-0{i}", "total_bytes": 100_000_000} for i in range(1, 9)],
                disk_free_bytes=50 * 1024**3,
                retention_days_reached=True,
            )
            self.assertEqual(plateau["status"], "stable_retention_plateau")
            low = compute_storage_forecast(
                [{"date": "2026-12-01", "total_bytes": 100}, {"date": "2026-12-02", "total_bytes": 200}],
                disk_free_bytes=0,
            )
            self.assertEqual(low["status"], "low_space")


class Stage1ControlLedgerAndFix02Tests(unittest.TestCase):
    def test_fix02_isolated_ledger_hash_chain_fence_and_data_rollback(self):
        import test_update_snapshot
        from awqm.model import Radio
        from awqm.package_stage import digest
        from awqm.program_switch import apply
        from awqm.storage import Store

        harness = test_update_snapshot.SnapshotTests("runTest")
        harness.setUp()
        self.addCleanup(harness.tearDown)
        harness.prepare()
        apply(harness.installed, harness.state, harness.dest, "test", harness.archive, digest(harness.archive), harness.guard)
        harness.store.save(Radio("r:0", "r", "DEMO", "w1", "5GHz", 44, 2000, 30, 5, -94, source="aos8-cli-unvalidated"))

        ledger = ControlLedger(harness.state)
        self.assertEqual(ledger.db_path.resolve(), (harness.state / "control" / "control-ledger.db").resolve())

        act = ledger.record_action(
            request_id="req-1",
            intent_id="intent-1",
            idempotency_key="idem-1",
            ap_mac="aa:bb:cc:dd:ee:01",
            ap_name="AP-1",
            owner_wlc_id="WLC-1",
            owner_wlc_ip="192.0.2.1",
            command_scope="apboot wired-mac aa:bb:cc:dd:ee:01",
            actor="operator",
            state="SENT_OBSERVING",
            sent_at=int(time.time()),
            observation_deadline=int(time.time()) + 600,
            acquire_lock=True,
        )
        self.assertEqual(act["state"], "SENT_OBSERVING")
        self.assertTrue(bool(ledger.blocking_actions()))

        with self.assertRaises(ControlLockBusy):
            ledger.record_action(
                request_id="req-2",
                intent_id="intent-2",
                idempotency_key="idem-2",
                ap_mac="aa:bb:cc:dd:ee:02",
                ap_name="AP-2",
                owner_wlc_id="WLC-1",
                owner_wlc_ip="192.0.2.1",
                command_scope="apboot wired-mac aa:bb:cc:dd:ee:02",
                actor="operator",
                state="SENDING",
                acquire_lock=True,
            )

        with self.assertRaises(ControlRestoreBlocked):
            rollback_data(harness.installed, harness.state, harness.dest, "test", harness.guard, acknowledge=True)

        ledger.transition_action("req-1", "OBSERVED_REBOOT_COMPLETE", actor="system")
        self.assertFalse(bool(ledger.blocking_actions()))
        res = rollback_data(harness.installed, harness.state, harness.dest, "test", harness.guard, acknowledge=True)
        self.assertEqual(res["status"], "previous_program_and_data_restored_service_not_started")
        self.assertEqual(Store(harness.state / "data", mode="diagnostic").snapshot()["radios"][0]["observed_at"], 1000)
        self.assertTrue(ledger.verify_continuity()["ok"])
        self.assertEqual(ledger.get_action("req-1")["state"], "OBSERVED_REBOOT_COMPLETE")


class Stage1Fix05ScheduledCollectionTrackerTests(unittest.TestCase):
    def test_fix05_exact_rates_idempotency_maintenance_and_20_bins(self):
        t = ScheduledCollectionTracker()
        base = 1_700_000_000.0
        for i in range(60):
            sid = f"WLC-1:radio:{i}"
            ts = base + i * 60
            t.register_due(sid, command="show ap radio-summary", scheduled_at=ts, allowed_delay=10)
            if i == 0:
                t.record_outcome(sid, command="show ap radio-summary", scheduled_at=ts,
                                 started_at=ts, finished_at=ts + 1, status="success")
        s1 = t.summary(base + 3599)
        self.assertEqual(s1["execution_success_rate"], 100.0)
        self.assertEqual(s1["schedule_fulfillment_rate"], round(1 / 60 * 100, 2))
        self.assertEqual(s1["not_run"], 59)

        t.record_outcome("WLC-1:radio:0", command="show ap radio-summary", scheduled_at=base,
                         started_at=base + 2, finished_at=base + 3, status="success")
        self.assertEqual(t.summary(base + 3599)["scheduled_eligible"], 60)

        t2 = ScheduledCollectionTracker()
        for i in range(60):
            sid = f"WLC-1:radio:{i}"
            ts = base + i * 60
            t2.register_due(sid, command="show ap radio-summary", scheduled_at=ts, allowed_delay=30)
            if i < 59:
                t2.record_outcome(sid, command="show ap radio-summary", scheduled_at=ts,
                                  started_at=ts, finished_at=ts + 1, status="success")
        s2 = t2.summary(base + 59 * 60 + 5)
        self.assertEqual(s2["scheduled_eligible"], 59)
        self.assertEqual(s2["pending"], 1)
        self.assertEqual(s2["execution_success_rate"], 100.0)
        self.assertEqual(s2["schedule_fulfillment_rate"], 100.0)

        t3 = ScheduledCollectionTracker()
        for i in range(60):
            t3.register_due(f"WLC-1:radio:{i}", command="show ap radio-summary",
                            scheduled_at=base + i * 60, allowed_delay=10)
        s3 = t3.summary(base + 3599)
        self.assertIsNone(s3["execution_success_rate"])
        self.assertEqual(s3["schedule_fulfillment_rate"], 0.0)

        t4 = ScheduledCollectionTracker()
        s4 = t4.summary(base + 3599)
        self.assertIsNone(s4["execution_success_rate"])
        self.assertIsNone(s4["schedule_fulfillment_rate"])

        t5 = ScheduledCollectionTracker()
        t5.record_outcome("r1", command="show ap radio-summary", scheduled_at=base + 100,
                          started_at=base + 100, finished_at=base + 101, status="success",
                          publish_status="failed", publish_reason="disk_full")
        t5.record_outcome("inv1", command="show ap debug client-table", scheduled_at=base + 120,
                          started_at=base + 120, finished_at=base + 121, status="transport_error",
                          kind="approved_investigation")
        s5 = t5.summary(base + 200)
        self.assertEqual(s5["execution_success_rate"], 100.0)
        self.assertEqual(s5["publish_failed"], 1)
        bins = t5.bins(base + 200)
        self.assertEqual(len(bins), 20)
        self.assertTrue(any(b["state"] == "failed" and b["publish_failed"] == 1 for b in bins))


if __name__ == "__main__":
    unittest.main()
