import tempfile,unittest,json,csv,io
from pathlib import Path
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import patch
from threading import Event, Thread, Timer
from time import monotonic
from awqm.storage import Store,day_start
from awqm.model import Radio
from awqm.diagnostic_view import DiagnosticView
from awqm.reporting import csv_report,html_report

class DiagnosticHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.store=Store(Path(self.temp.name)/"data",mode="diagnostic")
        self.base=day_start("20261030")
        self.now=self.base+4*86400
        self.rid="site:02:00:00:00:00:01:0"
        for offset in (0,86400,2*86400):
            for minute in (0,60,120):
                self.store.save(self.radio(self.base+offset+minute,80))
            from awqm.storage import day_for
            self.store.aggregate_day(day_for(self.base+offset),self.now)
        self.view=DiagnosticView(self.store,lambda:self.now,key=b"fixture")
        self.view.publish({},[])
        self.token=self.view.token(self.rid)
    def radio(self,t,u):
        return Radio(self.rid,"site:02:00:00:00:00:01","DEMO-AP","w1","5GHz",44,t,u,10,-94,
                     source="aos8-cli-unvalidated",epoch="w1:5GHz:AP:44")
    def test_history_waits_for_a_brief_writer_but_fails_closed_during_long_contention(self):
        for brief in (True, False):
            with self.subTest(brief=brief):
                entered, release = Event(), Event()

                def writer():
                    with self.store.lock:
                        entered.set()
                        release.wait(3)

                thread = Thread(target=writer, daemon=True)
                thread.start()
                timer = None
                try:
                    self.assertTrue(entered.wait(2))
                    if brief:
                        timer = Timer(0.05, release.set)
                        timer.start()
                        self.assertEqual(self.view.history(self.token, self.base, self.now)["count"], 9)
                    else:
                        start = monotonic()
                        with self.assertRaisesRegex(RuntimeError, "storage busy"):
                            self.view.history(self.token, self.base, self.now)
                        self.assertLess(monotonic() - start, 1.5)
                finally:
                    release.set()
                    if timer:
                        timer.cancel()
                        timer.join()
                    thread.join(2)
                self.assertFalse(thread.is_alive())

    def test_desktop_history_does_not_block_on_unrelated_staged_samples(self):
        from awqm.local_diagnostics import _ReadStore
        reader = _ReadStore(self.store.root)
        view = DiagnosticView(reader, lambda:self.now, key=b"fixture")
        view.publish({}, [])
        expected = view.history(self.token,self.base,self.now)
        # Pause after durable staging. One pending row belongs to another
        # Radio, the second falls exactly at the exclusive upper boundary.
        other = replace(self.radio(self.base + 180, 77),radio_id=self.rid[:-1]+"1")
        with patch.object(self.store,"recover",return_value=0):
            self.store.save_batch([other,self.radio(self.now,65)])
        with patch("awqm.diagnostic_view._HISTORY_PENDING_WAIT_SECONDS",0):
            self.assertEqual(view.history(self.token,self.base,self.now),expected)
            with self.assertRaisesRegex(RuntimeError,"storage pending"):
                view.history(self.token,self.now,self.now+1)
            with self.assertRaisesRegex(RuntimeError,"storage pending"):
                view.history(self.token,self.base,self.now,"5m")
        self.assertEqual(reader.pending_count(),2)
        self.store.recover()
        self.assertEqual(view.history(self.token,self.now,self.now+1)["count"],1)

    def test_desktop_history_discards_results_if_matching_rows_stage_during_read(self):
        from awqm.local_diagnostics import _ReadStore
        reader = _ReadStore(self.store.root)
        view = DiagnosticView(reader, lambda:self.now, key=b"fixture")
        view.publish({}, [])
        read = reader.history
        def overlapping(*args,**kwargs):
            with patch.object(self.store,"recover",return_value=0):
                self.store.save(self.radio(self.base+180,64))
            return read(*args,**kwargs)
        with patch("awqm.diagnostic_view._HISTORY_PENDING_WAIT_SECONDS",0), patch.object(reader,"history",overlapping):
            with self.assertRaisesRegex(RuntimeError,"storage pending"):
                view.history(self.token,self.base,self.now)
        self.assertEqual(reader.pending_count(),1)
        self.store.recover()
        self.assertEqual(view.history(self.token,self.base,self.now)["count"],10)

    def test_desktop_reader_waits_for_real_staged_writer(self):
        from awqm.local_diagnostics import _ReadStore
        reader = _ReadStore(self.store.root)
        view = DiagnosticView(reader, lambda: self.now, key=b"fixture")
        view.publish({}, [])
        staged, proceed = Event(), Event()
        recover = self.store.recover
        errors = []

        def held_recovery():
            staged.set()
            if not proceed.wait(2):
                raise RuntimeError("test writer did not resume")
            return recover()

        def write():
            try:
                self.store.save(self.radio(self.base + 180, 70))
            except Exception as exc:
                errors.append(exc)

        with patch.object(self.store, "recover", held_recovery):
            thread = Thread(target=write, daemon=True)
            thread.start()
            try:
                self.assertTrue(staged.wait(2))
                self.assertEqual(reader.pending_count(), 1)
                # The deadline path must not read potentially partial history.
                with patch("awqm.diagnostic_view._HISTORY_PENDING_WAIT_SECONDS", 0.02):
                    with patch.object(reader, "history", wraps=reader.history) as fetch:
                        with self.assertRaisesRegex(RuntimeError, "storage pending"):
                            view.history(self.token, self.base, self.now)
                        fetch.assert_not_called()
                timer = Timer(0.08, proceed.set)
                timer.start()
                try:
                    result = view.history(self.token, self.base, self.now)
                    self.assertEqual(result["count"], 10)
                    self.assertIn(70, [row["utilization"] for row in result["rows"]])
                finally:
                    proceed.set()
                    timer.join()
            finally:
                proceed.set()
                thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

    def test_aggregate_windows_and_exports(self):
        for resolution in ("5m","1h"):
            h=self.view.history(self.token,self.base,self.now,resolution)
            self.assertEqual(h["count"],3)
            self.assertEqual(h["coverage"]["observed_samples"],9)
            self.assertEqual(h["coverage"]["valid_samples"],9)
            self.assertEqual(h["rows"][0]["utilization_avg"],80)
            self.assertEqual(h["rows"][0]["risky"],3)
            self.assertTrue(h["coverage"]["complete_days_only"])
            for data in (json.dumps(h),csv_report(h).decode("utf-8-sig"),html_report(h).decode("utf-8")):
                self.assertNotIn(self.rid,data)
                self.assertNotIn("02:00:00:00:00:01",data)
            self.assertIn("+09:00",h["rows"][0]["bucket_kst"])
        raw=self.view.history(self.token,self.base,self.now)
        self.assertEqual(raw["count"],9)
        self.assertFalse(raw["coverage"]["complete_days_only"])
        self.assertEqual(raw["rows"][0]["context_id"],h["rows"][0]["context_id"])
        for resolution,days in (("raw",8),("5m",31),("1h",366)):
            with self.assertRaises(ValueError):self.view.history(self.token,self.base,self.base+days*86400,resolution)
        with self.assertRaises(ValueError):self.view.history(self.token,self.base,self.now,"invalid")
    def test_invalidated_day_never_bridged(self):
        self.store.save(self.radio(self.base+86400+180,30))
        h=self.view.history(self.token,self.base,self.now,"5m")
        self.assertEqual([r["bucket"] for r in h["rows"]],[self.base,self.base+2*86400])
        self.store.aggregate_day("20261031",self.now)
        h=self.view.history(self.token,self.base,self.now,"5m")
        self.assertEqual(h["count"],3)
        self.assertEqual(h["coverage"]["observed_samples"],10)

    def test_indexed_manifest_window_preserves_day_and_revision_boundaries(self):
        # The window ends exactly at midnight after the second day; the
        # third day's valid aggregate must not be selected.
        self.store.save(self.radio(self.base+86400+180,30))
        trace=[]
        open_db=self.store._read_db

        @contextmanager
        def traced(path):
            with open_db(path) as connection:
                if path==self.store.root/"core.db":
                    connection.set_trace_callback(trace.append)
                yield connection

        with patch.object(self.store,"_read_db",traced):
            report=self.view.history(self.token,self.base,self.base+2*86400,"5m")
        self.assertEqual([r["bucket"] for r in report["rows"]],[self.base])
        queries=[q for q in trace if "SELECT day FROM aggregate_manifest WHERE" in q]
        self.assertEqual(len(queries),1)
        self.assertIn("day>='20261030'",queries[0])
        self.assertIn("day<='20261031'",queries[0])
        with open_db(self.store.root/"core.db") as c:
            plan=c.execute("EXPLAIN QUERY PLAN "+queries[0]).fetchall()
        self.assertTrue(any("SEARCH aggregate_manifest" in r[3] and "day>?" in r[3] for r in plan),plan)
        # Rebuild the invalidated day and cross the month boundary.
        self.store.aggregate_day("20261031",self.now)
        report=self.view.history(self.token,self.base+86400,self.base+2*86400+1,"1h")
        self.assertEqual([r["bucket"] for r in report["rows"]],[self.base+86400,self.base+2*86400])

    def test_history_context_tokens_cached_per_request_not_per_radio_or_session(self):
        self.store.save(replace(self.radio(self.base+180,30),epoch="changed-epoch"))
        expected=[self.view.token("history-context:"+e)[:16]
                  for e in ("w1:5GHz:AP:44","changed-epoch")]
        for _ in range(2):
            with patch.object(self.view,"token",wraps=self.view.token) as spy:
                h=self.view.history(self.token,self.base,self.now,"raw")
            self.assertEqual(spy.call_count,2)
            self.assertEqual(h["count"],10)
            self.assertEqual([r["context_id"] for r in h["rows"]],
                             [expected[0]]*3+[expected[1]]+[expected[0]]*6)
            self.assertNotIn("changed-epoch",json.dumps(h))

    def test_diagnostic_export_preserves_returned_coverage_and_empty_range(self):
        for resolution in ("raw","5m","1h"):
            with self.subTest(resolution=resolution):
                h=self.view.history(self.token,self.base,self.now,resolution)
                exported=list(csv.DictReader(io.StringIO(csv_report(h).decode("utf-8-sig"))))
                self.assertEqual(len(exported),h["count"])
                for row in exported:
                    self.assertEqual(row["record_type"],"observation")
                    self.assertEqual(row["query_radio_token"],self.token)
                    self.assertEqual(row["returned_rows"],str(h["count"]))
                    self.assertEqual(row["row_limit"],str(h["limit"]))
                    self.assertEqual(row["returned_observed_samples"],"9")
                    self.assertEqual(row["returned_valid_samples"],"" if resolution=="raw" else "9")
                    self.assertEqual(row["complete_days_only"],str(resolution!="raw"))
                    self.assertEqual(row["coverage_scope"],"returned_rows_only")
                    self.assertEqual(row["service_impact"],"unverified")
                    self.assertIn("+09:00",row["first_returned_at_kst"])
                    self.assertIn("+09:00",row["last_returned_at_kst"])
                rendered=html_report(h).decode("utf-8")
                self.assertIn("조회 결과의 관측 범위",rendered)
                self.assertIn("전체 기간의 수집 성공률이 아닙니다",rendered)
                self.assertNotIn(self.rid,rendered)
                empty=self.view.history(self.token,self.base-86400,self.base,resolution)
                self.assertEqual(empty["count"],0)
                rows=list(csv.DictReader(io.StringIO(csv_report(empty).decode("utf-8-sig"))))
                self.assertEqual(len(rows),1)
                row=rows[0]
                self.assertEqual(row["record_type"],"query_metadata")
                self.assertEqual(row["query_radio_token"],self.token)
                self.assertEqual(row["returned_rows"],"0")
                self.assertEqual(row["returned_observed_samples"],"0")
                self.assertEqual(row["returned_valid_samples"],"" if resolution=="raw" else "0")
                self.assertEqual(row["first_returned_at_kst"],"")
                self.assertEqual(row["last_returned_at_kst"],"")
                self.assertTrue(all(row[key]=="" for key in empty["fields"]))
                self.assertEqual(row["service_impact"],"unverified")
                self.assertIn("빈 결과 및 미관측 구간",html_report(empty).decode("utf-8"))

    def test_export_truncation_describes_returned_rows_not_complete_coverage(self):
        sample=self.store.history(self.rid,self.base,self.now,"raw",1)[0]
        with patch.object(self.store,"history",return_value=[dict(sample,observed_at=self.base+i) for i in range(2001)]):
            report=self.view.history(self.token,self.base,self.now,"raw")
        self.assertTrue(report["truncated"])
        self.assertEqual(report["count"],2000)
        exported=list(csv.DictReader(io.StringIO(csv_report(report).decode("utf-8-sig"))))
        self.assertEqual(len(exported),2000)
        self.assertTrue(all(row["truncated"]=="True" and row["returned_rows"]=="2000"
                            and row["returned_observed_samples"]=="2000"
                            and row["coverage_scope"]=="returned_rows_only"
                            for row in exported))
        self.assertNotIn(self.rid,csv_report(report).decode("utf-8-sig"))
