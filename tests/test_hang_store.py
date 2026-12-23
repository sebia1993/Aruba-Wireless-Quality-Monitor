"""Synthetic AP-hang database contracts against a real, isolated SQLite core."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from awqm.hang_store import HangCapacityError, HangConflict, HangStore, backup_before_hang_rollback
from awqm.storage import Store


AP = "lab:02:00:00:00:00:01"
OTHER = "lab:02:00:00:00:00:02"


def sample(run="r1", at=100, **overrides):
    row = dict(ap_key=AP, owner_wlc_ip="192.0.2.4", cluster_group="test-1", session_gen="1",
               run_id=run, source_cmd="association", radio_id="radio-1", observed_utc=at,
               observation_quality="OBSERVED", entry_reason="H03_CLIENT_ANOMALY", stage="WATCH",
               evidence={"before":25,"after":3})
    row.update(overrides)
    return row


class HangStorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Store(Path(self.tmp.name), recover=False)
        self.addCleanup(self.base.close)
        self.now = 150
        self.ledger = HangStore(self.base, clock=lambda:self.now)

    def operator(self, request, kind, *, incident=None, **kwargs):
        p = dict(request_id=request, action_type=kind, **kwargs)
        if incident:
            p.update(incident_id=incident["incident_id"], base_revision=incident["current_revision"])
        return self.ledger.operator_action(p, actor="test_operator")

    def test_historical_cluster_membership_filters_list_detail_and_export(self):
        left = self.ledger.record_observation(sample(at=100, cluster_group="left"))
        right = self.ledger.record_observation(sample(run="r2", at=110, ap_key=OTHER,
                                                       owner_wlc_ip="192.0.2.5", cluster_group="right"))
        left_id, right_id = left, right
        windows = [("192.0.2.4", 100, 101)]
        self.assertEqual([row["incident_id"] for row in self.ledger.list_incidents(
            limit=1, owner_windows=windows)], [left_id])
        self.assertEqual(self.ledger.detail(left_id, owner_windows=windows)["incident_id"], left_id)
        self.assertIsNone(self.ledger.detail(left_id, owner_windows=windows)["ap_state"])
        self.assertTrue(self.ledger.export(left_id, owner_windows=windows)["masked"])
        for read in (self.ledger.detail, self.ledger.export):
            with self.assertRaises(KeyError):
                read(right_id, owner_windows=windows)
            with self.assertRaises(KeyError):
                read(left_id, owner_windows=[("192.0.2.4", 101, 150)])

    def test_cluster_summary_limits_owners_and_valid_membership_interval(self):
        self.ledger.record_observation(sample(at=100, cluster_group="left"))
        self.ledger.record_observation(sample(run="r2", at=110, ap_key=OTHER,
                                              owner_wlc_ip="192.0.2.5", cluster_group="right"))
        self.assertEqual(len(self.ledger.summary()), 2)
        self.assertEqual(self.ledger.summary(owner_windows=[]), [])
        self.assertEqual(self.ledger.summary(owner_windows=[("192.0.2.4", 101, 150)]), [])
        selected = self.ledger.summary(owner_windows=[("192.0.2.4", 100, 150)])
        self.assertEqual([r["cluster_group"] for r in selected], ["left"])

    def test_noc_read_is_scoped_and_uses_the_established_badge_gate(self):
        self.ledger.record_observation(sample(at=100,stage="SUSTAINED",entry_reason="H01_AP_MISSING"))
        self.ledger.record_observation(sample("other",at=110,ap_key=OTHER,
                                              owner_wlc_ip="192.0.2.5",stage="SUSPECTED"))
        reader = HangStore(self.base,readonly=True)
        self.assertEqual(reader.noc_current_rows(now=120,owner_windows=[("192.0.2.4",100,130)]),[
            {"ap_key":AP,"owner_wlc_ip":"192.0.2.4","stage":"SUSTAINED","last_valid_utc":100,
             "active_incident_id":reader.list_incidents(ap_key=AP)[0]["incident_id"]}])
        self.assertEqual(reader.noc_current_rows(now=120,owner_windows=[("192.0.2.4",101,130)]),[])
        self.assertIsNone(reader.noc_current_rows(now=120,owner_windows=[("192.0.2.4",0,120)]))
        self.assertIsNone(reader.noc_current_rows(now=120,owner_windows=[]))
        self.assertEqual(reader.noc_current_rows(now=761,owner_windows=[("192.0.2.4",0,1000)]),[])

    def test_review_interval_requires_exact_open_incident_and_authorized_first_observation(self):
        self.ledger.record_observation(sample(at=100,stage="SUSPECTED",entry_reason="H01_AP_MISSING"))
        self.now=760
        self.ledger.record_observation(sample(run="next",at=760,stage="SUSTAINED",entry_reason="H01_AP_MISSING"))
        reader=HangStore(self.base,readonly=True)
        self.assertEqual(reader.noc_current_rows(now=760,owner_windows=[("192.0.2.4",100,761)],review=True)[0]
                         ["first_observed_utc"],100)
        self.assertIsNone(reader.noc_current_rows(now=760,owner_windows=[("192.0.2.4",101,761)],review=True)[0]
                          ["first_observed_utc"])

    def test_partial_results_and_ambiguous_owner_windows_are_not_current_counts(self):
        for n in range(129):
            ap=f"lab:02:00:00:00:00:{n:02x}"
            self.ledger.record_observation(sample(str(n),at=100,ap_key=ap,stage="SUSPECTED"))
        reader = HangStore(self.base,readonly=True)
        self.assertIsNone(reader.noc_current_rows(now=120,owner_windows=[("192.0.2.4",0,130)]))
        self.assertIsNone(reader.noc_current_rows(now=120,owner_windows=[
            ("192.0.2.4",100,130),("192.0.2.4",40,140)]))

    def test_migration_backup_rollback_and_legacy_data(self):
        # Both snapshots survive and still open with the previous Store schema.
        backup = self.base.root / "core.db.pre-v1.5.bak"
        with closing(sqlite3.connect(backup)) as old:
            self.assertEqual(old.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(old.execute("SELECT * FROM metadata WHERE key='mode'").fetchone(), ("mode","diagnostic"))
            self.assertFalse(old.execute("SELECT 1 FROM sqlite_schema WHERE name GLOB 'hang_*'").fetchall())
        self.ledger.record_observation(sample())
        saved = backup_before_hang_rollback(self.base.root)
        with closing(sqlite3.connect(saved)) as latest:
            self.assertEqual(latest.execute("SELECT count(*) FROM hang_events").fetchone()[0], 1)
            self.assertEqual(latest.execute("PRAGMA quick_check").fetchone(), ("ok",))
        with Store(self.base.root, recover=False) as legacy:
            self.assertEqual(legacy.snapshot()["mode"], "diagnostic")

    def test_readonly_historical_view_never_creates_tables_or_writes(self):
        with TemporaryDirectory() as tmp:
            with Store(tmp, recover=False) as unmodified:
                view = HangStore(unmodified, readonly=True)
                self.assertEqual(view.list_incidents(), [])
                self.assertIsNone(view.ap_summary(AP))
                self.assertEqual(view.summary(), [])
                with self.assertRaises(PermissionError):
                    view.record_observation(sample())
                self.assertFalse((Path(tmp) / "core.db.pre-v1.5.bak").exists())

    def test_radio_dedupe_same_run_and_heartbeat_revisions(self):
        ids = self.ledger.record_observations([sample(),sample(radio_id="radio-2"),sample(ap_key=OTHER),sample()])
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(ids[0], ids[3])
        self.assertNotEqual(ids[0], ids[2])
        for sec in range(101,161):
            self.ledger.record_observation(sample("heartbeat-" + str(sec), sec))
        self.assertEqual(self.ledger.detail(ids[0])["current_revision"], 2)
        self.assertEqual(self.ledger.ap_summary(AP)["last_valid_utc"], 160)
        item = self.operator("test","CONFIRM_IMPACT",incident=self.ledger.detail(ids[0]),symptom_type="DATA_STALL")
        self.assertEqual(item["current_revision"], 3)
        self.assertEqual(len(self.ledger.detail(ids[0],revision=1)["events"]), 1)
        self.assertEqual(len(self.ledger.list_incidents(limit=1,offset=1)), 1)
        with self.assertRaises(ValueError):
            self.ledger.list_incidents(limit=101)

    def test_actual_receipt_registration_and_auto_candidate_time(self):
        incident_id = self.ledger.record_observation(sample(at=100))
        self.now = 400
        report = self.operator("q1","REPORT",ap_key=AP,symptom_type="CONNECTION_FAILURE")
        self.assertEqual(report["incident_id"], incident_id)
        self.assertEqual(report["first_registered_utc"], 400)
        self.assertIsNone(report["first_report_utc"])
        self.assertIsNone(report["lead_seconds"])
        reported = self.operator("q2","REPORT",incident=report,symptom_type="DATA_STALL",action_utc=125)
        self.assertEqual(reported["first_report_utc"], 125)
        self.assertEqual(reported["first_observed_utc"], 100)
        self.assertEqual(reported["first_auto_utc"], 150)
        self.assertEqual(reported["lead_seconds"], -25)
        self.assertCountEqual(reported["symptom_flags"], ["CONNECTION_FAILURE", "DATA_STALL"])
        self.assertEqual(self.ledger.detail(incident_id)["actions"][1]["action_utc"], None)
        with self.assertRaises(ValueError):
            self.operator("bad","REPORT",ap_key="ambiguous",symptom_type="DATA_STALL")

    def test_resolution_per_symptom_on_original_ap_and_late_action(self):
        report = self.operator("a","REPORT",ap_key=AP,symptom_type="DATA_STALL",action_utc=105)
        both = self.operator("b","CONFIRM_IMPACT",incident=report,symptom_type="CONNECTION_FAILURE",action_utc=110)
        connection = self.operator("c","RETEST",incident=both,symptom_type="CONNECTION_FAILURE",
                                   retest_result="SUCCESS",original_ap=True,action_utc=120)
        self.assertEqual(connection["service_impact"], "IMPACT_CONFIRMED")
        neighbor = self.operator("d","RETEST",incident=connection,symptom_type="DATA_STALL",
                                 retest_result="SUCCESS",original_ap=False,action_utc=130)
        self.assertIsNone(neighbor["service_recovered_utc"])
        recovered = self.operator("e","RETEST",incident=neighbor,symptom_type="DATA_STALL",
                                  retest_result="SUCCESS",original_ap=True,action_utc=135)
        self.assertEqual(recovered["service_impact"], "RECOVERY_CONFIRMED")
        self.assertEqual(recovered["service_recovered_utc"], 135)
        self.assertIsNone(recovered["recovered_utc"])
        late = self.operator("f","RETEST",incident=recovered,symptom_type="DATA_STALL",
                             retest_result="FAILURE",original_ap=True,action_utc=133)
        self.assertEqual(late["service_recovered_utc"], 135)

    def test_concurrent_request_and_revision_conflict(self):
        data = {"request_id":"same", "action_type":"REPORT", "ap_key":AP, "symptom_type":"DATA_STALL"}
        def post(_):
            return self.ledger.operator_action(data, actor="test_operator")
        with ThreadPoolExecutor(max_workers=5) as pool:
            ids = [r["incident_id"] for r in pool.map(post,range(10))]
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(len(self.ledger.detail(ids[0])["actions"]), 1)
        with self.assertRaises(HangConflict):
            self.ledger.operator_action(dict(data,note="different"), actor="test_operator")
        report = self.ledger.detail(ids[0])
        self.operator("second","MITIGATION",incident=report,note="local-only")
        with self.assertRaises(HangConflict):
            self.operator("third","CLOSE",incident=report)

    def test_observed_recovery_does_not_close_unresolved_operator_symptoms(self):
        ident = self.ledger.record_observation(sample())
        self.operator("report", "REPORT", incident=self.ledger.detail(ident), symptom_type="DATA_STALL")
        self.ledger.record_observation(sample("recovered",130,stage="RECOVERED",close_reason="RECOVERED_OBSERVED"))
        item = self.ledger.detail(ident)
        self.assertEqual(item["recovered_utc"], 130)
        self.assertIsNone(item["closed_utc"])
        final = self.operator("retest", "RETEST", incident=item, symptom_type="DATA_STALL",
                              retest_result="SUCCESS", original_ap=True)
        self.assertEqual(final["closed_utc"], self.now)
        self.assertEqual(final["service_recovered_utc"], self.now)

    def test_h6_joined_retests_keep_observed_case_open_until_newer_original_ap_success(self):
        ident = self.ledger.record_observation(sample(at=100))
        open_item = self.operator("h6-report", "REPORT", incident=self.ledger.detail(ident),
                                  symptom_type="DATA_STALL", action_utc=110)
        self.assertEqual(open_item["incident_id"], ident)
        self.ledger.record_observation(sample("h6-observed", 120, stage="RECOVERED",
                                              close_reason="RECOVERED_OBSERVED"))
        observed = self.ledger.detail(ident)
        self.assertEqual(observed["recovered_utc"], 120)
        self.assertIsNone(observed["closed_utc"])

        def retest(name, incident, at, result, *, original=True):
            return self.operator(name, "RETEST", incident=incident, symptom_type="DATA_STALL",
                                 action_utc=at, retest_result=result, original_ap=original)

        failed = retest("h6-failed", observed, 130, "FAILURE")
        neighbor = retest("h6-neighbor", failed, 135, "SUCCESS", original=False)
        delayed = retest("h6-delayed", neighbor, 125, "SUCCESS")
        for item in (failed, neighbor, delayed):
            self.assertEqual(item["incident_id"], ident)
            self.assertIsNone(item["service_recovered_utc"])
            self.assertIsNone(item["closed_utc"])
        self.assertEqual(self.ledger.ap_summary(AP)["active_incident_id"], ident)

        final = retest("h6-success", delayed, 140, "SUCCESS")
        self.assertEqual(final["incident_id"], ident)
        self.assertEqual(final["recovered_utc"], 120)
        self.assertEqual(final["service_recovered_utc"], 140)
        self.assertEqual(final["close_reason"], "RECOVERED_OBSERVED")
        self.assertIsNone(self.ledger.ap_summary(AP)["active_incident_id"])
        detail = self.ledger.detail(ident)
        self.assertEqual([a["action_utc"] for a in detail["actions"]], [140, 125, 135, 130, 110])

    def test_restart_stale_replay_and_owner_change(self):
        i = self.ledger.record_observation(sample(snapshot={"state":"synthetic"}))
        duplicate_handle = HangStore(self.base, clock=lambda:self.now)
        self.assertEqual(duplicate_handle.ap_summary(AP)["observation_quality"], "OBSERVED")
        restarted = Store(self.base.root, recover=False)
        self.addCleanup(restarted.close)
        self.ledger = HangStore(restarted, clock=lambda:self.now)
        before = self.ledger.open_states()[0]
        self.assertEqual(before["observation_quality"], "UNKNOWN")
        self.assertEqual(before["snapshot"]["state"], "synthetic")
        self.ledger.record_observation(sample("late",99,stage="RECOVERED",close_reason="RECOVERED_OBSERVED"))
        self.assertIsNone(self.ledger.detail(i)["closed_utc"])
        self.ledger.record_observation(sample("good",102))
        self.assertEqual(self.ledger.ap_summary(AP)["observation_quality"], "OBSERVED")
        self.ledger.record_observation(sample("early",103,owner_wlc_ip="192.0.2.5"))
        self.assertIsNone(self.ledger.detail(i)["closed_utc"])
        self.ledger.record_observation(sample("transfer",104,owner_wlc_ip="192.0.2.5",
                                             entry_reason=None,event_type="OWNER_CHANGED"))
        self.assertEqual(self.ledger.detail(i)["close_reason"], "OWNER_CHANGED")
        self.assertIsNone(self.ledger.detail(i)["recovered_utc"])
        second = self.ledger.record_observation(sample("new",106,owner_wlc_ip="192.0.2.5"))
        self.assertNotEqual(i, second)
        self.assertEqual(self.ledger.record_observation(sample()), i)
        with self.assertRaises(HangConflict):
            self.operator("unlinked-past","REPORT",ap_key=AP,symptom_type="DATA_STALL",action_utc=100)
        old = self.ledger.detail(i)
        self.operator("late-old","MITIGATION",incident=old)
        self.assertEqual(self.ledger.ap_summary(AP)["active_incident_id"], second)

    def test_packet_history_transition_requires_explicit_durable_close(self):
        first=self.ledger.record_observation(sample())
        check=self.ledger.packet_incident_transition
        owner="192.0.2.4"
        self.assertTrue(check(owner,AP,"1",None,first))
        self.assertFalse(check(owner,AP,"2",None,first))
        self.assertFalse(check(owner,OTHER,"1",None,first))
        self.operator("close-packet","CLOSE",incident=self.ledger.detail(first))
        self.assertFalse(check(owner,AP,"1",first,first))
        self.now=170
        second=self.ledger.record_observation(sample("second",160))
        self.assertNotEqual(first,second)
        self.assertTrue(check(owner,AP,"1",first,second))
        self.assertFalse(check(owner,AP,"1","absent",second))

    def test_natural_packet_recovery_allows_next_clean_incident_not_remap_veto(self):
        first=self.ledger.record_observation(sample())
        self.ledger.record_observation(sample("recovered",130,stage="RECOVERED",close_reason="RECOVERED_OBSERVED"))
        self.assertIsNotNone(self.ledger.detail(first)["closed_utc"])
        self.now=170
        second=self.ledger.record_observation(sample("next",160))
        check=self.ledger.packet_incident_transition
        self.assertTrue(check("192.0.2.4",AP,"1",first,second,require_operator_close=False))
        self.assertFalse(check("192.0.2.4",AP,"1",first,second,require_operator_close=True))
        self.assertFalse(check("192.0.2.4",AP,"wrong-session",first,second,require_operator_close=False))

    def test_raw_pruning_capacity_and_atomic_batch(self):
        open_id, closed_id = self.ledger.record_observations([
            sample(evidence={"raw":"local text", "before":5}),
            sample(ap_key=OTHER,evidence={"raw":"local text", "before":7})])
        self.operator("close","CLOSE",incident=self.ledger.detail(closed_id))
        self.now += 14 * 86400 + 1
        self.assertEqual(self.ledger.prune_raw(), 1)
        old = self.ledger.detail(closed_id,revision=1)["events"][0]
        self.assertEqual((old["raw_expired"],old["evidence"]), (1,{"before":7}))
        self.assertEqual(self.ledger.detail(open_id)["events"][0]["evidence"]["raw"], "local text")
        with patch("awqm.hang_store.MAX_EVENTS",3), self.assertRaises(HangCapacityError):
            self.ledger.record_observation(sample("new",200,stage="SUSTAINED"))
        self.assertEqual(self.ledger.detail(open_id)["current_revision"], 1)
        with self.assertRaises(ValueError):
            self.ledger.record_observations([sample("new",200,stage="SUSTAINED"),
                                            sample("oversize",210,snapshot={"x":"한"*25000})])
        self.assertEqual(self.ledger.detail(open_id)["current_revision"], 1)

    def test_partial_snapshot_merge_stays_in_one_verified_owner_session(self):
        self.ledger.record_observation(sample(snapshot={"source_sample_counts":{"association":5},
            "baseline":8,"investigation_wait_reason":"CPU_PROTECTED"}))
        self.ledger.record_observation(sample("radio",101,source_cmd="show ap radio-summary",
            snapshot={"source_sample_counts":{"radio":2}, "observed_members":2},entry_reason=None))
        snap = self.ledger.ap_summary(AP)["snapshot"]
        self.assertEqual(snap["source_sample_counts"], {"association":5,"radio":2})
        self.assertEqual(snap["source_evidence"]["association"]["baseline"], 8)
        self.assertEqual(snap["investigation_wait_reason"], "CPU_PROTECTED")
        self.ledger.record_observation(sample("miss",102,observation_quality="UNKNOWN",entry_reason=None,
            snapshot={"reason":"TABLE_OR_IDENTITY_UNAVAILABLE","investigation_wait_reason":None}))
        snap = self.ledger.ap_summary(AP)["snapshot"]
        self.assertEqual(snap["source_sample_counts"], {"association":0,"radio":2})
        self.assertEqual(snap["source_evidence"]["radio"]["observed_members"], 2)
        self.assertIsNone(snap["investigation_wait_reason"])
        self.assertNotIn("baseline",snap["source_evidence"]["association"])
        self.ledger.record_observation(sample("reconnected",103,session_gen="new",entry_reason=None,
                                              snapshot={"source_sample_counts":{"association":1}}))
        snap = self.ledger.ap_summary(AP)["snapshot"]
        self.assertEqual(snap["source_sample_counts"], {"association":1})
        self.assertNotIn("radio",snap["source_evidence"])

    def test_radio_badge_does_not_revive_on_an_active_heartbeat(self):
        radio = "show ap radio-summary"
        active = "show ap active details"

        def observe(run, at, source, quality="OBSERVED", reason=None, ap=AP, session="1"):
            return self.ledger.record_observation(sample(
                run, at, ap_key=ap, source_cmd=source, session_gen=session,
                observation_quality=quality, entry_reason=reason,
                stage="SUSTAINED" if reason else None,
            ))

        def badge(ap, now=None):
            return self.ledger.page_status([ap], now=now)[ap]["badge"]

        def suspected(now=None):
            return self.ledger.summary(now=now)[0]["suspected"]

        incident = observe("radio-first", 100, radio, reason="H02_RADIO_BSSID_MISSING")
        observe("other-first", 100, active, reason="H01_AP_MISSING", ap=OTHER)
        self.assertEqual((badge(AP, 100), suspected(100)), ("SUSTAINED", 2))
        observe("unknown", 160, radio, "UNKNOWN")
        observe("active", 220, active)
        with self.subTest("Unknown Radio does not erase other AP badges or incident history"):
            self.assertEqual((badge(AP), badge(OTHER), suspected()), (None, "SUSTAINED", 1))
            self.assertIsNone(self.ledger.detail(incident)["closed_utc"])

        observe("radio-confirm", 280, radio, reason="H02_RADIO_BSSID_MISSING")
        self.assertEqual((badge(AP, 280), suspected(280)), ("SUSTAINED", 2))
        observe("active-newer", 941, active)
        with self.subTest("An older Radio result is not kept fresh by Active"):
            self.assertEqual((badge(AP, 941), suspected(941)), (None, 0))

        observe("radio-confirm-newer", 1000, radio, reason="H02_RADIO_BSSID_MISSING")
        observe("new-session", 1060, active, session="2")
        with self.subTest("The previous session's Radio result cannot qualify"):
            self.assertEqual((badge(AP, 1060), suspected(1060)), (None, 0))

    def test_optional_packet_only_badge_ages_out_despite_current_active_heartbeat(self):
        event = sample("packet", 100, source_cmd="verified-client-table", stage="SUSPECTED",
                       evidence={"reason":"RECENT_ACTIVE_BIDIRECTIONAL_STALL",
                                 "distinct_clients":3, "consecutive_intervals":3,
                                 "independent_radio_error":True})
        incident = self.ledger.record_observation(event)
        self.assertEqual("SUSPECTED", self.ledger.page_status([AP], now=100)[AP]["badge"])
        self.ledger.record_observation(sample("routine", 245, source_cmd="show ap active details",
                                              entry_reason=None, stage=None, snapshot={}))
        self.assertEqual("SUSPECTED", self.ledger.page_status([AP], now=250)[AP]["badge"])
        self.assertIsNone(self.ledger.page_status([AP], now=251)[AP]["badge"])
        self.assertEqual((1, 0), (self.ledger.summary(now=251)[0]["observed"],
                                  self.ledger.summary(now=251)[0]["suspected"]))
        self.assertIsNone(self.ledger.detail(incident)["closed_utc"])

    def test_fresh_packet_evidence_after_exclusion_does_not_use_old_radio_history(self):
        radio = "show ap radio-summary"
        incident = self.ledger.record_observation(sample(
            "old-radio", 100, source_cmd=radio, entry_reason="H02_RADIO_BSSID_MISSING", stage="SUSTAINED"))
        self.assertEqual(self.ledger.page_status([AP], now=100)[AP]["badge"], "SUSTAINED")
        self.ledger.record_observation(sample("excluded", 120, source_cmd="show ap active details",
            entry_reason=None, stage=None, observation_quality="SUPPRESSED", snapshot={"reason":"EXCLUDED_POLICY"}))
        fresh = self.ledger.record_observation(sample("fresh-packet", 140, source_cmd="verified-client-table",
            stage="SUSPECTED", evidence={"reason":"RECENT_ACTIVE_BIDIRECTIONAL_STALL",
                "distinct_clients":3, "consecutive_intervals":3, "independent_radio_error":True}))
        self.assertEqual(fresh, incident)
        self.assertEqual(self.ledger.page_status([AP], now=140)[AP]["badge"], "SUSPECTED")
        self.ledger.record_observation(sample("new-active", 285, source_cmd="show ap active details",
            entry_reason=None, stage=None, snapshot={}))
        self.assertIsNone(self.ledger.page_status([AP], now=291)[AP]["badge"])
        self.assertIsNone(self.ledger.detail(incident)["closed_utc"])

    def test_packet_only_badge_does_not_follow_new_session(self):
        self.ledger.record_observation(sample(
            "packet", 100, source_cmd="verified-client-table", stage="SUSPECTED",
            evidence={"reason":"RECENT_ACTIVE_BIDIRECTIONAL_STALL","distinct_clients":3,
                      "consecutive_intervals":3,"confirmed_data_failure":True}))
        self.ledger.record_observation(sample("new-session", 110, source_cmd="show ap active details",
                                              entry_reason=None, stage=None, session_gen="2", snapshot={}))
        self.assertIsNone(self.ledger.page_status([AP], now=110)[AP]["badge"])

    def test_committed_hang_observation_respects_alert_mode_and_per_incident_delivery(self):
        from types import SimpleNamespace
        from awqm.hang_detection import PassiveMonitor
        from awqm.service_config import HangPolicy

        policy = [HangPolicy(mode="shadow")]
        recorded = []
        runtime = PassiveMonitor(self.base, {}, lambda: policy[0])
        runtime.alert_publish = lambda event: recorded.append(event) or True
        worker = SimpleNamespace(instance_id="fixture", generation=1, wall=lambda: self.now)
        proof = ("192.0.2.4", "synthetic")
        rows = [sample("initial", self.now, session_gen="fixture:1", source_cmd="show ap radio-summary",
                       entry_reason="H02_RADIO_BSSID_MISSING", stage="SUSTAINED",
                       snapshot={"ap_name":"safe-test-ap"})]
        runtime._commit(rows, worker, proof, 0)
        self.assertEqual([], recorded)
        policy[0] = HangPolicy(mode="alert")
        for tick, ap in ((1, AP), (2, AP), (3, OTHER)):
            self.now += 1
            runtime._commit([dict(rows[0], ap_key=ap, run_id=str(tick), observed_utc=self.now)],
                            worker, proof, tick)
        self.assertEqual(2, len(recorded))
        self.assertEqual(2, len({event["incident_id"] for event in recorded}))
        self.assertTrue(all(event["kind"] == "hang_suspect" for event in recorded))
        self.assertNotIn(AP, json.dumps(recorded))
        self.assertNotIn(proof[0], json.dumps(recorded))

    def test_existing_ledger_gains_private_alert_state_without_losing_history(self):
        incident = self.ledger.record_observation(sample())
        core = self.ledger.path
        self.base.close()
        with closing(sqlite3.connect(core)) as old:
            old.execute("DROP TABLE hang_alert_cooldown")
            old.commit()
        with Store(core.parent, recover=False) as updated:
            ledger = updated.hang
            self.assertEqual(ledger.detail(incident)["incident_id"], incident)
            with closing(sqlite3.connect(core)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM hang_alert_cooldown").fetchone()[0], 0)

    def test_same_open_incident_cooldown_survives_fresh_store_and_runtime(self):
        from types import SimpleNamespace
        from awqm.hang_detection import PassiveMonitor
        from awqm.service_config import HangPolicy

        delivered = []
        def record(store, generation, moment, run, ap=AP, publish=True):
            runtime = PassiveMonitor(store, {}, lambda: HangPolicy(mode="alert"))
            runtime.alert_publish = lambda event: (delivered.append(event) or True) if publish else False
            worker = SimpleNamespace(instance_id="fixture", generation=generation, wall=lambda: moment)
            runtime._commit([sample(run, moment, ap_key=ap, session_gen=f"fixture:{generation}",
                                    source_cmd="show ap radio-summary",
                                    entry_reason="H02_RADIO_BSSID_MISSING", stage="SUSTAINED")],
                            worker, ("192.0.2.4", "synthetic"), 0)
        start = 10000
        root = self.base.root
        record(self.base, 1, start, "first")
        self.assertEqual(len(delivered), 1)
        first = delivered[0]["incident_id"]
        self.base.close()
        with Store(root, recover=False) as reopened:
            record(reopened, 2, start + 600, "same-after-restart")
            self.assertEqual(len(delivered), 1, "same active incident notified again after restart")
            record(reopened, 2, start + 601, "other-rejected", OTHER, publish=False)
            record(reopened, 2, start + 602, "other-accepted", OTHER)
            self.assertEqual(len(delivered), 2)
            self.assertNotEqual(first, delivered[1]["incident_id"])
            record(reopened, 2, start + 1799, "same-inside")
            self.assertEqual(len(delivered), 2)
            record(reopened, 2, start + 1800, "same-boundary")
            self.assertEqual(len(delivered), 3)
            self.assertEqual(first, delivered[2]["incident_id"])

    def test_masked_exports_drop_site_fields_and_salt_each_batch(self):
        private = dict(client_mac="02:00:02:ab:cd:ef", username="secret-user",
                       raw="secret-user 192.0.2.22", client_ip="192.0.2.22", before=44)
        i = self.ledger.record_observation(sample(evidence=private))
        self.ledger.record_observation(sample("new",110,stage="SUSTAINED",evidence=private))
        self.operator("report","REPORT",incident=self.ledger.detail(i),symptom_type="DATA_STALL",note="secret note")
        first = self.ledger.export(i)
        a,b = (e["evidence"]["client_macs"][0] for e in first["events"][:2])
        self.assertEqual(a,b)
        self.assertTrue(a.startswith("02:00:02:"))
        self.assertNotEqual(a, self.ledger.export(i)["events"][0]["evidence"]["client_macs"][0])
        encoded = json.dumps(first)
        for forbidden in ("secret", "192.0.2.", AP, "test_operator", "02:00:02:ab:cd:ef", "radio-1"):
            self.assertNotIn(forbidden, encoded)


class GuardedHangRollbackTests(unittest.TestCase):
    def test_actual_rollback_restores_legacy_core_and_retains_displaced_evidence(self):
        import test_data_rollback
        scenario = test_data_rollback.DataRollbackTests()
        scenario.setUp()
        self.addCleanup(scenario.doCleanups)
        scenario.switch_and_write()
        ident = scenario.store.hang.record_observation(sample())
        unrelated = scenario.state / "data/core.db.pre-rollback-v1.5.bak"
        unrelated.write_bytes(b"previous local backup")
        result = scenario.undo()
        self.assertTrue(result["newer_data_preserved"])
        self.assertTrue(result["config_secrets_unchanged"])
        self.assertEqual((scenario.installed/"AWQM.exe").read_bytes(), b"old")
        saved = scenario.dest.parent / (scenario.dest.name + ".data-rollback") / "displaced/data"
        self.assertEqual((saved / unrelated.name).read_bytes(), b"previous local backup")
        [candidate] = saved.glob("core.db.pre-rollback-v1.5.bak.*.bak")
        with closing(sqlite3.connect(candidate)) as db:
            self.assertEqual(db.execute("SELECT incident_id FROM hang_incidents").fetchone()[0], ident)
        with closing(sqlite3.connect(scenario.state/"data/core.db")) as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_schema WHERE name='hang_incidents'").fetchone())
