import threading
import unittest
from unittest.mock import patch

from awqm.offline_analysis_package import PackageError, decode_package, encode_package
from awqm.offline_analysis_workspace import OfflineAnalysisWorkspace, WorkspaceChanged
from test_offline_analysis_package import START, sample


class OfflineWorkspaceTest(unittest.TestCase):
    def package(self, title="Original", password=None):
        manifest, sections=sample()
        sections["wlc"][0]["name"]=title
        manifest["items"].update({
            "ap_availability":{"unit":"row","status":"measured"},
            "ap_incidents":{"unit":"incident","status":"measured"},
            "radio":{"unit":"radio","status":"not_collected"},
            "client_totals":{"unit":"count","status":"measured"},
        })
        sections["ap_availability"]=[
            {"at":START,"wlc_id":"wlc-1","ap_id":"ap-1","name":"같은 이름","state":"offline"},
            {"at":"2026-01-01T01:00:00+09:00","wlc_id":"wlc-2","ap_id":"ap-2","name":"같은 이름","state":"offline"},
        ]
        sections["client_totals"]=[]
        sections["ap_incidents"]=[{"at":"2025-12-31T23:59:00+09:00","ended_at":"2026-01-01T00:06:00+09:00",
                                   "ap_id":"ap-1","event_id":"fixture-event"}]
        return encode_package(manifest,sections,encrypt=password is not None,password=password)

    def test_exact_file_scope_paging_missing_distinct_from_measured_zero(self):
        w=OfflineAnalysisWorkspace()
        report=w.open(self.package())
        token=report["generation"]
        self.assertEqual((report["mode"],report["wlc_count"],report["ap_count"]),("offline",2,2))
        result=w.section(token,"ap_availability",query="같은 이름",limit=1)
        self.assertEqual(result["rows"][0]["ap_id"],"ap-1")
        self.assertTrue(result["has_next"])
        next_=w.section(token,"ap_availability",offset=1,limit=1)
        self.assertEqual(next_["rows"][0]["ap_id"],"ap-2")
        self.assertEqual(w.section(token,"ap_availability",start="2025-12-31T16:00:00+00:00",
                                   filters={"wlc_id":"wlc-2"})["total"],1)
        self.assertEqual(w.section(token,"ap_incidents",start=START)["total"],1)
        self.assertEqual(w.section(token,"ap_incidents",start="2026-01-01T00:06:00+09:00")["total"],0)
        self.assertIsNone(w.section(token,"radio")["total"])
        self.assertEqual(w.section(token,"client_totals")["total"],0)
        self.assertNotIn("192.0.2.1", str(w.section(token,"wlc")))
        result["rows"][0]["ap_id"]="mutated consumer"
        report["manifest"]["items"].clear()
        self.assertEqual(w.section(token,"ap_availability")["rows"][0]["ap_id"],"ap-1")
        self.assertIn("wlc",w.summary(token)["manifest"]["items"])

    def test_failed_open_preserves_old_package_and_closed_id_rejected(self):
        w=OfflineAnalysisWorkspace()
        before=w.open(self.package())["generation"]
        for data,password in ((b"bad",None),(self.package(password="fixture-only"),"wrong")):
            with self.assertRaises(PackageError):
                w.open(data,password=password)
            self.assertEqual(w.section(before,"wlc")["rows"][0]["name"],"Original")
        latest=w.open(self.package("Replacement"))["generation"]
        with self.assertRaises(WorkspaceChanged):
            w.section(before,"wlc")
        self.assertEqual(w.section(latest,"wlc")["rows"][0]["name"],"Replacement")
        w.close()
        with self.assertRaises(WorkspaceChanged):
            w.summary(latest)

    def test_rejected_filter_and_page_values(self):
        w=OfflineAnalysisWorkspace()
        g=w.open(self.package())["generation"]
        for options in ({"limit":True},{"limit":201},{"offset":-1},{"query":"bad\n"},
                        {"filters":{"password":"fixture"}},{"end":"not a time"}):
            with self.subTest(options=options),self.assertRaises(PackageError):
                w.section(g,"wlc",**options)

    def test_replacement_discards_late_success(self):
        w=OfflineAnalysisWorkspace()
        first,second=self.package(),self.package("Newest")
        started,release=threading.Event(),threading.Event()
        late=[]
        def hold(data,**kwargs):
            if data==first:
                started.set()
                if not release.wait(4):
                    raise RuntimeError("test writer never released")
            return decode_package(data,**kwargs)
        def old():
            try:
                w.open(first)
            except WorkspaceChanged:
                late.append(True)
        with patch("awqm.offline_analysis_workspace.decode_package",side_effect=hold):
            thread=threading.Thread(target=old)
            thread.start()
            try:
                self.assertTrue(started.wait(2))
                current=w.open(second)["generation"]
            finally:
                release.set()
                thread.join(4)
        self.assertEqual(late,[True])
        self.assertEqual(w.section(current,"wlc")["rows"][0]["name"],"Newest")


    def test_raw_comparison_scopes_radio_channel_and_missing_evidence(self):
        from awqm.offline_analysis_package import RAW_RADIO_UNIT
        def at(minute):
            return f"2026-01-01T00:{minute:02d}:00+09:00"
        m,s=sample()
        m["items"]["radio"]={"unit":RAW_RADIO_UNIT,"status":"partial_raw"}
        point=dict(wlc_id="wlc-1",ap_id="ap-1",radio="radio-0",band="5GHz",channel=44)
        s["radio"]=[
            dict(point,at=at(0),utilization=0),dict(point,at=at(1),utilization=None),
            dict(point,at=at(2),utilization=20),dict(point,at=at(3),utilization=40),
            dict(point,at=at(3),utilization=90,channel=52),
            dict(point,at=at(3),utilization=95,wlc_id="foreign"),
            dict(point,at=at(4),utilization=100)]
        w=OfflineAnalysisWorkspace()
        opened=w.open(encode_package(m,s,password="합성"),password="합성")
        generation=opened["generation"]
        target=opened["comparison"]["targets"].index(point)
        compare=lambda *args:w.compare_radio(generation,target,*args)
        result=compare(at(0),at(2),at(2),at(4))
        self.assertEqual((result["before"]["observed"],result["before"]["valid"],result["before"]["average"]),(2,1,0))
        self.assertEqual((result["after"]["observed"],result["after"]["valid"],result["after"]["average"]),(2,2,30))
        self.assertEqual(result["average_difference_pp"],30)
        self.assertEqual(result["source_status"],"partial_raw")
        with patch("awqm.offline_analysis_workspace._COMPARISON_MAX_ROWS",1):
            with self.assertRaisesRegex(PackageError,"2500"):
                compare(at(0),at(2),at(2),at(4))
        sparse=compare(at(0),at(2),at(8),at(10))
        self.assertEqual(sparse["after"]["observed"],0)
        self.assertIsNone(sparse["after"]["average"])
        self.assertIsNone(sparse["average_difference_pp"])
        for bounds in ((at(0),at(2),at(1),at(3)),(at(0),at(2),at(2),at(3)),
                       ("2025-12-31T23:59:00+09:00",at(1),at(2),at(4))):
            with self.assertRaises(PackageError):
                compare(*bounds)
        s["radio"].append(dict(point,at=at(3),utilization=100))
        fresh=w.open(encode_package(m,s,encrypt=False))["generation"]
        with self.assertRaisesRegex(PackageError,"Duplicate raw observation"):
            w.compare_radio(fresh,target,at(0),at(2),at(2),at(4))
        with self.assertRaises(WorkspaceChanged):
            compare(at(0),at(2),at(2),at(4))


if __name__=="__main__":
    unittest.main()
