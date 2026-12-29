"""AWQM storage change A01: scheduled legacy settings cannot consent to delete."""
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, PropertyMock, patch

from awqm.maintenance import Maintenance
from awqm.storage import Store, day_start


class StorageOperatorConsent(unittest.TestCase):
    def test_old_retention_settings_never_call_cleanup_without_this_time_approval(self):
        observed = Counter()
        volumes = SimpleNamespace(total=10**12, free=12*10**10)
        for desktop in (True, False):
            with TemporaryDirectory() as tmp:
                profile = Path(tmp)
                store = Store(profile/"data")
                clock = [day_start("20261221")]
                legacy = SimpleNamespace(run=Mock(return_value="idle"))
                choice = SimpleNamespace(get=lambda:7)
                m = Maintenance(store,profile/"backup",clock=lambda:clock[0],
                                usage=lambda _:volumes,retention=legacy,
                                archive_days=7,core_only=desktop,
                                raw_history_choice=choice if desktop else None,desktop=desktop)
                # These spies stop lower-level mutations. The real periodic entry
                # point must never get this far based on stale settings alone.
                with patch.object(type(store.stability),"enabled",new_callable=PropertyMock,return_value=True), \
                     patch.object(store.stability,"cleanup",return_value={"state":"idle"}) as evidence, \
                     patch.object(m,"_selected_raw_history",return_value="idle",create=True) as radio:
                    archive = Mock(return_value="idle")
                    if m.archive_retention is not None:
                        m.archive_retention.run = archive
                    for _ in range(2):
                        m.tick()
                        clock[0] += 86400
                observed.update({"desktop_radio" if desktop else "service_radio":radio.call_count,
                                 "desktop_ap" if desktop else "service_ap":evidence.call_count,
                                 "desktop_retention" if desktop else "service_retention":legacy.run.call_count,
                                 "desktop_archive" if desktop else "service_archive":archive.call_count})
        self.assertEqual({k:v for k,v in observed.items() if v}, {},
                         "A01: a periodic maintenance tick must not dispatch deletions")

    def test_old_backup_timestamps_do_not_opt_into_new_schedule_on_restart(self):
        volumes = SimpleNamespace(total=10**12, free=12*10**10)
        for desktop in (True, False):
            with self.subTest(desktop=desktop), TemporaryDirectory() as tmp:
                profile = Path(tmp)
                store = Store(profile/"data")
                clock = [day_start("20261221")]
                with patch("awqm.maintenance.verified_backup", return_value=Path("fixture")) as backup:
                    for elapsed in (0, 6*3600, 8*86400):
                        m = Maintenance(store, profile/"backup", clock=lambda:clock[0]+elapsed,
                                        usage=lambda _:volumes, core_only=desktop, desktop=desktop)
                        m.state.update(last_core_backup=1, last_aggregate_backup=1)
                        self.assertEqual(m.tick()["status"], "ok")
                    backup.assert_not_called()

    def test_missing_backup_volume_does_not_pause_collection_maintenance(self):
        from awqm.maintenance import BackgroundMaintenance

        for free_gb, level in ((120, "normal"), (20, "warning")):
            with self.subTest(free_gb=free_gb), TemporaryDirectory() as tmp:
                root=Path(tmp)
                store=Store(root/"data")
                backup=root/"backup"
                def usage(target):
                    if Path(target).resolve()==backup.resolve():
                        raise OSError("fixture disconnected volume")
                    return SimpleNamespace(total=1000*10**9,free=free_gb*10**9)
                worker=Maintenance(store,backup,clock=lambda:day_start("20261221"),
                                   usage=usage,core_only=True,desktop=True)
                with patch.object(store,"checkpoint_wal",return_value="checkpointed") as checkpoint:
                    state=worker.tick()
                    checkpoint.assert_called_once()
                self.assertEqual((state["status"],state["disk_level"],state["backup_disk_level"]),
                                 ("ok",level,"unknown"))
                self.assertEqual((state["data_total_bytes"],state["data_free_bytes"]),(1000*10**9,free_gb*10**9))
                self.assertIsNone(state["backup_total_bytes"])
                reader=object.__new__(BackgroundMaintenance)
                reader.maintenance,reader.last,reader.pending=worker,state,None
                view=reader.web_status(False,None)
                self.assertEqual(view["data_total_bytes"],1000*10**9)
                self.assertIsNone(view["backup_free_bytes"])
                self.assertNotIn(str(root),repr(view))

    def test_missing_collection_volume_preserves_state_even_if_backup_has_space(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            store=Store(root/"data")
            def usage(target):
                if Path(target).resolve()==store.root.resolve():
                    raise OSError("fixture disconnected collection volume")
                return SimpleNamespace(total=60*10**9,free=40*10**9)
            worker=Maintenance(store,root/"backup",clock=lambda:day_start("20261221"),
                               usage=usage,core_only=True,desktop=True)
            with patch.object(store,"checkpoint_wal") as checkpoint:
                state=worker.tick()
                checkpoint.assert_not_called()
            self.assertEqual(state["status"],"disk_protection")
            self.assertIsNone(state["data_total_bytes"])
            self.assertEqual(state["backup_total_bytes"],60*10**9)
            self.assertFalse(worker.path.exists())

    def test_public_maintenance_never_advertises_legacy_automatic_deletion_as_enabled(self):
        from awqm.maintenance import BackgroundMaintenance
        for core_only in (True,False):
            reporter=object.__new__(BackgroundMaintenance)
            reporter.maintenance=SimpleNamespace(core_only=core_only,hold_reason=None)
            reporter.last={"status":"ok","raw_history_days":7,"last_retention_attempt":123,
                           "last_archive_retention_attempt":124,"raw_history_backup_at":125}
            reporter.pending=None
            status=reporter.web_status(True,30)
            self.assertIs(status["retention_enabled"],False)
            self.assertEqual(status["last_retention_attempt"],123)
            self.assertEqual(status["last_archive_retention_attempt"],124)
            self.assertEqual(status["last_protection_backup"],125)
            self.assertIs(status["policy_editable"],False)
