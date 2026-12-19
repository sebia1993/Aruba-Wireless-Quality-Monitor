from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3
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

    def test_durable_aligned_cluster_client_peak_excludes_partial_and_other_groups(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "data"
            with Store(root) as store:
                rf = RFStore(store)
                self._session(rf, 100)
                group = next(row["group"] for row in rf.current_rosters() if set(row["member_slots"]) == set(A))
                cohorts = (
                    {"members": A, "observed_members": A, "active": 9, "conflicts": 0,
                     "observed_at": 100, "newest_at": 105},
                    {"members": A, "observed_members": A[:-1], "active": 99, "conflicts": 0,
                     "observed_at": 106, "newest_at": 107},
                    {"members": B, "observed_members": B, "active": 77, "conflicts": 0,
                     "observed_at": 102, "newest_at": 107},
                )
                rf.ingest(targets=TARGETS, instances={x:x+"-g1" for x in TARGETS}, now=110, snapshots=[],
                          frames={x:frame(x,m,110) for m in (A,B) for x in m}, cluster_client_cohorts=cohorts)
            with Store(root) as store:
                rf = RFStore(store)
                peak = rf.cluster_client_peak(group, A, now=111)
                self.assertEqual((peak["clients"], peak["at"], peak["newest_at"]), (9, 100, 105))
                self.assertIsNone(rf.cluster_client_peak(group, A[:-1], now=111))
                future = 86506
                rf.ingest(targets=TARGETS, instances={x:x+"-g1" for x in TARGETS}, now=future, snapshots=[],
                          frames={x:frame(x,m,future) for m in (A,B) for x in m})
                self.assertEqual(next(r for r in rf.current_rosters() if r["group"] == group)["last_at"], future)
                self.assertIsNone(rf.cluster_client_peak(group, A, now=future))
                rf.sync_registrations({"A1": ("192.0.2.1", "synthetic-replaced")}, now=future)
                self.assertIsNone(rf.cluster_client_peak(group, A, now=future))

    def test_conflicting_cluster_cohort_replay_is_not_a_peak(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / "data") as store:
            rf = RFStore(store)
            self._session(rf, 100)
            group = next(row["group"] for row in rf.current_rosters() if set(row["member_slots"]) == set(B))
            cohort = {"members": B, "observed_members": B, "active": 9, "conflicts": 0,
                      "observed_at": 100, "newest_at": 105}
            def save(item):
                rf.ingest(targets=TARGETS, instances={x:x+"-g1" for x in TARGETS}, now=110, snapshots=[],
                          frames={x:frame(x,m,110) for m in (A,B) for x in m}, cluster_client_cohorts=(item,))
            save(cohort); save(cohort)
            self.assertEqual(rf.cluster_client_peak(group, B, now=111)["samples"],1)
            save({**cohort,"active":98})
            self.assertIsNone(rf.cluster_client_peak(group, B, now=111))

    def test_optional_cluster_cohort_storage_failure_preserves_rf_membership(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / "data") as store:
            rf = RFStore(store)
            with patch.object(rf, "_save_client_cohorts", side_effect=sqlite3.OperationalError("synthetic")):
                result = self._session(rf, 100)
            self.assertTrue(result["cluster_clients_store_unavailable"])
            self.assertEqual(result["groups_confirmed"], 2)
            self.assertEqual(len(rf.current_rosters()), 2)

    def test_current_roster_does_not_need_telemetry_and_rejects_retired_identity(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / "data") as store:
            rf = RFStore(store)
            self._session(rf)
            with patch.object(rf, "_group_details_rows", side_effect=AssertionError("telemetry projection")):
                self.assertEqual({frozenset(r["member_slots"]) for r in rf.current_rosters()},
                                 {frozenset(A), frozenset(B)})
            rf.sync_registrations({"A1": ("192.0.2.1", "synthetic-new-proof")}, now=101)
            self.assertEqual([tuple(r["member_slots"]) for r in rf.current_rosters()], [B])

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
