from contextlib import closing
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from threading import Event
from unittest.mock import patch

from awqm.maintenance import verified_backup,restore_new
from awqm.storage import Store
from awqm.rf_store import RFStore
from awqm.rf_rollup import Rollups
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

    def test_rollup_discards_changed_or_cancelled_snapshot_before_publish(self):
        with tempfile.TemporaryDirectory() as folder, Store(Path(folder) / "data") as store:
            rf = RFStore(store)
            self._session(rf, 100)
            group = next(g["group"] for g in rf.group_details() if len(g["member_slots"]) == 4)
            request = dict(group=group, band="5GHz", bucket=0, step=300, watermark=300)
            original = Rollups.prepare

            def stale(builder, *args, **kwargs):
                prepared = original(builder, *args, **kwargs)
                with store._db(rf.path) as writer:
                    writer.execute("UPDATE rf_raw_v1 SET value=42 WHERE group_id=? AND metric='utilization'", (group,))
                return prepared

            with patch.object(Rollups, "prepare", stale):
                self.assertFalse(rf.build_bucket(**request))
            cancel = Event()
            cancel.set()
            self.assertFalse(rf.build_bucket(**request, cancel=cancel))
            with store._read_db(rf.path) as reader:
                self.assertEqual(reader.execute("SELECT COUNT(*) FROM rf_rollup_v1").fetchone(), (0,))
            self.assertTrue(rf.build_bucket(**request))
            with store._read_db(rf.path) as reader:
                self.assertEqual(reader.execute("SELECT COUNT(*) FROM rf_rollup_v1").fetchone(), (1,))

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

    def test_board_metrics_legacy_missing_and_conflicting_interference(self):
        with tempfile.TemporaryDirectory() as f, Store(Path(f)/"data") as src:
            rf=RFStore(src)
            self._session(rf,100)
            group=next(g["group"] for g in rf.group_details() if len(g["member_slots"])==4)
            current=rf.board_metrics(group=group,band="5GHz",now=100)
            self.assertEqual(current["utilization"]["value"],91)
            self.assertIsNotNone(current["interference"]["value"])
            self.assertEqual(current["peak_interference"]["at"],100)
            self.assertIsNone(current["group_clients"])  # only one controller of four
            self.assertIsNone(rf.board_metrics(group=group,band="5GHz",now=221)["utilization"])
            self.assertIsNotNone(rf.board_metrics(group=group,band="5GHz",now=221)["peak_interference"])
            # Older upgrade: no backfill of unavailable interference; other metrics survive.
            with src._db(src.root/"core.db") as db:
                db.execute("DROP TRIGGER rf_prune_interference_v1")
                db.execute("DROP TABLE rf_interference_v1")
                db.execute("UPDATE metadata SET value='2' WHERE key='rf_cluster_ext'")
            rf.initialize()
            self.assertIsNone(rf.board_metrics(group=group,band="5GHz",now=100)["peak_interference"])
            self.assertEqual(rf.board_metrics(group=group,band="5GHz",now=100)["utilization"]["value"],91)
            self._session(rf,160)
            self.assertEqual(rf.board_metrics(group=group,band="5GHz",now=160)["peak_interference"]["at"],160)
            with src._db(src.root/"core.db") as db:
                db.execute("UPDATE rf_interference_v1 SET conflict=1 WHERE group_id=?", (group,))
            self.assertIsNone(rf.board_metrics(group=group,band="5GHz",now=160)["interference"])
            self.assertIsNone(rf.board_metrics(group=group,band="5GHz",now=160)["peak_interference"])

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
