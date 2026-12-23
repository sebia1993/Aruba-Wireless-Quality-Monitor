"""Owner-controlled schedule execution, only disposable synthetic databases."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
import unittest
from awqm.backup_schedule import BackupSchedule,BackupScheduleStore
from awqm.maintenance import verify
from awqm.storage import Store
from test_backup_schedule_calendar import at


class ScheduledBackupRunnerTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.source=self.enterContext(Store(self.root/"data",mode="diagnostic"))
        self.destination=self.root/"backup";self.destination.mkdir()
        self.schedule=BackupScheduleStore(self.root)
        self.enabled=BackupSchedule(enabled=True,enabled_at=at(22,8),anchor_minutes=480)
        self.now=at(22,14)
        self.space=lambda _:SimpleNamespace(total=100*10**9,free=80*10**9)

    def configure(self):
        self.schedule.configure(self.schedule.read(),self.enabled,authorized=lambda:True)

    def tick(self,**kw):
        from awqm.backup_schedule import run_due_backup
        return run_due_backup(self.source,self.schedule,self.destination,self.now,
            authorized=kw.get("authorized",lambda:True),usage=kw.get("usage",self.space))

    def test_initial_off_and_reopen_runs_once_with_exact_verified_raw_scope(self):
        self.assertEqual(self.tick().state,"disabled")
        self.assertEqual(tuple(self.destination.iterdir()),())
        self.configure()
        from test_retention import sample,DAY,T
        from awqm.storage import day_start
        self.source.save(sample(T))
        self.source.aggregate_day(DAY,day_start("20261102"))
        result=self.tick()
        self.assertEqual(result.state,"verified")
        self.assertEqual(result.slot,self.now)
        self.assertEqual(self.schedule.read().last_claimed,self.now)
        manifest=verify(self.destination/result.name)
        self.assertTrue(manifest["include_raw"])
        self.assertTrue(manifest["include_aggregates"])
        self.assertIn("radio_"+DAY+".db",manifest["files"])
        self.assertIn("radio_1h_"+DAY[:6]+".db",manifest["files"])
        self.assertIn("radio_5m_"+DAY[:6]+".db",manifest["files"])
        self.assertTrue((self.source.root/("radio_"+DAY+".db")).is_file())
        self.assertEqual(manifest["scheduled_slot"],self.now)
        self.schedule=BackupScheduleStore(self.root)
        self.assertEqual(self.tick().state,"not_due")
        self.assertEqual(len(list(self.destination.iterdir())),1)

    def test_failed_or_revoked_before_dispatch_does_not_replace_existing_backup(self):
        self.configure()
        existing=self.destination/"manual-preserved"
        existing.mkdir();(existing/"keep").write_bytes(b"synthetic")
        with patch("awqm.maintenance.verified_backup",side_effect=OSError("synthetic copy failure")) as copy:
            result=self.tick()
            self.assertEqual(result.state,"failed")
            self.assertEqual(result.slot,self.now)
            copy.assert_called_once()
            self.assertEqual(self.tick().state,"not_due")
        self.assertEqual((existing/"keep").read_bytes(),b"synthetic")
        self.assertEqual(tuple(self.destination.iterdir()),(existing,))

    def test_low_space_or_owner_unavailable_is_held_without_reservation_or_copy(self):
        self.configure()
        with patch("awqm.maintenance.verified_backup") as copy:
            self.assertEqual(self.tick(authorized=lambda:False).state,"owner_unavailable")
            self.assertEqual(self.tick(usage=lambda _:SimpleNamespace(total=100*10**9,free=2*10**9)).state,"disk_protection")
            copy.assert_not_called()
        self.assertIsNone(self.schedule.read().last_claimed)
        self.assertEqual(tuple(self.destination.iterdir()),())

    def test_publication_does_not_replace_even_empty_directory(self):
        from awqm.fs_safe import publish_new_directory
        old=self.destination/"existing";old.mkdir()
        staged=self.destination/"staged";staged.mkdir();(staged/"keep").write_bytes(b"synthetic")
        with self.assertRaises(FileExistsError):
            publish_new_directory(staged,old)
        self.assertTrue(old.is_dir());self.assertEqual(tuple(old.iterdir()),())
        self.assertEqual((staged/"keep").read_bytes(),b"synthetic")

    def test_shared_maintenance_runs_only_explicit_schedule_with_owner_gate(self):
        from awqm.maintenance import Maintenance,BackgroundMaintenance
        self.configure()
        m=Maintenance(self.source,self.destination,clock=lambda:self.now,usage=self.space,
                      core_only=True,desktop=True,backup_schedule_root=self.root,
                      backup_owner_authorized=lambda:True)
        state=m.tick(force=True)
        self.assertEqual(state["scheduled_backup_state"],"verified")
        self.assertEqual(state["last_scheduled_backup"],self.now)
        self.assertEqual(state["status"],"ok")
        self.assertEqual(m.tick(force=True)["last_scheduled_backup"],self.now)
        self.assertEqual(len(list(self.destination.iterdir())),1)
        reader=object.__new__(BackgroundMaintenance)
        reader.maintenance,reader.last,reader.pending=m,state,None
        status=reader.web_status(False,None)
        self.assertEqual(status["scheduled_backup_state"],"verified")
        self.assertNotIn(str(self.root),repr(status))

    def test_service_backup_guard_never_creates_untrusted_control_directory(self):
        from awqm.maintenance import Maintenance
        from awqm.control_ledger import settings_restore_guard
        from contextlib import contextmanager
        self.configure()
        m=Maintenance(self.source,self.destination,clock=lambda:self.now,usage=self.space,
                      core_only=True,desktop=False,backup_schedule_root=self.root,
                      backup_owner_authorized=lambda:True,
                      scheduled_service_owner=("service","fixture",((1,2),)))
        control=self.root/"control"
        self.assertFalse(control.exists())
        calls=[]
        @contextmanager
        def observed_guard(root,*,strict_global=False):
            calls.append(strict_global)
            # Synthetic Windows native mutex adapter; actual guard code
            # must avoid the generic caller-mode directory creation.
            with patch("awqm.control_ledger.sys.platform","win32"), \
                 patch("awqm.control_ledger._acquire_win32_global_mutex",return_value=object()), \
                 patch("awqm.control_ledger._release_win32_mutex"):
                with settings_restore_guard(root,strict_global=strict_global):
                    yield
        from awqm.backup_schedule import BackupRun
        with patch("awqm.control_ledger.settings_restore_guard",side_effect=observed_guard), \
             patch("awqm.backup_schedule.run_due_backup",return_value=BackupRun("verified","fixture",self.now)), \
             patch("awqm.backup_schedule.run_manual_backup",return_value=BackupRun("verified","fixture")):
            m._tick_scheduled_backup(self.now)
            result,_=m.manual_backup(authorized=lambda:True)
        self.assertEqual(result.state,"verified")
        self.assertEqual(calls,[True,True])
        self.assertFalse(control.exists())

    def test_durable_failure_and_recovery_share_exact_receipt_without_repeating(self):
        from awqm.maintenance import Maintenance,BackgroundMaintenance
        from awqm.local_diagnostics import LocalDiagnostics
        from awqm.device_monitor import DeviceMonitor
        from awqm.device_profiles import Profiles
        from awqm.device_web import DeviceWeb
        from awqm.tray_status import TrayInput,derive_tray_presentation
        from awqm.desktop_panels import backup_log_sample,widget_text

        self.configure()
        allowed=[False]
        def runtime():
            return Maintenance(self.source,self.destination,clock=lambda:self.now,usage=self.space,
                core_only=True,desktop=True,backup_schedule_root=self.root,backup_owner_authorized=lambda:allowed[0])
        maintenance=runtime()
        failed=maintenance.tick(force=True)["scheduled_backup_event"]
        self.assertEqual(failed,{"state":"failed","cause":"owner_unavailable","at":self.now,
            "slot":self.now,"next_at":at(22,20),"retry":"when_available"})
        self.assertEqual(self.schedule.read().last_claimed,None)
        self.now=at(22,14,1)
        self.assertEqual(runtime().tick(force=True)["scheduled_backup_event"],failed)

        profiles=Profiles(self.root)
        diagnostics=LocalDiagnostics(self.root/"data",profiles=profiles.list)
        self.assertEqual(diagnostics.scheduled_backup_event(),failed)
        web=DeviceWeb(profiles,DeviceMonitor(diagnostics=diagnostics))
        web.alerts_enabled=True
        self.assertEqual(web.poll_alerts(),[])  # No restart balloon for the persisted failure.
        self.assertEqual(web.alert_history[0]["receipt"],failed)

        allowed[0]=True
        recovered=maintenance.tick(force=True)["scheduled_backup_event"]
        self.assertEqual(recovered,{"state":"recovered","cause":"verified","at":self.now,
            "slot":at(22,14),"next_at":at(22,20),"retry":"next_slot"})
        reader=object.__new__(BackgroundMaintenance)
        reader.maintenance,reader.last,reader.pending=maintenance,maintenance.state,None
        diagnostics._last_status=reader.web_status(False,None)
        events=web.poll_alerts()
        self.assertEqual([event["receipt"] for event in events],[recovered])
        self.assertEqual(web.poll_alerts(),[])
        snapshot=web.tray_snapshot()
        tray=derive_tray_presentation(TrayInput(local=snapshot))
        self.assertIn(events[0]["status"],tray.summary)
        self.assertIn(events[0]["status"],widget_text(tray,snapshot))
        log=backup_log_sample(snapshot,None)
        self.assertEqual(log,(recovered["at"],events[0]["status"]))
        self.assertIsNone(backup_log_sample(snapshot,log))
        self.assertEqual(len(list(self.destination.iterdir())),1)

    def test_default_off_manual_point_then_explicit_schedule_resume_and_disable(self):
        from awqm.maintenance import Maintenance
        def runtime():
            return Maintenance(self.source,self.destination,clock=lambda:self.now,usage=self.space,
                               core_only=True,desktop=True,backup_schedule_root=self.root,
                               backup_owner_authorized=lambda:True,existing_backup_root=True)

        m=runtime()
        default=self.schedule.read()
        self.assertEqual((default.policy.enabled,default.policy.hours),(False,6))
        for now in (at(21,8),at(22,8)):
            self.now=now
            state=m.tick(force=True)
            self.assertEqual(state["scheduled_backup_state"],"disabled")
            self.assertIsNone(state["next_scheduled_backup"])
        self.assertEqual(list(self.destination.iterdir()),[])
        manual,completed=m.manual_backup(authorized=lambda:True)
        self.assertEqual((manual.state,completed),("verified",self.now))
        manual_path=self.destination/manual.name
        from awqm.storage_locations import desktop_backup_binding
        original=verify(manual_path)
        self.assertEqual(original["desktop_binding"],desktop_backup_binding(self.root))
        self.assertNotIn("scheduled_slot",original)
        self.assertEqual(self.schedule.read(),default)

        self.configure()
        self.now=at(22,13,59)
        self.assertEqual(m.tick(force=True)["next_scheduled_backup"],at(22,14))
        self.assertEqual(list(self.destination.iterdir()),[manual_path])
        # Simulated resume skips intermediate slots; another runtime at the
        # same timestamp shares the durable claim, not the first object's memory.
        self.now=at(24,23)
        state=m.tick(force=True)
        self.assertEqual(state["scheduled_backup_state"],"verified")
        self.assertEqual(state["scheduled_backup_slot"],at(24,20))
        self.assertEqual(state["next_scheduled_backup"],at(25,2))
        paths=set(self.destination.iterdir())
        self.assertEqual(len(paths),2)
        scheduled=verify((paths-{manual_path}).pop())
        self.assertEqual(scheduled["scheduled_slot"],at(24,20))
        self.assertEqual(scheduled["desktop_binding"],original["desktop_binding"])
        restarted=runtime()
        self.assertEqual(restarted.tick(force=True)["next_scheduled_backup"],at(25,2))
        self.assertEqual(set(self.destination.iterdir()),paths)

        self.schedule.configure(self.schedule.read(),BackupSchedule(),authorized=lambda:True)
        self.now=at(25,8)
        state=restarted.tick(force=True)
        self.assertEqual(state["scheduled_backup_state"],"disabled")
        self.assertIsNone(state["next_scheduled_backup"])
        self.assertEqual(set(self.destination.iterdir()),paths)
        self.assertEqual(verify(manual_path),original)
