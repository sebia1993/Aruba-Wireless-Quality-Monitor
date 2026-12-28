"""RE-004 (S01) tests: separated Radio observation status, display freshness, and unidentified references."""
import json
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from awqm.aos8 import ControllerSnapshot, active_details, associations, inventory, merge_radios, radio_summary
from awqm.diagnostic_view import DiagnosticView
from awqm.device_monitor import DeviceMonitor
from awqm.engine import Engine
from awqm.field_validation import Approval
from awqm.local_diagnostics import LocalDiagnostics, _LocalStore
from awqm.model import Radio
from awqm.operations_overview import summarize
from awqm.quality_ledger import QualityLedger
from awqm.radio_observation_status import (
    DISPLAY_GRACE_SECONDS,
    OBSERVATION_STATUSES,
    evaluate_display_freshness,
    scheduled_radio_window,
)
from awqm.diagnostic_runtime import DashboardPublication
from awqm.storage import Store
from awqm.worker import ControllerWorker
from test_aos8 import sample
from test_device_monitor import Session as MonitorSession, profile as monitor_profile, until


class Clock:
    def __init__(self, start=1000):
        self.t = start

    def now(self):
        return self.t


class FakeSession:
    def __init__(self, responses, *, key_bytes=b"synthetic-s01-key"):
        self.responses = dict(responses)
        self.calls = []
        self.closed = False
        self._key = key_bytes

    def open(self):
        self.closed = False

    def run(self, name, timeout=30):
        self.calls.append(name)
        value = self.responses[name]
        if isinstance(value, Exception):
            raise value
        return value

    def close(self):
        self.closed = True


def _base_responses():
    inv, active, radio, assoc = sample()
    return {
        "show cpuload": "user 10%, system 10%, idle 80%",
        "show ap radio-summary": radio,
        "show ap database long": inv,
        "show ap active details": active,
        "show ap association": assoc,
        "show version": "ArubaOS (MODEL: Fixture), Version 8.10.0.0",
    }


def _drive_cycle(worker, engine, view, clock, *, ticks=5):
    for _ in range(ticks):
        reading = worker.tick()
        engine.pulse(external_frames={worker.controller: engine.observation_frame(worker, reading)})
    result = engine.pulse(external_frames={})
    available = not result.get("storage_error") and not result.get("paused")
    view.publish(
        result,
        engine.published_radios if available else (),
        available=available,
        quality=engine.field_quality,
    )
    return result


class RadioObservationStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "data", mode="diagnostic")
        self.ledger = QualityLedger(self.store)

    def test_display_freshness_boundaries_and_clock_skew(self):
        self.assertEqual(scheduled_radio_window(60), 60 + DISPLAY_GRACE_SECONDS)
        self.assertEqual(scheduled_radio_window(600), 600 + DISPLAY_GRACE_SECONDS)
        self.assertEqual(scheduled_radio_window(None, mode="safe"), 180 + DISPLAY_GRACE_SECONDS)
        self.assertEqual(scheduled_radio_window(None, mode="standard"), 60 + DISPLAY_GRACE_SECONDS)

        # 60s boundary
        self.assertEqual(evaluate_display_freshness(1000, 1090, scheduled_interval=60)[:2], (True, "ok"))
        self.assertEqual(evaluate_display_freshness(1000, 1091, scheduled_interval=60)[:2], (False, "refresh_delayed"))

        # 600s boundary
        self.assertEqual(evaluate_display_freshness(1000, 1630, scheduled_interval=600)[:2], (True, "ok"))
        self.assertEqual(evaluate_display_freshness(1000, 1631, scheduled_interval=600)[:2], (False, "refresh_delayed"))

        # Backward clock jump / future sample is never fresh.
        self.assertEqual(evaluate_display_freshness(1000, 999, scheduled_interval=600)[:2], (False, "clock_skew"))

        # Bogus far-future next_due_at cannot extend freshness unboundedly.
        fresh, reason, limit = evaluate_display_freshness(
            1000, 1700, scheduled_interval=600, next_due_at=999999
        )
        self.assertFalse(fresh)
        self.assertEqual(reason, "refresh_delayed")
        self.assertEqual(limit, 600 + 2 * DISPLAY_GRACE_SECONDS)

    def test_fresh_radio_success_and_unattested_quality_simultaneous(self):
        clock = Clock(1000)
        session = FakeSession(_base_responses())
        worker = ControllerWorker("WLC-1", lambda: session, clock.now, clock.now, mode="standard")
        engine = Engine([worker], self.store, clock=clock.now, wall=clock.now, quality_ledger=self.ledger)
        self.addCleanup(engine.close)
        view = DiagnosticView(self.store, clock.now, key=b"fixture-s01", incidents=self.ledger.incidents)

        _drive_cycle(worker, engine, view, clock)
        page = view.page()
        self.assertTrue(page["available"])
        self.assertEqual(page["total"], 2)
        for row in page["rows"]:
            self.assertEqual(row["freshness"], "observed")
            self.assertEqual(row["observation_status"], "observed")
            self.assertEqual(row["observation_reason"], "ok")
            self.assertTrue(row["strict_fresh"])
            self.assertTrue(row["display_fresh"])
            self.assertEqual(row["quality"], "unvalidated")
            self.assertEqual(row["attestation_status"], "unattested")
            self.assertEqual(row["attestation_reason"], "field_approval_missing")
            self.assertIsNone(row["quality_score"])
            self.assertEqual(row["risk_status"], "UNKNOWN")

        obs = page["radio_observation"]
        self.assertEqual(obs["publication"]["status"], "ok")
        self.assertTrue(obs["display_error_not_outage"])
        self.assertEqual(obs["controllers"]["denominator"], 1)
        self.assertEqual(obs["controllers"]["by_observation_status"]["observed"], 1)
        self.assertEqual(obs["radios"]["observation"]["denominator"], 2)
        self.assertEqual(obs["radios"]["observation"]["by_status"]["observed"], 2)
        self.assertEqual(obs["radios"]["attestation"]["denominator"], 2)
        self.assertEqual(obs["radios"]["attestation"]["by_status"]["unattested"], 2)
        self.assertEqual(obs["radios"]["attestation"]["by_status"]["attested"], 0)
        self.assertEqual(obs["radios"]["unidentified_reference"]["count"], 0)

        overview = summarize(view, {}, source="desktop")
        self.assertEqual(overview["kpis"]["radios"], 2)
        self.assertIsNone(overview["kpis"]["attention"])
        self.assertEqual(overview["radio_observation"]["radios"]["observation"]["by_status"]["observed"], 2)
        self.assertEqual(overview["radio_observation"]["radios"]["attestation"]["by_status"]["unattested"], 2)

    def test_600s_schedule_preserves_strict_analysis_and_separates_display_freshness_and_unidentified(self):
        clock = Clock(1000)
        session = FakeSession(_base_responses())
        worker = ControllerWorker("WLC-1", lambda: session, clock.now, clock.now, mode="safe")
        engine = Engine([worker], self.store, clock=clock.now, wall=clock.now, quality_ledger=self.ledger)
        self.addCleanup(engine.close)
        view = DiagnosticView(self.store, clock.now, key=b"fixture-s01", incidents=self.ledger.incidents)

        # Simulate desktop 600s schedule (RADIO=600s, ACTIVE=1200s, INVENTORY=6000s).
        worker.sync_desktop_observation(schedule={
            "show cpuload": {"interval": 600, "next_due_at": 1600},
            "show ap radio-summary": {"interval": 600, "next_due_at": 1600},
            "show ap active details": {"interval": 1200, "next_due_at": 2200},
            "show ap database long": {"interval": 6000, "next_due_at": 7000},
        })
        _drive_cycle(worker, engine, view, clock)
        self.assertEqual(view.page()["total"], 2)

        # At t=1200: strict active AP TTL (150s) has expired, but next scheduled poll is t=1600.
        clock.t = 1200
        self.assertIsNone(worker.snapshot())
        result = engine.pulse(external_frames={})
        view.publish(result, engine.published_radios, available=True, quality=engine.field_quality)
        page = view.page()
        self.assertEqual(result["coherent_controllers"], 0)
        self.assertEqual(page["total"], 2)
        for row in page["rows"]:
            # Strict freshness stays fail-closed, while display freshness knows we're inside the 600s schedule.
            self.assertEqual(row["freshness"], "stale_or_unconfirmed")
            self.assertFalse(row["strict_fresh"])
            self.assertTrue(row["display_fresh"])
            self.assertEqual(row["observation_status"], "observed")
            self.assertEqual(row["observation_reason"], "within_scheduled_interval")
            self.assertEqual(row["attestation_status"], "unattested")
            self.assertEqual(row["attestation_reason"], "strict_window_elapsed")

        # At t=1600: fresh Radio runs on schedule while Active AP is still from t=1000 (due at t=2200).
        clock.t = 1600
        fresh_radio = radio_summary(session.responses["show ap radio-summary"])
        worker._record("show ap radio-summary", "success", fresh_radio, observed_at=1600)
        worker.sync_desktop_observation(schedule={
            "show cpuload": {"interval": 600, "next_due_at": 2200},
            "show ap radio-summary": {"interval": 600, "next_due_at": 2200},
            "show ap active details": {"interval": 1200, "next_due_at": 2200},
            "show ap database long": {"interval": 6000, "next_due_at": 7000},
        })
        result = engine.pulse(external_frames={})
        view.publish(result, engine.published_radios, available=True, quality=engine.field_quality)
        page = view.page()

        # Strict DB rows were NOT overwritten with t=1600 and are NOT falsely labeled fresh!
        self.assertEqual(result["mapped_radios"], 0)
        self.assertEqual({r["observed_at"] for r in page["rows"]}, {1000})
        for row in page["rows"]:
            self.assertFalse(row["display_fresh"])
            self.assertEqual(row["observation_status"], "unidentified")
            self.assertEqual(row["observation_reason"], "active_ap_stale")

        ctrl = page["radio_observation"]["controllers"]["items"][0]
        self.assertEqual(ctrl["observation_status"], "unidentified")
        self.assertEqual(ctrl["reason"], "active_ap_stale")
        self.assertEqual(ctrl["last_radio_success_at"], 1600)
        self.assertEqual(ctrl["last_db_commit_at"], 1000)

        # Fresh t=1600 raw Radio appears ONLY in unidentified_reference (never mixed into confirmed rows/KPIs).
        unid = page["radio_observation"]["radios"]["unidentified_reference"]
        self.assertEqual(unid["count"], 2)
        self.assertTrue(all(r["reference_only"] and not r["physical_identified"] for r in unid["rows"]))
        self.assertEqual({r["observed_at"] for r in unid["rows"]}, {1600})
        self.assertEqual({r["identification_reason"] for r in unid["rows"]}, {"active_ap_stale"})
        serialized = json.dumps(unid)
        self.assertNotIn("00:11:22:33:44:55", serialized)
        self.assertNotIn("10.0.0.10", serialized)

        # Past scheduled window + grace (t=2231 with no new radio): becomes delayed.
        clock.t = 2231
        result = engine.pulse(external_frames={})
        view.publish(result, engine.published_radios, available=True, quality=engine.field_quality)
        delayed_page = view.page()
        self.assertEqual(delayed_page["radio_observation"]["controllers"]["items"][0]["observation_status"], "delayed")
        self.assertEqual(delayed_page["radio_observation"]["controllers"]["items"][0]["reason"], "refresh_delayed")

    def test_repeated_same_second_physical_merge_remains_display_fresh(self):
        clock = Clock(1000)
        session = FakeSession(_base_responses())
        worker = ControllerWorker("WLC-1", lambda: session, clock.now, clock.now, mode="safe")
        engine = Engine([worker], self.store, clock=clock.now, wall=clock.now, quality_ledger=self.ledger)
        self.addCleanup(engine.close)
        view = DiagnosticView(self.store, clock.now, key=b"fixture-merged-repeat", incidents=self.ledger.incidents)
        worker.sync_desktop_observation(schedule={
            "show ap radio-summary": {"interval": 600, "next_due_at": 1600},
            "show ap active details": {"interval": 1200, "next_due_at": 2200},
            "show ap database long": {"interval": 6000, "next_due_at": 7000},
        })
        _drive_cycle(worker, engine, view, clock)
        response = radio_summary(session.responses["show ap radio-summary"])
        reading = worker._record("show ap radio-summary", "success", response, observed_at=1000)
        self.assertIsNotNone(worker.snapshot())
        result = engine.pulse(external_frames={worker.controller: engine.observation_frame(worker, reading)})
        self.assertEqual(result["mapped_radios"], 2)
        calls = tuple(session.calls)
        clock.t = 1200
        result = engine.pulse(external_frames={})
        view.publish(result, engine.published_radios, available=True, quality=engine.field_quality)
        self.assertEqual(result["coherent_controllers"], 0)
        for row in view.page()["rows"]:
            self.assertEqual(row["observation_status"], "observed")
            self.assertEqual(row["observation_reason"], "within_scheduled_interval")
            self.assertTrue(row["display_fresh"])
            self.assertFalse(row["strict_fresh"])
        self.assertEqual(view.page()["radio_observation"]["radios"]["unidentified_reference"]["count"], 0)
        self.assertEqual(tuple(session.calls), calls)

    def test_new_unmerged_capture_cannot_reuse_preceding_same_second_merge(self):
        clock=Clock(1000)
        session=FakeSession(_base_responses())
        worker=ControllerWorker("WLC-1",lambda:session,clock.now,clock.now,mode="safe")
        engine=Engine([worker],self.store,clock=clock.now,wall=clock.now,quality_ledger=self.ledger)
        self.addCleanup(engine.close)
        view=DiagnosticView(self.store,clock.now,key=b"fixture-unmerged-repeat",incidents=self.ledger.incidents)
        _drive_cycle(worker,engine,view,clock)
        radio=radio_summary(session.responses["show ap radio-summary"])
        second=worker._record("show ap radio-summary","success",radio,observed_at=1000)
        result=engine.pulse(external_frames={worker.controller:engine.observation_frame(worker,second)})
        self.assertEqual(result["mapped_radios"],2)
        worker._record("show ap active details","success",
                       active_details(session.responses["show ap active details"]),observed_at=772)
        third=worker._record("show ap radio-summary","success",radio,observed_at=1000)
        self.assertIsNone(worker.snapshot())
        result=engine.pulse(external_frames={worker.controller:engine.observation_frame(worker,third)})
        view.publish(result,engine.published_radios,available=True,quality=engine.field_quality)
        rows=view.page()["radio_observation"]["radios"]["unidentified_reference"]
        self.assertEqual(rows["count"],2)
        self.assertTrue(all(r["reference_only"] for r in rows["rows"]))
        self.assertNotIn("_raw_radio_capture_key",json.dumps(result))
        self.assertNotIn(third._radio_capture_key,json.dumps(result))

    def test_reconnect_marks_delayed_and_preserves_last_success(self):
        clock = Clock(1000)
        session = FakeSession(_base_responses())
        worker = ControllerWorker("WLC-1", lambda: session, clock.now, clock.now, mode="standard")
        engine = Engine([worker], self.store, clock=clock.now, wall=clock.now, quality_ledger=self.ledger)
        self.addCleanup(engine.close)
        view = DiagnosticView(self.store, clock.now, key=b"fixture-s01", incidents=self.ledger.incidents)

        _drive_cycle(worker, engine, view, clock)
        # Drop session on cpuload transport timeout -> disconnected/reconnecting
        clock.t = 1031
        session.responses["show cpuload"] = TimeoutError("lost")
        r = worker.tick()
        self.assertEqual(r.status, "transport_error")
        result = engine.pulse(external_frames={worker.controller: engine.observation_frame(worker, r)})
        view.publish(result, engine.published_radios, available=True, quality=engine.field_quality)
        ctrl = view.page()["radio_observation"]["controllers"]["items"][0]
        self.assertEqual(ctrl["observation_status"], "delayed")
        self.assertEqual(ctrl["reason"], "reconnecting")
        self.assertEqual(ctrl["last_radio_success_at"], 1000)
        self.assertEqual(ctrl["last_db_commit_at"], 1000)

        # Reconnect at t=1046 (generation=2): cpuload succeeds, radio hasn't run on generation 2 yet.
        clock.t = 1046
        session.responses["show cpuload"] = "user 10%, system 10%, idle 80%"
        r = worker.tick()
        self.assertEqual(r.status, "success")
        result = engine.pulse(external_frames={worker.controller: engine.observation_frame(worker, r)})
        view.publish(result, engine.published_radios, available=True, quality=engine.field_quality)
        page = view.page()
        ctrl = page["radio_observation"]["controllers"]["items"][0]
        self.assertEqual(ctrl["generation"], 2)
        self.assertEqual(ctrl["observation_status"], "delayed")
        self.assertEqual(ctrl["reason"], "session_reconnected")
        self.assertFalse(page["rows"][0]["display_fresh"])
        self.assertEqual(page["rows"][0]["observation_status"], "delayed")

    def test_cpu_protection_service_and_desktop_hold(self):
        # 1) Service Scheduler critical CPU protection skips Radio.
        clock = Clock(1000)
        session = FakeSession(_base_responses())
        worker = ControllerWorker("WLC-1", lambda: session, clock.now, clock.now, mode="standard")
        engine = Engine([worker], self.store, clock=clock.now, wall=clock.now, quality_ledger=self.ledger)
        self.addCleanup(engine.close)
        view = DiagnosticView(self.store, clock.now, key=b"fixture-s01", incidents=self.ledger.incidents)

        _drive_cycle(worker, engine, view, clock)
        clock.t = 1061
        session.responses["show cpuload"] = "user 80%, system 10%, idle 10%"
        r1 = worker.tick()  # cpuload -> critical
        self.assertEqual(r1.status, "success")
        r2 = worker.tick()  # scheduler skips radio/active/assoc under critical CPU
        self.assertIsNone(r2)
        result = engine.pulse(external_frames={worker.controller: engine.observation_frame(worker, r1)})
        view.publish(result, engine.published_radios, available=True, quality=engine.field_quality)
        page = view.page()
        ctrl = page["radio_observation"]["controllers"]["items"][0]
        self.assertEqual(ctrl["observation_status"], "protection_withheld")
        self.assertEqual(ctrl["reason"], "cpu_protection")
        self.assertEqual(ctrl["last_radio_success_at"], 1000)
        self.assertEqual(page["rows"][0]["observation_status"], "protection_withheld")
        self.assertFalse(page["rows"][0]["display_fresh"])

        # 2) Desktop DeviceMonitor + LocalDiagnostics CPU >= 70% hold.
        desk_root = self.root / "desktop" / "data"
        diag = LocalDiagnostics(desk_root, profiles=lambda: [monitor_profile()])
        shell = MonitorSession()
        shell.responses["show cpuload"] = "user 70%, system 10%, idle 20%"
        monitor = DeviceMonitor(lambda *a, **k: shell, diagnostics=diag)
        self.addCleanup(monitor.close)
        monitor.start(monitor_profile(), "fixture")
        until(lambda: monitor.state(monitor_profile().id)["observed_at"] is not None)
        desk_page = diag.view().page()
        desk_ctrl = desk_page["radio_observation"]["controllers"]["items"][0]
        self.assertEqual(desk_ctrl["observation_status"], "protection_withheld")
        self.assertEqual(desk_ctrl["reason"], "cpu_protection")
        monitor.stop(monitor_profile().id)
        until(lambda: monitor.ownership_state() == "idle")

    def test_parse_failure_permission_denied_and_not_run_preserve_db(self):
        clock = Clock(1000)
        session = FakeSession(_base_responses())
        worker = ControllerWorker("WLC-1", lambda: session, clock.now, clock.now, mode="standard")
        engine = Engine([worker], self.store, clock=clock.now, wall=clock.now, quality_ledger=self.ledger)
        self.addCleanup(engine.close)
        view = DiagnosticView(self.store, clock.now, key=b"fixture-s01", incidents=self.ledger.incidents)

        # Before any tick -> not_run
        init_res = engine.pulse(external_frames={})
        view.publish(init_res, engine.published_radios, available=True, quality=engine.field_quality)
        self.assertEqual(view.page()["radio_observation"]["controllers"]["items"][0]["observation_status"], "not_run")

        # Initial success commits 2 radios at t=1000.
        _drive_cycle(worker, engine, view, clock)
        before_rows = self.store.snapshot()["radios"]
        self.assertEqual(len(before_rows), 2)

        # Parse failure at t=1061 (Total Radios mismatch): preserves DB, marks failed.
        clock.t = 1061
        session.responses["show ap radio-summary"] = session.responses["show ap radio-summary"].replace(
            "Total Radios:2", "Total Radios:9"
        )
        r_cpu = worker.tick()
        r_rad = worker.tick()
        self.assertEqual(r_rad.status, "parse_error")
        result = engine.pulse(external_frames={worker.controller: engine.observation_frame(worker, r_rad)})
        view.publish(result, engine.published_radios, available=True, quality=engine.field_quality)
        page = view.page()
        ctrl = page["radio_observation"]["controllers"]["items"][0]
        self.assertEqual(ctrl["observation_status"], "failed")
        self.assertEqual(ctrl["reason"], "TABLE_ROW_COUNT_MISMATCH")
        self.assertEqual(ctrl["last_radio_success_at"], 1000)
        self.assertEqual(ctrl["last_radio_attempt_at"], 1061)
        self.assertEqual(ctrl["last_db_commit_at"], 1000)
        # DB rows preserved untouched and NOT marked fresh.
        self.assertEqual(self.store.snapshot()["radios"], before_rows)
        for row in page["rows"]:
            self.assertEqual(row["observation_status"], "failed")
            self.assertEqual(row["observation_reason"], "TABLE_ROW_COUNT_MISMATCH")
            self.assertFalse(row["display_fresh"])

        # Permission denied disables command and reports permission_denied.
        clock.t = 1122
        session.responses["show ap radio-summary"] = "Permission denied"
        worker.tick()
        r_den = worker.tick()
        self.assertEqual(r_den.status, "permission_denied")
        result = engine.pulse(external_frames={worker.controller: engine.observation_frame(worker, r_den)})
        view.publish(result, engine.published_radios, available=True, quality=engine.field_quality)
        ctrl = view.page()["radio_observation"]["controllers"]["items"][0]
        self.assertEqual(ctrl["observation_status"], "permission_denied")
        self.assertEqual(ctrl["reason"], "permission_denied")
        self.assertIsNone(ctrl["next_radio_due_at"])

    def test_duplicate_ap_isolated_to_unidentified_reference_and_never_pollutes_store(self):
        clock = Clock(1000)
        inv_text, active_text, radio_text, assoc_text = sample()
        inv_rows = inventory(inv_text)
        active_rows = active_details(active_text)
        radio_rows = radio_summary(radio_text)
        # Add a duplicate physical AP sharing the same name "AP-1" with a different IP/MAC.
        dup_ip = "10.0.0.11"
        dup_mac = "00:11:22:33:44:66"
        session = FakeSession(_base_responses())
        worker = ControllerWorker("WLC-1", lambda: session, clock.now, clock.now, mode="standard")
        engine = Engine([worker], self.store, clock=clock.now, wall=clock.now, quality_ledger=self.ledger)
        self.addCleanup(engine.close)
        view = DiagnosticView(self.store, clock.now, key=b"fixture-s01", incidents=self.ledger.incidents)

        # Open session cleanly then record duplicate AP responses.
        worker.tick()  # opens session + cpuload
        worker._record("show ap database long", "success",
                       inv_rows + [dict(inv_rows[0], ip=dup_ip, mac=dup_mac)], observed_at=1000)
        worker._record("show ap active details", "success",
                       active_rows + [dict(active_rows[0], ip=dup_ip)], observed_at=1000)
        worker._record("show ap radio-summary", "success",
                       radio_rows + [dict(r, ip=dup_ip) for r in radio_rows], observed_at=1000)
        result = engine.pulse(external_frames={worker.controller: engine.observation_frame(worker, None)})
        view.publish(result, engine.published_radios, available=True, quality=engine.field_quality)

        # Confirmed DB/KPI counts stay 0 (all 4 rows ambiguous).
        self.assertEqual(result["mapped_radios"], 0)
        self.assertEqual(result["unresolved_radios"], 4)
        self.assertEqual(self.store.snapshot()["radios"], [])
        page = view.page()
        self.assertEqual(page["total"], 0)
        ctrl = page["radio_observation"]["controllers"]["items"][0]
        self.assertEqual(ctrl["observation_status"], "unidentified")
        self.assertEqual(ctrl["identification_status"], "unidentified")
        self.assertEqual(ctrl["identified_radios"], 0)
        self.assertEqual(ctrl["unidentified_radios"], 4)

        unid = page["radio_observation"]["radios"]["unidentified_reference"]
        self.assertEqual(unid["count"], 4)
        self.assertTrue(all(r["reference_only"] and not r["physical_identified"] for r in unid["rows"]))
        self.assertEqual({r["identification_reason"] for r in unid["rows"]}, {"local_ap_identity_ambiguous"})
        payload = json.dumps(page)
        self.assertNotIn(dup_mac, payload)
        self.assertNotIn(dup_ip, payload)

        # Overview KPIs remain None/0 confirmed, never mixing unidentified rows into physical APs/Radios.
        overview = summarize(view, {}, source="desktop")
        self.assertEqual(overview["kpis"]["aps"], 0)
        self.assertEqual(overview["kpis"]["radios"], 0)
        self.assertEqual(overview["radio_observation"]["radios"]["unidentified_reference"]["count"], 4)

    def test_storage_failure_and_pending_writes_preserve_prior_db(self):
        clock = Clock(1000)
        session = FakeSession(_base_responses())
        worker = ControllerWorker("WLC-1", lambda: session, clock.now, clock.now, mode="standard")
        engine = Engine([worker], self.store, clock=clock.now, wall=clock.now, quality_ledger=self.ledger)
        self.addCleanup(engine.close)
        view = DiagnosticView(self.store, clock.now, key=b"fixture-s01", incidents=self.ledger.incidents)

        _drive_cycle(worker, engine, view, clock)
        before_db = self.store.snapshot()["radios"]

        # Next cycle at t=1061 fails during SQLite commit.
        clock.t = 1061
        with patch.object(self.store, "save_batch", side_effect=sqlite3.OperationalError("disk I/O")):
            r_cpu = worker.tick()
            r_rad = worker.tick()
            result = engine.pulse(external_frames={worker.controller: engine.observation_frame(worker, r_rad)})
        self.assertEqual(result["storage_error"], "OperationalError")
        pub = DashboardPublication(view)
        pub.publish_if_due(engine, result, "ok", clock.now(), clock.now)

        page = view.page()
        self.assertFalse(page["available"])
        self.assertEqual(self.store.snapshot()["radios"], before_db)
        obs = page["radio_observation"]
        self.assertEqual(obs["publication"]["status"], "storage_failed")
        self.assertEqual(obs["publication"]["reason"], "storage_error")
        self.assertEqual(obs["controllers"]["items"][0]["observation_status"], "storage_failed")
        self.assertEqual(obs["controllers"]["items"][0]["db_status"], "commit_failed")
        self.assertEqual(obs["controllers"]["items"][0]["last_db_commit_at"], 1000)
        for row in page["rows"]:
            self.assertEqual(row["observation_status"], "storage_failed")
            self.assertFalse(row["display_fresh"])
            self.assertEqual(row["freshness"], "stale_or_unconfirmed")

        # Pending writes also classify as storage_failed (pending_writes).
        with patch.object(self.store, "snapshot", return_value={"radios": before_db, "events": [], "pending_writes": 1}):
            view.publish({"coherent_controllers": 1, "expected_controllers": 1, "mapped_radios": 2},
                         [(r["radio_id"], r["observed_at"]) for r in before_db], available=True)
        pending_page = view.page()
        self.assertFalse(pending_page["available"])
        self.assertEqual(pending_page["radio_observation"]["publication"]["status"], "storage_failed")
        self.assertEqual(pending_page["radio_observation"]["publication"]["reason"], "pending_writes")
        self.assertEqual(pending_page["rows"][0]["observation_status"], "storage_failed")

    def test_publication_expiry_separated_from_outage_and_no_false_incident_recovery(self):
        clock = Clock(1000)
        # Build a high-utilization Radio response to create a PERSISTENT incident under valid field approval.
        inv_text, active_text, radio_text, assoc_text = sample()
        high_radio = radio_text.replace("-94/32/4", "-94/90/4")
        responses = {**_base_responses(), "show ap radio-summary": high_radio}
        session = FakeSession(responses)
        # Inject attested transport fingerprint helper via patch on worker.fingerprint.
        approval = Approval(
            controller="WLC-1", ip="10.0.0.1", model="Fixture", firmware="8.10.0.0",
            host_key="SHA256:fixture", approved_at=900, valid_until=5000,
            tag="fixture-s01-approval-tag",
        )
        worker = ControllerWorker("WLC-1", lambda: session, clock.now, clock.now,
                                  mode="standard", field_approval=approval)
        engine = Engine([worker], self.store, clock=clock.now, wall=clock.now, quality_ledger=self.ledger)
        self.addCleanup(engine.close)
        view = DiagnosticView(self.store, clock.now, key=b"fixture-s01", incidents=self.ledger.incidents)

        with patch("awqm.worker.fingerprint", return_value="SHA256:fixture"):
            # Poll 3 times (t=1000, 1060, 1120) to reach PERSISTENT incident.
            for t in (1000, 1060, 1120):
                clock.t = t
                _drive_cycle(worker, engine, view, clock, ticks=6)

            live_page = view.page()
            self.assertTrue(live_page["available"])
            attested_rows = [r for r in live_page["rows"] if r["attestation_status"] == "attested"]
            self.assertEqual(len(attested_rows), 2)
            incidents_before = view.incident_list(1, "open", 0, 2000)["rows"]
            self.assertGreaterEqual(len(incidents_before), 1)

            # Publication expires at t=1141 (21s after published_at=1120) with no new publish.
            clock.t = 1141
            stale_page = view.page()
            self.assertFalse(stale_page["available"])
            obs = stale_page["radio_observation"]
            self.assertEqual(obs["publication"]["status"], "publication_delayed")
            self.assertEqual(obs["publication"]["reason"], "publication_expired")
            self.assertTrue(obs["display_error_not_outage"])
            self.assertEqual(obs["last_success_at"], 1120)
            self.assertEqual(obs["last_db_commit_at"], 1120)
            for row in stale_page["rows"]:
                self.assertEqual(row["freshness"], "stale_or_unconfirmed")
                self.assertEqual(row["observation_status"], "publication_delayed")
                self.assertEqual(row["observation_reason"], "publication_expired")
                self.assertEqual(row["attestation_status"], "not_evaluated")
                self.assertEqual(row["risk_status"], "UNKNOWN")
                self.assertIsNone(row["quality_score"])

            overview = summarize(view, {}, source="service")
            self.assertIsNone(overview["kpis"]["radios"])
            self.assertEqual(overview["radio_observation"]["publication"]["status"], "publication_delayed")

            # Verify open incidents were NOT falsely marked RESOLVED during expiry/degradation.
            incidents_after = view.incident_list(1, "open", 0, 2000)["rows"]
            self.assertEqual(len(incidents_after), len(incidents_before))
            self.assertEqual(view.incident_list(1, "closed", 0, 2000)["total"], 0)

    def test_single_radio_detail_includes_controller_pipeline_tracking(self):
        clock = Clock(1000)
        session = FakeSession(_base_responses())
        worker = ControllerWorker("WLC-1", lambda: session, clock.now, clock.now, mode="standard")
        engine = Engine([worker], self.store, clock=clock.now, wall=clock.now, quality_ledger=self.ledger)
        self.addCleanup(engine.close)
        view = DiagnosticView(self.store, clock.now, key=b"fixture-s01", incidents=self.ledger.incidents)

        _drive_cycle(worker, engine, view, clock)
        token = view.page()["rows"][0]["id"]
        detail = view.page(size=1, token=token)["rows"][0]
        self.assertIn("controller_radio_status", detail)
        cs = detail["controller_radio_status"]
        self.assertEqual(cs["controller"], "WLC-1")
        self.assertEqual(cs["observation_status"], "observed")
        self.assertEqual(cs["last_radio_success_at"], 1000)
        self.assertEqual(cs["last_db_commit_at"], 1000)
        self.assertEqual(set(cs["commands"]), {
            "show cpuload", "show ap radio-summary", "show ap active details", "show ap database long"
        })
        self.assertEqual(set(view.page()["radio_observation"]["radios"]["observation"]["by_status"]), set(OBSERVATION_STATUSES))


if __name__ == "__main__":
    unittest.main()
