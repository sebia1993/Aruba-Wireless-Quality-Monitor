import base64
import hashlib
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from awqm.cli_response import CliReply, ReceiveEvidence
from awqm.field_validation import CHECKS
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.device_monitor import DeviceMonitor
from awqm.local_diagnostics import LocalDiagnostics, _LocalStore
from tests.test_device_monitor import Session, profile, until


class LocalDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "desktop" / "data"
        self.diag = LocalDiagnostics(self.root, profiles=lambda: [profile()])

    def test_owned_collection_restores_history_with_no_extra_login(self):
        held = []
        logs = []
        @contextmanager
        def lease():
            self.assertFalse(self.root.exists())
            held.append(True)
            try:
                yield
            finally:
                self.assertFalse(self.diag.status()["writer_active"])
                held.pop()
        def session(*args, **kwargs):
            self.assertTrue(held and self.diag.status()["writer_active"])
            logs.append(Session())
            return logs[-1]
        monitor = DeviceMonitor(session, owner_factory=lease, diagnostics=self.diag)
        self.addCleanup(monitor.close)
        self.assertEqual(self.diag.view().page()["total"], 0)
        self.assertFalse(self.root.exists())
        monitor.start(profile(), "synthetic", once=True)
        until(lambda: monitor.ownership_state() == "idle")
        view = self.diag.view()
        page = view.page()
        self.assertGreater(page["total"], 0)
        first = page["rows"][0]
        self.assertEqual(first["freshness"], "stale_or_unconfirmed")
        self.assertIsNone(first["quality_score"])
        last = int(time.time())+1
        self.assertTrue(view.history(first["id"], last-120, last)["rows"])
        restored = LocalDiagnostics(self.root, profiles=lambda: [profile()])
        self.assertEqual(restored.view().page()["total"], page["total"])
        self.assertFalse(restored.status()["writer_active"])
        self.assertEqual(len(logs), 1)
        self.assertTrue(logs[0].closed)
        self.assertTrue(monitor.state(profile().id)["tables"]["Radio"][1])
        rid = view.resolve_radio(first["id"])[0]
        self.assertIsNone(restored.capture_evidence(rid, first["observed_at"]))

    def test_stale_temp_cleanup_only_after_desktop_writer_owns_collection(self):
        self.root.mkdir(parents=True)
        orphan = self.root / (".awqm-" + "a" * 32 + ".awqm.tmp")
        orphan.write_bytes(b"fixture")
        active = []
        @contextmanager
        def lease():
            self.assertTrue(orphan.exists())
            active.append(True)
            try:
                yield
            finally:
                active.pop()
        def session(*args, **kwargs):
            self.assertTrue(active)
            self.assertFalse(orphan.exists())
            return Session()
        monitor = DeviceMonitor(session, owner_factory=lease, diagnostics=self.diag)
        self.addCleanup(monitor.close)
        self.diag.view().page()
        self.assertTrue(orphan.exists())
        with patch("awqm.fs_safe.time", return_value=time.time() + 7200):
            monitor.start(profile(), "synthetic", once=True)
            until(lambda: monitor.ownership_state() == "idle")
        self.assertFalse(orphan.exists())

    def test_backup_selection_must_match_startup_owner_even_after_collector_restart(self):
        from dataclasses import replace
        startup=self.diag.storage_paths
        offline=replace(startup,backup_available=False)
        selected=replace(startup,backup=startup.state.parent/"protected"/"AWQM-backup",revision=1)
        self.diag._stop=threading.Event()
        with patch("awqm.storage_locations.resolve_runtime_storage_locations",return_value=startup):
            self.assertTrue(self.diag._current_backup_owner())
        for changed in (selected,offline):
            # A new collection session is not a new Desktop application.
            self.diag._stop=threading.Event()
            with patch("awqm.storage_locations.resolve_runtime_storage_locations",return_value=changed):
                self.assertFalse(self.diag._current_backup_owner())
        # Availability is only a revocation for this lifetime. A volume
        # which was absent at startup cannot grant authority when reattached.
        self.diag.storage_paths=replace(selected,backup_available=False)
        with patch("awqm.storage_locations.resolve_runtime_storage_locations",return_value=selected):
            self.assertFalse(self.diag._current_backup_owner())
        # Simulate the separately approved normal app startup.
        self.diag.storage_paths=selected
        with patch("awqm.storage_locations.resolve_runtime_storage_locations",return_value=selected):
            self.assertTrue(self.diag._current_backup_owner())
            self.diag._stop.set()
            self.assertFalse(self.diag._current_backup_owner())

    def test_critical_disk_prevents_ssh_and_database_creation(self):
        self.diag = LocalDiagnostics(self.root, profiles=lambda: [profile()],
                                     usage=lambda _: SimpleNamespace(free=1,total=100))
        monitor = DeviceMonitor(lambda *a,**k:self.fail("unexpected SSH"), diagnostics=self.diag)
        with self.assertRaises(RuntimeError):
            monitor.start(profile(), "synthetic")
        self.assertFalse(self.root.exists())
        self.assertEqual(monitor.ownership_state(), "idle")
        self.assertEqual(self.diag.status()["disk_level"], "critical")
        self.assertEqual(self.diag.history_storage(), {"suspended": True, "reason": "disk_low"})

    def test_disk_guard_stays_paused_near_limit_and_recovers_without_new_writer(self):
        available = [50_000_000_000]
        self.diag = LocalDiagnostics(self.root, profiles=lambda: [profile()],
                                     usage=lambda _: SimpleNamespace(free=available[0], total=100_000_000_000))
        self.addCleanup(self.diag.close_writer)
        self.diag.open_writer(profile())
        active_runtime = self.diag._runtime
        for space in (4_000_000_000, 6_000_000_000):
            available[0] = space
            with self.assertRaisesRegex(RuntimeError, "저장 공간 부족"):
                self.diag.check_ready()
            self.assertEqual(self.diag.status()["storage_error"], "disk_protection")
        available[0] = 12_000_000_000
        lock = sqlite3.connect(self.root / "core.db")
        try:
            lock.execute("BEGIN IMMEDIATE")
            with self.assertRaisesRegex(RuntimeError, "저장소 복구 확인"):
                self.diag.check_ready()
            self.assertTrue(self.diag.history_storage()["suspended"])
            self.assertEqual(self.diag.history_storage()["reason"], "disk_low")
            self.assertEqual(self.diag.history_storage()["resume_state"], "checking_storage")
        finally:
            lock.close()
        available[0] = 10_000_000_000
        with self.assertRaisesRegex(RuntimeError, "저장 공간 부족"):
            self.diag.check_ready()
        self.assertTrue(self.diag.history_storage()["suspended"])
        available[0] = 12_000_000_000
        self.diag.check_ready()
        self.assertIsNone(self.diag.status()["storage_error"])
        self.assertIs(self.diag._runtime, active_runtime)

    def test_close_does_not_confirm_when_recovery_left_pending_writes(self):
        self.diag.open_writer(profile())
        store = self.diag._runtime.engine.store
        with patch.object(store, "recover"), patch.object(store, "pending_count", return_value=1):
            with self.assertRaisesRegex(RuntimeError, "shutdown_pending_writes"):
                self.diag.close_writer()
        self.assertFalse(self.diag.status()["writer_active"])
        self.assertTrue(self.diag.status()["storage_error"])

    def test_disk_resume_receipt_requires_same_writer_real_recovery_and_is_one_use(self):
        available=[50_000_000_000]
        self.diag=LocalDiagnostics(self.root,profiles=lambda:[profile()],
            usage=lambda _:SimpleNamespace(free=available[0],total=100_000_000_000))
        self.addCleanup(self.diag.close_writer)
        self.diag.open_writer(profile())
        self.assertIsNone(self.diag._disk_resume_receipt())
        available[0]=4_000_000_000
        with self.assertRaises(RuntimeError):
            self.diag.check_ready()
        receipt=self.diag._disk_resume_receipt()
        self.assertIsNotNone(receipt)
        self.assertTrue(self.diag._reserve_disk_resume(receipt))
        self.assertFalse(self.diag._reserve_disk_resume(receipt))
        self.assertIsNone(self.diag._take_disk_resume_readiness(object()))
        available[0]=12_000_000_000
        with self.assertRaisesRegex(RuntimeError,"승인된 수집 집합"):
            self.diag.check_ready()
        self.assertIs(self.diag._disk_resume_receipt(),receipt)
        lock=sqlite3.connect(self.root/"core.db")
        try:
            lock.execute("BEGIN IMMEDIATE")
            self.assertIsNone(self.diag._take_disk_resume_readiness(receipt))
            self.assertIs(self.diag._disk_resume_receipt(),receipt)
        finally:
            lock.close()
        ready=self.diag._take_disk_resume_readiness(receipt)
        self.assertTrue(ready.ready())
        self.assertIsNone(self.diag._take_disk_resume_readiness(receipt))

    def test_owned_sampling_warns_once_and_alert_preference_does_not_disable_stop(self):
        available=[35_000_000_000]
        profiles=Profiles(self.root.parent)
        self.diag=LocalDiagnostics(self.root,profiles=lambda:[profile()],
            usage=lambda _:SimpleNamespace(free=available[0],total=100_000_000_000))
        self.addCleanup(self.diag.close_writer)
        monitor=DeviceMonitor(diagnostics=self.diag)
        web=DeviceWeb(profiles,monitor)
        web.alerts_enabled=True
        self.diag.open_writer(profile())

        def sample(free):
            available[0]=free
            with self.diag._lock:
                self.diag._check_disk()
                self.diag._next_growth_sample=0
                self.diag._sample_storage_growth(self.diag._stop)

        sample(18_000_000_000)
        self.assertEqual([row["kind"] for row in web.poll_alerts()],["storage_warning"])
        sample(16_000_000_000)
        self.assertEqual(web.poll_alerts(),[])
        sample(35_000_000_000)
        sample(19_000_000_000)
        self.assertEqual([row["kind"] for row in web.poll_alerts()],["storage_warning"])
        web.alerts_enabled=False
        available[0]=4_000_000_000
        with self.assertRaises(RuntimeError):
            self.diag.check_ready()
        self.assertTrue(self.diag.tray_disk_protection())
        self.assertEqual(web.poll_alerts(),[])

    def test_real_sqlite_shutdown_lock_then_recovery_is_idempotent(self):
        from awqm.storage import Store
        from tests.test_storage_lifecycle import row
        for release_during_close in (True, False):
            with self.subTest(release_during_close=release_during_close):
                self.diag.open_writer(profile())
                store = self.diag._runtime.engine.store
                sample = row(u=13 if release_during_close else 23,
                             t=row().observed_at + int(not release_during_close) * 60)
                with store._db(store.root / "core.db") as db:
                    db.execute("INSERT INTO pending VALUES(?,?,?,?)", store._encode(sample))
                lock = sqlite3.connect(store.root / "core.db", check_same_thread=False)
                lock.execute("BEGIN IMMEDIATE")
                # Positive case uses the real production budget. A release
                # after 100ms was only a wall-clock guess and the old 500ms
                # budget also included every unrelated filesystem operation.
                # Signal only when SQLite attempts the actual pending replay
                # write, keeping the other connection's real IMMEDIATE lock.
                from awqm.local_diagnostics import _SHUTDOWN_DB_BUDGET_SECONDS
                production_budget = _SHUTDOWN_DB_BUDGET_SECONDS
                requested = threading.Event()
                released = threading.Event()
                abandoned = threading.Event()
                release_errors = []
                stages = []
                origin = time.monotonic()

                def stage(name):
                    stages.append((name, round(time.monotonic() - origin, 6)))

                def release_lock():
                    if not requested.wait(production_budget + 2) or abandoned.is_set():
                        return
                    try:
                        stage("fixture_release_enter")
                        lock.rollback()
                        stage("fixture_release_exit")
                        released.set()
                    except Exception as exc:
                        release_errors.append(type(exc).__name__)

                recovery_db = store._db

                @contextmanager
                def traced_db(path, **kwargs):
                    with recovery_db(path, **kwargs) as connection:
                        if release_during_close and Path(path).name == "core.db" and kwargs.get("deadline") is not None:
                            def trace(statement):
                                if statement.lstrip().upper().startswith("INSERT INTO LATEST"):
                                    stage("replay_write_attempt")
                                    requested.set()
                            connection.set_trace_callback(trace)
                        yield connection

                worker = None
                if release_during_close:
                    worker = threading.Thread(target=release_lock, name="synthetic-sqlite-lock-release")
                    worker.start()
                budget = nullcontext() if release_during_close else patch(
                    "awqm.local_diagnostics._SHUTDOWN_DB_BUDGET_SECONDS", 0.5)
                try:
                    start = time.monotonic()
                    with budget, patch.object(store, "_db", side_effect=traced_db):
                        if release_during_close:
                            try:
                                self.diag.close_writer()
                            except (sqlite3.Error, TimeoutError):
                                print("Shutdown fixture stage timing:", {
                                    "elapsed": time.monotonic() - start,
                                    "stages": stages[:64], "release_errors": release_errors}, flush=True)
                                raise
                            self.assertTrue(requested.is_set(), "SQLite replay did not attempt the locked write")
                            self.assertTrue(released.wait(1), "synthetic lock did not release")
                            self.assertFalse(release_errors)
                            self.assertLess(time.monotonic() - start, production_budget + 2)
                        else:
                            # Keep the original strict deadline and actual
                            # unreleased SQLite write lock; no retry or relaxed
                            # failure/rollback assertions.
                            with self.assertRaises((sqlite3.OperationalError, TimeoutError)):
                                self.diag.close_writer()
                            self.assertTrue(self.diag.status()["storage_error"])
                            self.assertLess(time.monotonic() - start, 2)
                    with closing(sqlite3.connect(store.root / "core.db")) as read:
                        self.assertEqual(read.execute("SELECT COUNT(*) FROM pending").fetchone()[0],
                                         int(not release_during_close))
                finally:
                    if worker is not None:
                        abandoned.set()
                        requested.set()
                        worker.join()
                    lock.close()
                with Store(store.root) as recovered:
                    self.assertEqual(recovered.pending_count(), 0)
                    self.assertEqual(recovered.recover(), 0)
                    self.assertEqual(recovered.snapshot()["radios"][0]["observed_at"], sample.observed_at)
                    self.assertFalse(recovered.save(sample))

    def test_shutdown_replay_persists_hourly_rf_and_closes_its_database(self):
        from awqm.hourly_rf_store import HourlyRFStore
        from tests.test_storage_lifecycle import row

        self.diag.open_writer(profile())
        store = self.diag._runtime.engine.store
        sample = row(t=int(time.time()), u=13)
        with store._db(store.root / "core.db") as db:
            db.execute("INSERT INTO pending VALUES(?,?,?,?)", store._encode(sample))

        connections = set()
        connect = HourlyRFStore._connect

        def track(hourly):
            connection = connect(hourly)
            if connection not in connections:
                # Keep a reference so GC cannot hide a missing explicit close.
                self.addCleanup(connection.close)
                connections.add(connection)
            return connection

        with patch.object(HourlyRFStore, "_connect", track):
            self.diag.close_writer()

        self.assertTrue(connections, "shutdown replay did not reach the hourly database")
        for connection in connections:
            with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed database"):
                connection.execute("SELECT 1")
        with closing(sqlite3.connect(store.root / "hourly-rf-v2.db")) as db:
            self.assertEqual(db.execute(
                "SELECT util_count, util_sum FROM rf_hourly_v2 WHERE radio_id=?",
                (sample.radio_id,),
            ).fetchall(), [(1, 13.0)])

    def test_corrupt_pending_preserves_record_and_reports_storage_failure_separately(self):
        self.diag.open_writer(profile())
        store = self.diag._runtime.engine.store
        with store._db(store.root / "core.db") as db:
            db.execute("INSERT INTO pending VALUES(?,?,?,?)", ("fixture", 1, "{", "19700101"))
        held = []
        @contextmanager
        def lease():
            held.append(True)
            try:
                yield
            finally:
                held.pop()
        monitor = DeviceMonitor(owner_factory=lease, diagnostics=self.diag)
        monitor._owner = lease()
        monitor._owner.__enter__()
        with self.assertRaisesRegex(RuntimeError, "진단 저장 완료"):
            monitor.close()
        self.assertFalse(held)
        self.assertFalse(monitor.owner_failed)
        self.assertFalse(self.diag.status()["writer_active"])
        with closing(sqlite3.connect(store.root / "core.db")) as db:
            self.assertEqual(db.execute("SELECT payload FROM pending").fetchone(), ("{",))

    def test_close_rechecks_free_space_before_opening_recovery_writer(self):
        available = [50*10**9]
        self.diag = LocalDiagnostics(self.root, profiles=lambda: [profile()],
            usage=lambda _: SimpleNamespace(free=available[0], total=100*10**9))
        self.diag.open_writer(profile())
        store = self.diag._runtime.engine.store
        available[0] = 4*10**9
        with patch.object(store, "recover") as recover:
            self.diag.close_writer()
        recover.assert_not_called()
        self.assertFalse(self.diag.status()["writer_active"])
        self.assertEqual(self.diag.status()["storage_error"], "disk_protection")

    def test_exact_attestation_with_same_authenticated_transport_and_capture(self):
        key = b"synthetic key"
        finger = "SHA256:"+base64.b64encode(hashlib.sha256(key).digest()).decode().rstrip("=")
        now = int(time.time())
        controller = profile()
        conf = self.root.parent / "config"
        conf.mkdir(parents=True)
        (conf / "radio-validation.json").write_text(json.dumps({
            "version":1, "enabled":True, "contract":"aos8-radio-v1","site":"desktop",
            "controllers":[dict(controller=controller.id,ip=controller.host,model="Fixture",firmware="8.10.0.0",
                                host_key=finger, approved_at=now-1800, valid_until=now+3600,
                                reviewed_by="fixture", checks=dict.fromkeys(CHECKS,True))]
        }),encoding="utf8")
        class Shell(Session):
            transport = SimpleNamespace(client=SimpleNamespace(get_transport=lambda:SimpleNamespace(
                is_authenticated=lambda:True,get_remote_server_key=lambda:SimpleNamespace(asbytes=lambda:key))))
            def run_response(self, command, *, target=None, timeout=30, idle_timeout=10, capture=None):
                self.calls.append(command)
                if command == "show version":
                    # Force fresh version evidence to postdate the first Radio.
                    time.sleep(1.1)
                raw = self.responses.get(command, "Unsupported command")
                if capture:
                    capture.receive(command,raw=raw.encode(),normalized=raw,status="complete",
                                    page_transitions=0,prompt_seen=True)
                return CliReply(raw,ReceiveEvidence(command,source="ssh",prompt_status="matched",echo_status="matched"))
        shell = Shell()
        shell.responses["show version"] = "ArubaOS (MODEL: Fixture), Version 8.10.0.0"
        # Short cadence applies only to this synthetic fixture. Inspect exactly
        # two Radio rounds, then pause the worker so the evidence cannot change.
        monitor = DeviceMonitor(lambda *a,**k:shell,interval=2,diagnostics=self.diag)
        self.addCleanup(monitor.close)
        second_radio_finished, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        rounds = []
        accept = self.diag.accept

        def observe_radio_commits(*args, **kwargs):
            result = accept(*args, **kwargs)
            radio_at = args[3].get("show ap radio-summary")
            if radio_at is not None:
                with self.diag._lock:
                    version = self.diag._runtime.engine.workers[controller.id].latest.get("show version")
                    rounds.append((radio_at, version.observed_at if version else None,
                                   self.diag._bindings.get(controller.id)))
                if len(rounds) == 2:
                    second_radio_finished.set()
                    release.wait()
            return result

        with patch.object(self.diag, "accept", side_effect=observe_radio_commits):
            monitor.start(controller, "synthetic")
            self.assertTrue(second_radio_finished.wait(12), "two synthetic Radio rounds did not finish")
            first, second = rounds
            self.assertIsNotNone(first[1], "first round must obtain verified version evidence")
            self.assertLess(first[0], first[1], "version must postdate the first Radio sample")
            self.assertIsNone(first[2], "newer version evidence cannot retroactively attest older Radio")
            self.assertLessEqual(second[1], second[0], "second Radio must follow version evidence")
            self.assertIsNotNone(second[2], "second Radio must have its exact attestation")
            self.assertEqual(second[2][0]["observed_at"], second[0])
        with self.diag._lock:
            binding, rows = self.diag._bindings[controller.id]
            rid = next(iter(rows))
            evidence = self.diag.capture_evidence(rid, binding["observed_at"])
            self.assertIsNotNone(evidence, "first committed capture must supply provenance")
            self.assertEqual(evidence["context"],rows[rid])
            self.assertEqual(evidence["slot_id"],controller.id)
            self.assertEqual(evidence["command"],"show ap radio-summary")
            self.assertIsNone(self.diag.capture_evidence(rid,binding["observed_at"]-1))
            # Replace the raw capture with a new run in exactly the same observation second.
            # The engine already committed this Radio; the new snapshot is not its provenance.
            captures = monitor.captures
            epoch = captures.identity_epoch(controller.id)
            cmd = evidence["command"]
            run = captures.begin_recent(controller.id,epoch,"synthetic-second-run")
            raw = shell.responses[cmd]
            diag = {"source_kind":"ssh","prompt_status":"matched","command_key":cmd}
            run.receive(cmd,raw=raw.encode(),normalized=raw,status="complete",page_transitions=0,prompt_seen=True)
            run.finish(cmd,raw,{"blocks":[]},diag,status="parsed")
            captures.publish_recent(run)
            source = dict(command=cmd,status="parsed",run_id=run.run_id,diagnostics=diag,
                          capture=captures.source_sidecar(controller.id,cmd,source_run_id=run.run_id,source_status="parsed"))
            self.assertEqual(source["capture"]["availability"],"available")
            self.assertNotEqual(source["capture"]["snapshot_id"],binding["snapshot_id"])
            worker = self.diag._runtime.engine.workers[controller.id]
            self.diag.accept(controller.id,shell,{cmd:worker.latest[cmd].data},{cmd:binding["observed_at"]},
                             [source],[source],captures,epoch,started=time.monotonic(),stopped=threading.Event(),
                             supplemental=False)
            self.assertEqual(self.diag._bindings[controller.id][0]["snapshot_id"],binding["snapshot_id"])
            self.assertIsNone(self.diag.capture_evidence(rid,binding["observed_at"]))
            monitor.captures.invalidate_owner(controller.id)
            self.assertIsNone(self.diag.capture_evidence(rid,binding["observed_at"]))
        monitor.stop(controller.id)
        release.set()
        until(lambda: monitor.ownership_state() == "idle")
        self.assertTrue(shell.closed)
        with self.assertRaises(RuntimeError):
            self.diag.review("fake",1,"request","actor","unknown","",None)

    def test_failed_first_commit_preserves_compatibility_tables_without_durable_claim(self):
        shell = Session()
        monitor = DeviceMonitor(lambda *args,**kwargs:shell,diagnostics=self.diag)
        self.addCleanup(monitor.close)
        with patch.object(_LocalStore,"save_batch",side_effect=sqlite3.OperationalError("synthetic write error")):
            monitor.start(profile(),"fixture",once=True)
            until(lambda:monitor.ownership_state()=="idle")
        state = monitor.state(profile().id)
        self.assertTrue(state["tables"]["Radio"][1])
        self.assertTrue(state["stale"])
        self.assertIn("저장 실패",state["observation"])
        self.assertEqual(next(s for s in state["sources"] if s["command"]=="show ap radio-summary")["status"],"parsed")
        self.assertEqual(self.diag.view().page()["total"],0)
        self.assertEqual(self.diag.status()["storage_error"],"OperationalError")
        self.assertFalse(self.diag.status()["writer_active"])
        self.assertEqual(self.diag.history_storage(), {"suspended": True, "reason": "write_unavailable"})
        self.assertEqual(self.diag.collector_health()["history_storage"], self.diag.history_storage())

    def test_disconnect_job_journal_error_is_reported_and_drain_continues(self):
        shell = Session()
        shell.responses["show lc-cluster group-membership"] = "Invalid input"
        monitor = DeviceMonitor(lambda *args,**kwargs:shell,diagnostics=self.diag)
        self.addCleanup(monitor.close)
        started=time.monotonic()
        monitor.start(profile(),"fixture")
        try:
            until(lambda:monitor.state(profile().id)["observed_at"] is not None)
        except AssertionError:
            state=monitor.state(profile().id)
            print("Disconnect fixture timing:",{"elapsed":time.monotonic()-started,
                "ownership":monitor.ownership_state(),"wire_calls":len(shell.calls),
                "observed":state.get("observed_at") is not None,
                "writer_active":self.diag.status().get("writer_active"),
                "storage_error":self.diag.status().get("storage_error")},flush=True)
            raise
        worker = self.diag._runtime.engine.workers[profile().id]
        with patch.object(worker,"quiesce_collection",side_effect=sqlite3.OperationalError("synthetic journal error")):
            self.diag.disconnect(profile().id,shell)
        monitor.stop(profile().id)
        until(lambda:monitor.ownership_state()=="idle")
        self.assertEqual(self.diag.status()["storage_error"],"OperationalError")

    def test_explicit_close_drains_reconnect_callback_without_holding_web_lock(self):
        entering_close, callback_done = threading.Event(), threading.Event()
        class DrainingMonitor:
            def close(self):
                entering_close.set()
                # A real monitor joins the slot which is finishing its callback here.
                if not callback_done.wait(1):
                    raise AssertionError("reconnect callback cannot take web lock during shutdown")
        monitor = DrainingMonitor()
        web = DeviceWeb(Profiles(self.root.parent),monitor=monitor)
        def completing_reconnect():
            if entering_close.wait(2):
                monitor.on_connection_result(profile().id,"success")
                callback_done.set()
        thread = threading.Thread(target=completing_reconnect)
        thread.start()
        try:
            web.close()
        finally:
            thread.join(2)
        self.assertTrue(callback_done.is_set())
        self.assertFalse(thread.is_alive())

    def test_cpu_gate_precedes_native_and_supplemental_cli_in_the_owned_runtime(self):
        shell = Session()
        shell.responses["show cpuload"] = "user 70%, system 10%, idle 20%"
        monitor = DeviceMonitor(lambda *args,**kwargs:shell,diagnostics=self.diag)
        self.addCleanup(monitor.close)
        monitor.start(profile(),"fixture")
        until(lambda:monitor.state(profile().id)["observed_at"] is not None)
        monitor.stop(profile().id)
        until(lambda:monitor.ownership_state()=="idle")
        self.assertEqual(shell.calls,["show hostname","show cpuload"])
        self.assertEqual(self.diag.view().page()["total"],0)
        self.assertFalse(self.diag.status()["writer_active"])
