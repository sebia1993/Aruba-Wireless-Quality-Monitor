import tempfile,unittest,json,csv,io
from pathlib import Path
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import patch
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
    def test_late_samples_keep_latest_value_and_distinguish_zero_from_missing(self):
        # An older replay must be queryable, but must not replace the most
        # recent observation presented by the same diagnostic view.
        zero_at, missing_at = self.base + 10, self.base + 20
        latest_at = self.base + 2 * 86400 + 120
        self.assertEqual(self.store.save_cycle([
            self.radio(missing_at, None), self.radio(zero_at, 0)]), 0)

        reopened = Store(self.store.root, mode="diagnostic")
        self.assertEqual(reopened.pending_count(), 0)
        view = DiagnosticView(reopened, lambda: self.now, key=b"fixture")
        view.publish({}, [(self.rid, zero_at), (self.rid, missing_at)])
        latest, = view.page()["rows"]
        self.assertEqual((latest["observed_at"], latest["utilization"], latest["freshness"]),
                         (latest_at, 80, "stale_or_unconfirmed"))

        history = view.history(self.token, self.base, self.base + 60)
        self.assertEqual([(r["observed_at"], r["utilization"]) for r in history["rows"]],
                         [(self.base, 80), (zero_at, 0), (missing_at, None)])
        self.assertEqual(history["coverage"]["observed_samples"], 3)

    def test_interrupted_storage_write_leaves_last_value_stale_until_recovery(self):
        previous_at, next_at = self.now - 60, self.now
        self.store.save(self.radio(previous_at, 55))
        self.view.publish({}, [(self.rid, previous_at)])
        before = self.view.page()
        self.assertTrue(before["available"])
        self.assertEqual([(r["observed_at"], r["utilization"], r["freshness"])
                          for r in before["rows"]], [(previous_at, 55, "observed")])

        # Interrupt a real SQLite save between durable staging and raw commit.
        with patch.object(self.store, "recover", side_effect=OSError("fixture interrupted write")):
            with self.assertRaisesRegex(OSError, "fixture interrupted write"):
                self.store.save(self.radio(next_at, 0))
        self.assertEqual(self.store.pending_count(), 1)
        self.view.publish({}, [(self.rid, next_at)])
        failed = self.view.page()
        self.assertFalse(failed["available"])
        self.assertEqual([(r["observed_at"], r["utilization"], r["freshness"])
                          for r in failed["rows"]], [(previous_at, 55, "stale_or_unconfirmed")])
        self.assertEqual(self.view.page(freshness="observed")["total"], 0)
        self.assertFalse(self.view.notification()["available"])

        self.assertEqual(self.store.recover(), 1)
        self.assertEqual(self.store.pending_count(), 0)
        self.view.publish({}, [(self.rid, next_at)])
        recovered = self.view.page(freshness="observed")
        self.assertTrue(recovered["available"])
        self.assertEqual([(r["observed_at"], r["utilization"], r["freshness"])
                          for r in recovered["rows"]], [(next_at, 0, "observed")])

    def test_partial_controller_publication_keeps_retained_rows_out_of_current_filter(self):
        # Two physical APs share a name and numeric value. Only one controller
        # supplies a current observation after the first coherent publication.
        previous_at, next_at = self.now - 60, self.now
        other_id = "site:02:00:00:00:00:02:0"
        self.store.save_batch([
            self.radio(previous_at, 0),
            replace(self.radio(previous_at, 0), radio_id=other_id,
                    ap_id="site:02:00:00:00:00:02", controller="w2", epoch="w2:5GHz:AP:44"),
        ])
        self.view.publish({"coherent_controllers": 2, "expected_controllers": 2},
                          [(self.rid, previous_at), (other_id, previous_at)])
        self.assertEqual(self.view.page(freshness="observed")["total"], 2)

        self.store.save(self.radio(next_at, 0))
        self.view.publish({"coherent_controllers": 1, "expected_controllers": 2},
                          [(self.rid, next_at)])
        state = self.view.page(query="DEMO-AP")
        self.assertTrue(state["available"])
        self.assertEqual((state["coherent_controllers"], state["expected_controllers"]), (1, 2))
        self.assertEqual({r["controller"]: (r["id"], r["observed_at"], r["utilization"], r["freshness"])
                          for r in state["rows"]},
                         {"w1": (self.token, next_at, 0, "observed"),
                          "w2": (self.view.token(other_id), previous_at, 0, "stale_or_unconfirmed")})
        self.assertEqual(self.view.page(controller="w2", freshness="observed")["total"], 0)
        retained, = self.view.page(controller="w2", freshness="stale_or_unconfirmed")["rows"]
        self.assertEqual(retained["id"], self.view.token(other_id))

    def test_invalidated_day_never_bridged(self):
        self.store.save(self.radio(self.base+86400+180,30))
        h=self.view.history(self.token,self.base,self.now,"5m")
        self.assertEqual([r["bucket"] for r in h["rows"]],[self.base,self.base+2*86400])
        self.store.aggregate_day("20261031",self.now)
        h=self.view.history(self.token,self.base,self.now,"5m")
        self.assertEqual(h["count"],3)
        self.assertEqual(h["coverage"]["observed_samples"],10)

    def test_raw_history_adjacent_windows_at_kst_month_rollover_do_not_overlap(self):
        midnight = day_start("20261101")
        self.store.save(self.radio(midnight - 1, None))
        # Also store a different Radio's sample at the same midnight;
        # it must not appear in a query for this Radio.
        self.store.save(replace(self.radio(midnight, 99), radio_id="fixture-other:0"))
        self.store.save(self.radio(midnight + 1, 0))
        windows = [(midnight - 1, midnight), (midnight, midnight + 2)]
        expected = [[(midnight - 1, None)], [(midnight, 80), (midnight + 1, 0)]]
        for (start, end), want in zip(windows, expected):
            with self.subTest(start=start):
                data = self.view.history(self.token, start, end)
                self.assertEqual([(r["observed_at"], r["utilization"]) for r in data["rows"]], want)
                self.assertEqual((data["coverage"]["first_at"], data["coverage"]["last_at"]),
                                 (want[0][0], want[-1][0]))
                export = list(csv.DictReader(io.StringIO(csv_report(data).decode("utf-8-sig"))))
                self.assertEqual([r["observed_at_kst"] for r in export],
                                 [r["observed_at_kst"] for r in data["rows"]])
                self.assertEqual([r["utilization"] for r in export],
                                 ["" if value is None else str(value) for _, value in want])

    def test_indexed_manifest_window_preserves_day_and_revision_boundaries(self):
        # The window ends exactly at midnight after the second day; the
        # third day's valid aggregate must not be selected.
        self.store.save(self.radio(self.base+86400+180,30))
        trace=[]
        open_db=self.store._db

        @contextmanager
        def traced(path):
            with open_db(path) as connection:
                if path==self.store.root/"core.db":
                    connection.set_trace_callback(trace.append)
                yield connection

        with patch.object(self.store,"_db",traced):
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

    def test_channel_change_same_bucket_keeps_separate_history_and_exports(self):
        self.store.save(replace(self.radio(self.base + 180, 0),
                                channel=48, epoch="w1:5GHz:AP:48"))
        self.store.save(replace(self.radio(self.base + 240, None),
                                channel=48, epoch="w1:5GHz:AP:48"))
        self.store.aggregate_day("20261030", self.now)
        raw = self.view.history(self.token, self.base, self.base + 300)
        self.assertEqual([(r["channel"], r["utilization"]) for r in raw["rows"]],
                         [(44, 80), (44, 80), (44, 80), (48, 0), (48, None)])
        contexts = {r["channel"]: r["context_id"] for r in raw["rows"]}
        self.assertNotEqual(contexts[44], contexts[48])
        for resolution in ("5m", "1h"):
            with self.subTest(resolution=resolution):
                report = self.view.history(self.token, self.base, self.base + 3600, resolution)
                by_channel = {r["channel"]: r for r in report["rows"]}
                self.assertEqual(report["count"], 2)
                self.assertEqual({r["bucket"] for r in report["rows"]}, {self.base})
                self.assertEqual({c: (r["observed"], r["valid"], r["utilization_avg"],
                                      r["context_id"]) for c, r in by_channel.items()},
                                 {44: (3, 3, 80, contexts[44]), 48: (2, 1, 0, contexts[48])})
                self.assertEqual(report["coverage"]["observed_samples"], 5)
                self.assertEqual(report["coverage"]["valid_samples"], 4)
                exported = list(csv.DictReader(io.StringIO(csv_report(report).decode("utf-8-sig"))))
                self.assertEqual([(int(r["channel"]), float(r["utilization_avg"]), r["context_id"])
                                  for r in exported],
                                 [(r["channel"], r["utilization_avg"], r["context_id"])
                                  for r in report["rows"]])
                rendered = html_report(report).decode("utf-8")
                for token in contexts.values():
                    self.assertIn(f"<td>{token}</td>", rendered)
                self.assertNotIn("w1:5GHz:AP:", rendered)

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
