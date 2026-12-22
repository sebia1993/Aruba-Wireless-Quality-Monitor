from pathlib import Path
from contextlib import closing
import sys
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from awqm.manual_history_plan import ManualHistoryPlanner, PlanRejected
from awqm.storage import day_start


class ManualHistoryPlanTest(TestCase):
    def test_bound_dates_and_single_use_never_remove(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            day="20261220"
            raw=root/f"radio_{day}.db"
            month=root/"radio_1h_202612.db"
            with closing(sqlite3.connect(raw)) as db:
                db.execute("CREATE TABLE radio_raw(radio_id TEXT, observed_at INTEGER PRIMARY KEY, payload TEXT)")
                db.execute("INSERT INTO radio_raw(observed_at) VALUES(?)",(day_start(day),))
                db.commit()
            with closing(sqlite3.connect(month)) as db:
                db.execute("CREATE TABLE radio_aggregate(bucket INTEGER PRIMARY KEY, radio_id TEXT, epoch TEXT, band TEXT, channel INTEGER, source TEXT, observed INTEGER)")
                db.executemany("INSERT INTO radio_aggregate(bucket) VALUES(?)",[(day_start(day),),(day_start(day)+86400,)])
                db.commit()
            planner=ManualHistoryPlanner(root,wall_clock=lambda:day_start("20261222"))
            inv=planner.inventory("20261220","20261221")
            self.assertEqual((inv.days[0].raw_rows,inv.days[0].hourly_rows,inv.days[1].hourly_rows),(1,1,1))
            owner=lambda:"fixture-owner"
            idle=lambda:True
            plan=planner.preview((day,),("raw","hourly"),owner=owner,quiescent=idle)
            self.assertEqual(plan.selected_rows_by_kind,(("raw",1),("hourly",1)))
            self.assertIsNone(plan.estimated_reclaim_bytes)
            self.assertEqual(inv.monthly_shared_bytes,month.stat().st_size)
            with self.assertRaises(PlanRejected):
                planner.authorize(plan.receipt,(day,),("raw","hourly"),owner=owner,quiescent=idle,approved=False)
            plan=planner.preview((day,),("raw","hourly"),owner=owner,quiescent=idle)
            with self.assertRaisesRegex(PlanRejected,"execution unavailable"):
                planner.authorize(plan.receipt,(day,),("raw","hourly"),owner=owner,quiescent=idle,approved=True)
            with self.assertRaises(PlanRejected):
                planner.authorize(plan.receipt,(day,),("raw","hourly"),owner=owner,quiescent=idle,approved=True)
            self.assertTrue(raw.is_file() and month.is_file())

    def test_read_only_inventory_missing_day_rollover_and_drift(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            path=root/"radio_20240229.db"
            def insert(day):
                with closing(sqlite3.connect(path)) as db:
                    db.execute("CREATE TABLE IF NOT EXISTS radio_raw(radio_id TEXT, observed_at INTEGER PRIMARY KEY, payload TEXT)")
                    db.execute("INSERT INTO radio_raw(observed_at) VALUES(?)",(day,))
                    db.commit()
            insert(day_start("20240229"))
            original=path.read_bytes()
            planner=ManualHistoryPlanner(root,wall_clock=lambda:day_start("20261222"))
            result=planner.inventory("20240229","20240301")
            self.assertEqual([d.day for d in result.days],["20240229","20240301"])
            self.assertEqual(result.retained_days,1)
            self.assertEqual(result.retained_raw_bytes,len(original))
            self.assertIsNone(result.days[1].raw_rows)
            self.assertEqual(path.read_bytes(),original)
            with self.assertRaises(PlanRejected):planner.inventory("20240301","20240229")
            with self.assertRaises(PlanRejected):planner.inventory("20230229","20230301")
            owner=lambda:"fixture"
            idle=lambda:True
            plan=planner.preview(("20240229",),("raw",),owner=owner,quiescent=idle)
            insert(day_start("20240229")+1)
            with self.assertRaisesRegex(PlanRejected,"storage changed"):
                planner.authorize(plan.receipt,plan.days,plan.kinds,owner=owner,quiescent=idle,approved=True)
            with self.assertRaisesRegex(PlanRejected,"matching preview"):
                planner.authorize(plan.receipt,plan.days,plan.kinds,owner=owner,quiescent=idle,approved=True)
            path.with_name(path.name+"-wal").touch()
            with self.assertRaisesRegex(PlanRejected,"not independently readable"):
                planner.inventory("20240229","20240229")

    def test_exact_nonconsecutive_selection_and_changed_owner(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            days=("20261111","20261114")
            for value in (*days,"20261112"):
                with closing(sqlite3.connect(root/f"radio_{value}.db")) as db:
                    db.execute("CREATE TABLE radio_raw(radio_id TEXT, observed_at INTEGER PRIMARY KEY, payload TEXT)")
                    db.execute("INSERT INTO radio_raw(observed_at) VALUES(?)",(day_start(value),))
                    db.commit()
            preserved={p.name:p.read_bytes() for p in root.iterdir()}
            stamp=[20]
            planner=ManualHistoryPlanner(root,clock=lambda:stamp[0],wall_clock=lambda:day_start("20261114"))
            owner=lambda:"one"
            idle=lambda:True
            with self.assertRaisesRegex(PlanRejected,"open history day"):
                planner.preview(days,("raw",),owner=owner,quiescent=idle)
            planner=ManualHistoryPlanner(root,clock=lambda:stamp[0],wall_clock=lambda:day_start("20261125"))
            with self.assertRaisesRegex(PlanRejected,"quiescence"):
                planner.preview(days,("raw",),owner=owner,quiescent=lambda:False)
            plan=planner.preview(days,("raw",),owner=owner,quiescent=idle)
            self.assertEqual(plan.days,days)
            self.assertEqual(plan.selected_rows_by_kind,(("raw",2),))
            for newdays,newowner in ((("20261112","20261114"),owner),(days,lambda:"two")):
                plan=planner.preview(days,("raw",),owner=owner,quiescent=idle)
                with self.assertRaisesRegex(PlanRejected,"scope changed"):
                    planner.authorize(plan.receipt,newdays,plan.kinds,owner=newowner,quiescent=idle,approved=True)
            plan=planner.preview(days,("raw",),owner=owner,quiescent=idle)
            stamp[0]+=90
            with self.assertRaisesRegex(PlanRejected,"scope changed"):
                planner.authorize(plan.receipt,days,plan.kinds,owner=owner,quiescent=idle,approved=True)
            self.assertEqual({p.name:p.read_bytes() for p in root.iterdir()},preserved)

    def test_reparse_or_symlink_ancestor_is_rejected_not_canonicalized(self):
        from awqm.manual_history_plan import _canonical_root
        with TemporaryDirectory() as folder:
            root=Path(folder).resolve()
            (root/"actual"/"data").mkdir(parents=True)
            link=root/"linked"
            try:
                link.symlink_to(root/"actual",target_is_directory=True)
            except OSError:
                self.skipTest("test runner cannot create a directory symlink")
            with self.assertRaises(PlanRejected):
                _canonical_root(link/"data")

    @skipUnless(sys.platform=="win32","requires Windows 8.3 spelling")
    def test_native_short_spelling_keeps_same_inventory(self):
        import win32api
        with TemporaryDirectory(prefix="AWQM long history fixture ") as folder:
            root=Path(folder)
            short=Path(win32api.GetShortPathName(str(root.resolve())))
            if short==root.resolve():
                self.skipTest("8.3 aliases disabled on this Windows fixture volume")
            current=ManualHistoryPlanner(short,wall_clock=lambda:day_start("20261222"))
            self.assertEqual(current.inventory("20261220","20261220").days[0].day,"20261220")
