import json,tempfile,unittest,sqlite3
from collections import namedtuple
from pathlib import Path
from awqm.maintenance import Maintenance,verified_backup,verify,restore_new
from awqm.storage import Store,day_start
from awqm.model import Radio

def sample(t):
    return Radio("r","a","DEMO","w","5GHz",44,t,85,5,-94,source="aos8-cli-unvalidated")

class MaintenanceTests(unittest.TestCase):
    def test_aggregation_and_explicit_backup_restore(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root);s=Store(p/"data")
            t=day_start("20261101")+3600;s.save(sample(t))
            now=[day_start("20261102")]
            Usage=namedtuple("Usage","total used free")
            m=Maintenance(s,p/"backups",lambda:now[0],lambda _:Usage(100*10**9,40*10**9,60*10**9))
            a=m.tick()
            self.assertEqual(a["status"],"ok")
            self.assertGreater(a["database_bytes"],0)
            self.assertEqual(a["data_free_bytes"],60*10**9)
            self.assertEqual(a["last_aggregated_day"],"20261101")
            self.assertNotIn("last_backup", a)
            b=verified_backup(s,p/"backups"/"operator-request",include_aggregates=True)
            self.assertTrue(verify(b)["include_aggregates"])
            restored=Store(restore_new(b,p/"restored"))
            self.assertEqual(restored.snapshot()["radios"][0]["radio_id"],"r")
            self.assertEqual(len(restored.history("r",t,t+300,"5m")),1)
            self.assertEqual(restored.history("r",t,t+1),[])
            with self.assertRaises(ValueError):restored.save(sample(t+1))
            self.assertNotIn("last_backup",m.tick())
            now[0]+=86400
            daily=m.tick()
            self.assertNotIn("last_backup",daily)
            self.assertEqual([child.resolve() for child in (p/"backups").iterdir()],[b.resolve()])
            self.assertTrue((s.root/"radio_20261101.db").exists())
    def test_core_only_preserves_history_without_rollups_or_audit_backups(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root);s=Store(p/"data")
            t=day_start("20261101")+3600;s.save(sample(t))
            now=[day_start("20261104")]
            Usage=namedtuple("Usage","total used free")
            audit=p/"audit.db";audit.write_bytes(b"untouched")
            m=Maintenance(s,p/"backups",lambda:now[0],lambda _:Usage(100*10**9,40*10**9,60*10**9),
                          audit_path=audit, archive_days=7, core_only=True)
            for _ in range(3):
                self.assertEqual(m.tick()["status"],"ok")
                self.assertEqual(m.state["retention"],"disabled_core_only")
                self.assertEqual(m.state["archive_retention"],"disabled")
                now[0]+=86400
            self.assertEqual(list((p/"backups").iterdir()),[])
            self.assertEqual(audit.read_bytes(),b"untouched")
            self.assertEqual(len(s.history("r",t,t+1)),1)
            self.assertFalse(list((p/"data").glob("radio_5m_*.db")))

    def test_verified_backup_audits_only_success_without_paths(self):
        from unittest.mock import patch
        from awqm.audit import AuditLog
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)
            store=Store(p/"data")
            store.save(sample(1000))
            audit=AuditLog(p/"audit.db")
            good=verified_backup(store,p/"private-destination",audit_path=audit.path)
            self.assertIn("web-audit.db",verify(good)["files"])
            records=audit.recent_settings()
            self.assertEqual(len(records),1)
            self.assertEqual(set(records[0]),{"at","event"})
            self.assertEqual(records[0]["event"],"verified_backup_completed")
            with self.assertRaises(ValueError):
                verified_backup(store,good,audit_path=audit.path)
            self.assertEqual(audit.recent_settings(),records)
            with patch.object(AuditLog,"record",side_effect=OSError("private-path")):
                second=verified_backup(store,p/"second",audit_path=audit.path)
            self.assertIn("web-audit.db",verify(second)["files"])
            self.assertEqual(audit.recent_settings(),records)

    def test_corrupt_backup_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root);s=Store(p/"data");s.save(sample(1000))
            b=verified_backup(s,p/"backup")
            with (b/"core.db").open("ab") as f:f.write(b"damage")
            with self.assertRaises(ValueError):restore_new(b,p/"restored")
            self.assertFalse((p/"restored").exists())
    def test_legacy_demo_backup_rejected_before_restore(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)
            backup=verified_backup(Store(p/"data"),p/"backup")
            manifest=backup/"manifest.json"
            data=json.loads(manifest.read_text(encoding="utf-8"))
            data["mode"]="demo"
            manifest.write_text(json.dumps(data),encoding="utf-8")
            with self.assertRaisesRegex(ValueError,"unsupported backup manifest"):
                restore_new(backup,p/"restored")
            self.assertFalse((p/"restored").exists())
    def test_large_volume_keeps_wal_and_rollups_running_without_relaxing_backup_reserve(self):
        from contextlib import closing
        from unittest.mock import patch
        space = namedtuple("Usage", "total used free")(10**12, 960*10**9, 40*10**9)
        with tempfile.TemporaryDirectory() as root, patch("awqm.storage.shutil.disk_usage", return_value=space):
            with closing(Store(Path(root)/"data", pooled=True)) as store:
                now = day_start("20261102")
                job = Maintenance(store, Path(root)/"backups", lambda: now, lambda _: space)
                store.save(sample(now-3600))
                for offset in range(3):
                    store.save(sample(now+offset))
                    state = job.tick(force=True)
                    self.assertEqual((state["disk_level"], state["backup_disk_level"]), ("normal", "critical"))
                    self.assertEqual(state["status"], "ok")
                    self.assertGreater(state["wal_checkpoint"]["passive"], 0)
                self.assertEqual(state["last_aggregated_day"], "20261101")
                self.assertEqual(len(store.history("r", now-3600, now-3300, "5m")), 1)
                with self.assertRaisesRegex(RuntimeError, "disk_protection"):
                    verified_backup(store, job.backup_root / "blocked")

    def test_critical_disk_never_enters_wal_checkpoint_or_saves_maintenance_state(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            store = Store(path / "data")
            usage = namedtuple("Usage", "total used free")
            job = Maintenance(store, path / "backups", lambda: 1000,
                              lambda _: usage(100_000_000_000, 96_000_000_000, 4_000_000_000),
                              core_only=True)
            def no_checkpoint(**kwargs):
                self.fail("checkpoint writes are not permitted while critical")
            store.checkpoint_wal = no_checkpoint
            self.assertEqual(job.tick()["status"], "disk_protection")
            self.assertFalse(job.path.exists())
            self.assertEqual(list(job.backup_root.iterdir()), [])

    def test_low_disk_defers(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root);s=Store(p/"data")
            Usage=namedtuple("Usage","total used free")
            m=Maintenance(s,p/"backups",lambda:1000,lambda _:Usage(100*10**9,96*10**9,4*10**9))
            self.assertEqual(m.tick()["status"],"disk_protection")
            self.assertEqual(list((p/"backups").iterdir()),[])
