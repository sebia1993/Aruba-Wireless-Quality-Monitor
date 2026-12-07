from contextlib import closing
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from awqm.maintenance import verified_backup,restore_new
from awqm.storage import Store
from awqm.rf_store import RFStore
from test_rf_cluster_analysis import TARGETS,A,B,frame
import test_rf_cluster_analysis as fixtures


class StoreRFTests(unittest.TestCase):
    def _session(self,rf,ts=100,ip="192.0.2.10"):
        obs=fixtures.ObservationTests()
        a=obs._snap("A3",ip,"02:00:00:00:00:10",ts,ts)
        b=obs._snap("B2","192.0.2.11","02:00:00:00:00:11",ts,ts)
        return rf.ingest(targets=TARGETS,instances={x:x+"-g1" for x in TARGETS},
                         frames={x:frame(x,m,ts) for m in (A,B) for x in m},
                         snapshots=[a,b],now=ts,site="synthetic")

    def test_upgrade_ingest_reopen_and_backup_restore(self):
        with tempfile.TemporaryDirectory() as f:
            p=Path(f)
            with Store(p/"data") as src:
                rf=RFStore(src)
                # Unmigrated Store reads as unavailable without silently writing.
                self.assertEqual(rf.groups(allowed_groups={"missing"}),[])
                first=self._session(rf)
                again=self._session(rf)
                self.assertEqual(first["groups_confirmed"],2)
                self.assertEqual((first["inserted"],again["duplicates"]),(8,8))
                backup=verified_backup(src,p/"backup")
            restored=restore_new(backup,p/"restored")
            with Store(restored) as dst:
                rf=RFStore(dst)
                rf.initialize()
                with dst._db(dst.root/"core.db") as db:
                    gids=[row[0] for row in db.execute("SELECT id FROM rf_group_v1 ORDER BY id")]
                self.assertEqual({r["members"] for r in rf.groups(allowed_groups=gids)},{2,4})
                allowed=rf.groups(allowed_groups=gids[:1])
                self.assertEqual(len(allowed),1)
                overview=rf.rank(group=gids[0],allowed_groups=gids[:1],band="5GHz",start=100,end=101)
                self.assertEqual(len(overview["utilization"]),1)
                self.assertEqual(overview["utilization"][0]["utilization"]["max"],91)
                with self.assertRaisesRegex(ValueError,"unavailable"):
                    rf.rank(group=gids[1],allowed_groups=gids[:1],band="5GHz",start=100,end=101)

    def test_other_store_never_inherits_group(self):
        with tempfile.TemporaryDirectory() as f:
            p=Path(f)
            with Store(p/"local") as local,Store(p/"service") as service:
                rf=RFStore(local)
                self._session(rf)
                with local._db(local.root/"core.db") as db:
                    gid=db.execute("SELECT id FROM rf_group_v1 LIMIT 1").fetchone()[0]
                other=RFStore(service)
                other.initialize()
                self.assertEqual(other.groups(allowed_groups={gid}),[])
                with self.assertRaisesRegex(ValueError,"unavailable"):
                    other.rank(group=gid,allowed_groups={gid},band="5GHz",start=0,end=200)

    def test_registration_proof_and_slot_reuse(self):
        import sqlite3
        from awqm.rf_identity import Generations
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)/"rf.db"
            with closing(sqlite3.connect(p)) as db, db:
                reg=Generations(db)
                a,_=reg.reconcile({"WLC-1":"fixture-old"})
                self.assertEqual(reg.reconcile({}),({},set()))
            with closing(sqlite3.connect(p)) as db, db:
                reg=Generations(db)
                again,retired=reg.reconcile({"WLC-1":"fixture-old"})
                self.assertEqual(again,a)
                self.assertFalse(retired)
                newer,retired=reg.reconcile({"WLC-1":"fixture-new"})
                self.assertEqual(retired,{a["WLC-1"]})
                self.assertNotEqual(newer,a)
                self.assertEqual(reg.forget("WLC-1"),newer["WLC-1"])
                self.assertNotEqual(reg.reconcile({"WLC-1":"fixture-new"})[0],newer)
