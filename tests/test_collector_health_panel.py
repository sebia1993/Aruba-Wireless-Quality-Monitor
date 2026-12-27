"""Safe, locally bounded collection-health evidence."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
import json
import unittest

from awqm.health_metrics import HealthSampler, CollectionGapHistory
from awqm.local_diagnostics import LocalDiagnostics, restart_collection_gap
from awqm.storage import Store
from test_storage_lifecycle import row, T


class CollectorHealthPanelTests(unittest.TestCase):
    def test_overview_reads_last_publication_without_waiting_for_writer(self):
        with TemporaryDirectory() as temp, ThreadPoolExecutor(max_workers=1) as pool:
            state = LocalDiagnostics(Path(temp)/"data", profiles=lambda:())
            state._last_status = {"database_bytes":456, "health":{"rss_bytes":123}}
            with state._lock:
                storage, panel = pool.submit(state.overview_snapshot).result(timeout=2)
                state._last_status = {"database_bytes":789}
                writer_check = pool.submit(state.status)
                self.assertFalse(writer_check.done())
            self.assertEqual(storage["database_bytes"], 456)
            self.assertEqual(panel["database_bytes"], 456)
            self.assertEqual(panel["rss_bytes"], 123)
            self.assertNotIn(temp, json.dumps(panel))
            self.assertEqual(writer_check.result(timeout=2)["database_bytes"], 789)

    def test_gap_is_durable_without_recording_wall_clock_rollback_or_healthy_interval(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            tracker=CollectionGapHistory(root)
            tracker.observe(1000,100,persist=True)
            tracker.observe(1065,106,persist=True)  # 59s; not a collection gap
            self.assertEqual(tracker.snapshot(),[])
            tracker.observe(1135,116,persist=True)  # exactly 60s
            self.assertEqual(tracker.snapshot(),[{"at":1135,"seconds":60}])
            tracker.observe(1110,121,persist=True)  # wall moved back
            tracker.observe(1115,125,persist=True)
            self.assertEqual(CollectionGapHistory(root).snapshot(),tracker.snapshot())
            tracker.observe(1200,130,persist=False)
            self.assertEqual(len(tracker.snapshot()),2)
            self.assertEqual(len(CollectionGapHistory(root).snapshot()),1)
            copy=tracker.snapshot()
            copy[0]["at"]=0
            self.assertNotEqual(tracker.snapshot()[0]["at"],0)
            tracker.reset_anchor()
            tracker.observe(1800,150,persist=False)  # paused/restarted collection
            self.assertEqual(len(tracker.snapshot()),2)

    def test_rss_threshold_is_inclusive_and_wal_does_not_trigger_rss_restart_advice(self):
        value=[512 * 1024**2, 256*1024**2]
        sampler=HealthSampler("desktop",probe=lambda:(value[0],None),wal_probe=lambda _:value[1])
        for now in (0, 300, 600):
            health=sampler.sample(Path("unused"),now=now)
        self.assertTrue(health["rss_warning"])
        self.assertTrue(health["pressure_warning"])
        value[0]=None
        health=sampler.sample(Path("unused"),now=900)
        self.assertFalse(health["rss_warning"])
        self.assertIsNone(health["rss_bytes"])
        self.assertTrue(health["pressure_warning"])

    def test_panel_snapshot_uses_cached_safe_fields_only(self):
        with TemporaryDirectory() as temp:
            state=LocalDiagnostics(Path(temp)/"data",profiles=lambda:())
            state._last_status={"database_bytes":546,"secret":"LOCAL SENTINEL",
                                "health":{"rss_bytes":None,"rss_warning":False,"wal_bytes":33}}
            state._collection_gaps.observe(1000,100,persist=False)
            state._collection_gaps.observe(1080,104,persist=False)
            panel=state.collector_health()
            self.assertEqual(panel,{"database_bytes":546,"rss_bytes":None,"rss_warning":False,
                                   "gap_history":[{"at":1080,"seconds":76}],
                          "history_storage":{"suspended":False,"reason":None}})
            self.assertNotIn(temp,json.dumps(panel))
            self.assertNotIn("LOCAL SENTINEL",json.dumps(panel))

    def test_restart_gap_uses_only_committed_times_and_respects_long_poll_period(self):
        with TemporaryDirectory() as temp:
            store=Store(temp)
            self.addCleanup(store.close)
            self.assertIsNone(store.last_saved_observation())
            store.save(row(T))
            store.save(row(T-60))
            self.assertEqual(store.last_saved_observation(),T)
            self.assertIsNone(restart_collection_gap(T,T-60,60))
            self.assertIsNone(restart_collection_gap(T,T+119,60))
            self.assertIsNone(restart_collection_gap(T,T+600,600))
            self.assertEqual(restart_collection_gap(T,T+1200,600),
                             {"last_at":T,"resumed_at":T+1200,"seconds":1200})
            with store._db(store.root/"core.db") as db:
                db.execute("DELETE FROM metadata WHERE key='last_saved_radio_at'")
            self.assertEqual(store.last_saved_observation(),T)  # migrated release

    def test_writer_start_reports_the_saved_observation_gap_without_new_reads(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from awqm.device_profiles import DeviceProfile
        with TemporaryDirectory() as temp:
            root=Path(temp)/"data"
            store=Store(root)
            try:
                store.save(row(T))
            finally:
                store.close()
            profile=DeviceProfile("WLC-1","192.0.2.1","fixture")
            diag=LocalDiagnostics(root,profiles=lambda:(profile,),
                                  usage=lambda _:SimpleNamespace(total=500*2**30,free=100*2**30))
            try:
                with patch("awqm.local_diagnostics.time.time",return_value=T+121):
                    diag.open_writer(profile)
                    self.assertEqual(diag.collector_health()["restart_gap"]["seconds"],121)
                with patch("awqm.local_diagnostics.time.time",return_value=T+500):
                    diag.open_writer(profile)
                    self.assertEqual(diag.collector_health()["restart_gap"]["resumed_at"],T+121)
            finally:
                diag.close_writer()
