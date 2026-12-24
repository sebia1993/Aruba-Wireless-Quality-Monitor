"""06-A/B: actual due six-hour scheduled point and concurrent synthetic collection."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch
import sqlite3
import unittest

from awqm.backup_schedule import BackupSchedule, BackupScheduleStore
from awqm.maintenance import Maintenance,verify
from awqm.model import Radio
from awqm.storage import Store
from awqm.v15_api import V15Services
from test_backup_schedule_calendar import at


class ScheduledBackupRaceTests(unittest.TestCase):
    def case(self,mode):
        with TemporaryDirectory() as tmp:
            root=Path(tmp);destination=root/"backups";destination.mkdir()
            store=Store(root/"data",mode="diagnostic")
            svc=V15Services(root,store.root,clock=lambda:at(22,14))
            self.addCleanup(store.close);self.addCleanup(svc.close)
            key="fixture:02:00:00:00:00:01"; due=at(22,14)
            def collect(stamp):
                return store.save_cycle([Radio(key+":0",key,"AP","WLC-1","5GHz",44,stamp,25,5,-94,10,
                                    source="aos8-cli-unvalidated")])
            store.on_radio_recovered=svc.ingest_radios
            self.assertEqual(collect(due-60),1)
            schedule=BackupScheduleStore(root)
            owner=lambda:True
            low=[False]
            space=lambda _:SimpleNamespace(total=100*10**9,free=(2 if low[0] else 80)*10**9)
            m=Maintenance(store,destination,clock=lambda:due,usage=space,core_only=True,desktop=True,
                backup_schedule_root=root,backup_owner_authorized=owner,existing_backup_root=True)
            self.assertEqual((schedule.read().policy.enabled,schedule.read().policy.hours),(False,6))
            self.assertEqual(m.tick(force=True)["scheduled_backup_state"],"disabled")
            old,done=m.manual_backup(authorized=owner)
            self.assertEqual((old.state,done),("verified",due))
            previous=destination/old.name;original=verify(previous)
            schedule.configure(schedule.read(),BackupSchedule(enabled=True,enabled_at=at(22,8),anchor_minutes=480),
                               authorized=owner)
            real=store.backup
            reached,release=Event(),Event()
            if mode=="slow":
                # Simulated slow media, after actual raw stage, with duration recorded.
                slowdown=.15
            else: slowdown=0
            def slow(*a,**kw):
                # Pause immediately after immutable raw/core staging, before the
                # modern RF copy. This is an actual scheduled backup, not a fake return.
                result=real(*a,**kw)
                reached.set()
                if not release.wait(5): raise RuntimeError("fixture release missing")
                if slowdown: sleep(slowdown)
                if mode=="disk": low[0]=True
                return result
            with ThreadPoolExecutor(max_workers=2) as executor,patch.object(store,"backup",side_effect=slow) as copy:
                start=monotonic()
                work=executor.submit(m.tick,True)
                try:
                    self.assertTrue(reached.wait(5))
                    snapshot_staged=monotonic()
                    if mode=="concurrent":
                        self.assertEqual(executor.submit(collect,due).result(4),1)
                    elif mode=="shutdown":
                        m.stop_requested.set()
                finally:
                    release.set()
                state=work.result(5)
                end=monotonic()
                self.assertEqual(copy.call_count,1)
                self.assertEqual(schedule.read().last_claimed,due)
                # Restore valid space/owner for the same-slot check, do not rerun copy.
                low[0]=False;m.stop_requested.clear()
                reopened=Maintenance(store,destination,clock=lambda:due,usage=space,core_only=True,
                    desktop=True,backup_schedule_root=root,backup_owner_authorized=owner,existing_backup_root=True)
                reopened.tick(force=True)
                self.assertEqual(copy.call_count,1)
            self.assertEqual(verify(previous),original)
            expected="verified" if mode=="slow" else ("disk_protection" if mode=="disk" else "failed")
            print("BACKUP",mode,"scheduled",state.get("scheduled_backup_state"),"general",state.get("status"),
                "slot",state.get("scheduled_backup_slot"),"seconds",round(end-start,3),"raw_stage_seconds",round(snapshot_staged-start,3),flush=True)
            if mode=="disk":
                self.assertEqual(state["scheduled_backup_state"],"disk_protection")
            else:
                self.assertEqual(state["scheduled_backup_state"],expected)
            self.assertEqual(len(list(destination.iterdir())),2 if mode=="slow" else 1)
            if mode=="slow":
                self.assertGreaterEqual(end-snapshot_staged,slowdown)
                point=next(x for x in destination.iterdir() if x!=previous)
                self.assertEqual(verify(point)["scheduled_slot"],due)
            stamp=due+60 if mode=="concurrent" else due
            collect(stamp)
            self.assertEqual(collect(stamp),0)
            with closing(sqlite3.connect(store.root/"hourly-rf-v2.db")) as db:
                counts=db.execute("SELECT SUM(util_count),MAX(last_valid_at) FROM rf_hourly_v2").fetchone()
                self.assertEqual(counts,(3 if mode=="concurrent" else 2,stamp))
            self.assertEqual(store.pending_count(),0)
            raw_keys=[]
            for path in store.root.glob("radio_*.db"):
                with closing(sqlite3.connect(path)) as db:
                    raw_keys.extend(db.execute("SELECT radio_id,observed_at FROM radio_raw").fetchall())
            self.assertEqual(len(raw_keys),counts[0])
            self.assertEqual(len(set(raw_keys)),counts[0])
            print("COLLECTION",mode,"next",stamp,"rf_samples",counts[0],flush=True)
            svc.close();store.close()

    def test_actual_due_schedule(self):
        for mode in ("slow","disk","concurrent","shutdown"):
            with self.subTest(mode=mode): self.case(mode)
