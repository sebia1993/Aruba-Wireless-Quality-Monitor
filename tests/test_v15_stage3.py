"""Stage 3 verification tests: UI-003~005, UI-009, UI-016, UI-018, UI-019, Service /api/v15/*, live HourlyRF hook."""
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
import re
import tempfile
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from awqm.ap_area_store import APAreaStore
from awqm.collection_policy import CollectionPolicy
from awqm.hourly_rf_store import HourlyRFStore
from awqm.incident_comparison import (
    compare_incident_windows,
    export_comparison_html,
    export_comparison_xlsx,
    resolve_reference_time,
)
from awqm.model import Radio
from awqm.rf_quality_policy import DEFAULT_RF_POLICY
from awqm.storage import Store
from awqm.v15_api import V15Services

KST = timezone(timedelta(hours=9))
REPO_ROOT = Path(__file__).resolve().parent.parent


def _kst(y, m, d, hh, mm, ss=0) -> int:
    return int(datetime(y, m, d, hh, mm, ss, tzinfo=KST).timestamp())


class TestIncidentComparisonUI018(unittest.TestCase):
    """T-018 exact math, boundary, 5m snap, <4 sample guidance, FIX-01 NF, zone equal weight, XLSX/HTML parity."""

    def test_exact_spec_example_14_10_10m_and_exports_parity(self):
        # Plan §15D.2: T = 14:10 KST (weekday business hours 60s), W = 10m (600s)
        # Before [14:00, 14:10): util 28%, interf 4%, clients 21, NF -96 dBm
        # After  [14:10, 14:20): util 89%, interf 31%, clients 38, NF -85 dBm
        # Exact T=14:10:00 sample MUST belong ONCE to after, never before.
        t_anchor = _kst(2026, 12, 14, 14, 10, 0)
        samples = []
        for idx in range(10):
            samples.append({
                "physical_ap_id": "siteA:aa:bb:cc:dd:ee:01",
                "radio_id": "r1",
                "ap_name": "B1-AP01",
                "owner_wlc_id": "wlc1",
                "band": "5GHz",
                "observed_at": t_anchor - 600 + idx * 60,
                "utilization": 28.0,
                "interference": 4.0,
                "clients": 21,
                "noise": -96.0,
            })
        for idx in range(10):
            samples.append({
                "physical_ap_id": "siteA:aa:bb:cc:dd:ee:01",
                "radio_id": "r1",
                "ap_name": "B1-AP01",
                "owner_wlc_id": "wlc1",
                "band": "5GHz",
                "observed_at": t_anchor + idx * 60,  # idx=0 is exact T!
                "utilization": 89.0,
                "interference": 31.0,
                "clients": 38,
                "noise": -85.0,
            })

        res = compare_incident_windows(
            scope="ap",
            band="5GHz",
            width_seconds=600,
            actual_report_at=t_anchor,
            first_valid_anomaly_at=t_anchor - 60,
            auto_candidate_at=t_anchor - 30,
            physical_ap_id="siteA:aa:bb:cc:dd:ee:01",
            target_label="B1-AP01",
            raw_samples=samples,
            now=t_anchor + 700,
        )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["reference"]["source"], "actual_report")
        self.assertIn("단정하지 않습니다", res["reference"]["disclaimer"])
        self.assertEqual(res["nearest_sample"]["observed_at"], t_anchor)
        self.assertEqual(res["nearest_sample"]["offset_seconds"], 0)

        m = res["metrics"]
        self.assertEqual(m["utilization"]["before"]["mean"], 28)
        self.assertEqual(m["utilization"]["after"]["mean"], 89)
        self.assertEqual(m["utilization"]["delta"], 61)
        self.assertEqual(m["utilization"]["delta_text"], "+61%p")
        self.assertEqual(m["utilization"]["before"]["valid_count"], 10)
        self.assertEqual(m["utilization"]["after"]["valid_count"], 10)

        self.assertEqual(m["interference"]["before"]["mean"], 4)
        self.assertEqual(m["interference"]["after"]["mean"], 31)
        self.assertEqual(m["interference"]["delta"], 27)
        self.assertEqual(m["interference"]["delta_text"], "+27%p")

        self.assertEqual(m["clients"]["before"]["mean"], 21)
        self.assertEqual(m["clients"]["after"]["mean"], 38)
        self.assertEqual(m["clients"]["delta"], 17)
        self.assertEqual(m["clients"]["delta_text"], "+17대")

        self.assertEqual(m["noise"]["before"]["mean"], -96)
        self.assertEqual(m["noise"]["after"]["mean"], -85)
        self.assertEqual(m["noise"]["delta"], 11)
        self.assertEqual(m["noise"]["delta_text"], "+11 dB")
        self.assertEqual(m["noise"]["unit"], "dBm")
        self.assertEqual(m["noise"]["delta_unit"], "dB")

        # Pure-stdlib XLSX and HTML export parity & formula safety
        xlsx_bytes = export_comparison_xlsx(res)
        with ZipFile(BytesIO(xlsx_bytes), "r") as zf:
            names = set(zf.namelist())
            self.assertIn("xl/worksheets/sheet1.xml", names)
            self.assertIn("xl/worksheets/sheet2.xml", names)
            sheet1 = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
            self.assertIn("기준 시각의 기록은 이후 구간에 포함합니다.", sheet1)
            sheet2 = zf.read("xl/worksheets/sheet2.xml").decode("utf-8")
            self.assertIn("+61%p", sheet2)
            self.assertIn("+27%p", sheet2)
            self.assertIn("+17대", sheet2)
            self.assertIn("+11 dB", sheet2)
            self.assertNotIn("<f>", sheet2)

        html_bytes = export_comparison_html(res)
        html_text = html_bytes.decode("utf-8")
        self.assertIn("기준 시각의 기록은 이후 구간에 포함합니다.", html_text)
        self.assertIn("+61%p", html_text)
        self.assertIn("+27%p", html_text)
        self.assertIn("+17대", html_text)
        self.assertIn("+11 dB", html_text)
        self.assertIn("실제 신고 시각", html_text)
        self.assertIn(DEFAULT_RF_POLICY.policy_version, html_text)
        self.assertNotIn("<script", html_text.lower())

    def test_reference_time_priority_order(self):
        r1 = resolve_reference_time(actual_report_at=100, first_valid_anomaly_at=90, auto_candidate_at=80, manual_kst_at=70)
        self.assertEqual(r1["source"], "actual_report")
        r2 = resolve_reference_time(first_valid_anomaly_at=90, auto_candidate_at=80, manual_kst_at=70)
        self.assertEqual(r2["source"], "first_valid_anomaly")
        r3 = resolve_reference_time(auto_candidate_at=80, manual_kst_at=70)
        self.assertEqual(r3["source"], "auto_candidate")
        r4 = resolve_reference_time(manual_kst_at=70)
        self.assertEqual(r4["source"], "manual")
        r5 = resolve_reference_time()
        self.assertTrue(r5["requires_manual_input"])

    def test_raw_expired_5m_snap_required_never_interpolates(self):
        # T = 14:12 KST (not divisible by 300s) with only 5m rollups -> snap_5m_required!
        t_unaligned = _kst(2026, 12, 14, 14, 12, 0)
        t_floor = _kst(2026, 12, 14, 14, 10, 0)
        t_ceil = _kst(2026, 12, 14, 14, 15, 0)
        rollups = [
            {"physical_ap_id": "s:01", "radio_id": "r1", "band": "5GHz", "bucket_start": t_floor - 300,
             "owner_wlc_id": "w1", "util_sum": 150.0, "util_count": 5, "util_max": 35.0,
             "interf_sum": 20.0, "interf_count": 5, "interf_max": 5.0,
             "raw_nf_sum": -475.0, "raw_nf_count": 5, "raw_nf_max": -94.0,
             "grade_nf_sum": -475.0, "grade_nf_count": 5, "grade_nf_max": -94.0,
             "clients_sum": 50.0, "clients_count": 5, "clients_max": 12},
            {"physical_ap_id": "s:01", "radio_id": "r1", "band": "5GHz", "bucket_start": t_floor,
             "owner_wlc_id": "w1", "util_sum": 400.0, "util_count": 5, "util_max": 85.0,
             "interf_sum": 100.0, "interf_count": 5, "interf_max": 25.0,
             "raw_nf_sum": -430.0, "raw_nf_count": 5, "raw_nf_max": -85.0,
             "grade_nf_sum": -430.0, "grade_nf_count": 5, "grade_nf_max": -85.0,
             "clients_sum": 100.0, "clients_count": 5, "clients_max": 22},
        ]
        res = compare_incident_windows(
            scope="ap", band="5GHz", width_seconds=300, t_utc=t_unaligned,
            physical_ap_id="s:01", raw_samples=[], rollup_5m_rows=rollups, now=t_ceil + 600,
        )
        self.assertEqual(res["status"], "snap_5m_required")
        self.assertIn("5분 경계 정렬 필요", res["reason"])
        snaps = [s["t_utc"] for s in res["snap_options"]]
        self.assertEqual(snaps, [t_floor, t_ceil])

        # Re-querying with snapped T = 14:10 KST succeeds cleanly from 5m buckets!
        res_ok = compare_incident_windows(
            scope="ap", band="5GHz", width_seconds=300, t_utc=t_floor,
            physical_ap_id="s:01", raw_samples=[], rollup_5m_rows=rollups, now=t_ceil + 600,
        )
        self.assertEqual(res_ok["status"], "ok")
        self.assertEqual(res_ok["data_source"], "rollup_5m")
        self.assertEqual(res_ok["metrics"]["utilization"]["before"]["mean"], 30)
        self.assertEqual(res_ok["metrics"]["utilization"]["after"]["mean"], 80)
        self.assertEqual(res_ok["metrics"]["utilization"]["delta"], 50)

    def test_off_hours_5m_insufficient_samples_preserves_observed_values(self):
        # 22:10 KST off-hours (120s cadence) with W=5m -> only 3 scheduled opportunities (<4)!
        t_off = _kst(2026, 12, 14, 22, 10, 0)
        samples = [
            {"physical_ap_id": "s:01", "radio_id": "r1", "band": "5GHz", "observed_at": t_off - 300, "utilization": 20, "interference": 2, "noise": -95, "clients": 5},
            {"physical_ap_id": "s:01", "radio_id": "r1", "band": "5GHz", "observed_at": t_off - 180, "utilization": 22, "interference": 3, "noise": -95, "clients": 6},
            {"physical_ap_id": "s:01", "radio_id": "r1", "band": "5GHz", "observed_at": t_off, "utilization": 60, "interference": 15, "noise": -88, "clients": 12},
            {"physical_ap_id": "s:01", "radio_id": "r1", "band": "5GHz", "observed_at": t_off + 120, "utilization": 64, "interference": 17, "noise": -86, "clients": 14},
        ]
        res = compare_incident_windows(
            scope="ap", band="5GHz", width_seconds=300, t_utc=t_off,
            physical_ap_id="s:01", raw_samples=samples, now=t_off + 600,
        )
        self.assertEqual(res["status"], "insufficient_samples")
        u = res["metrics"]["utilization"]
        self.assertEqual(u["status"], "insufficient_samples")
        self.assertFalse(u["comparable"])
        self.assertEqual(u["suggest_expand_widths"], [600, 1800])
        # Actual observed means preserved (NOT substituted with 0!)
        self.assertEqual(u["before"]["mean"], 21)
        self.assertEqual(u["after"]["mean"], 62)

    def test_fix01_simultaneous_zero_nf_excluded_from_delta_and_in_progress_window(self):
        t_anchor = _kst(2026, 12, 14, 14, 10, 0)
        samples = []
        for idx in range(5):
            samples.append({
                "physical_ap_id": "s:01", "radio_id": "r1", "band": "5GHz",
                "observed_at": t_anchor - 300 + idx * 60,
                "utilization": 25.0, "interference": 5.0, "noise": -95.0, "clients": 10,
            })
        # After: 4 normal (-90 dBm) + 1 simultaneous 0/0 with bogus NF -70 dBm (excluded by FIX-01!)
        for idx in range(4):
            samples.append({
                "physical_ap_id": "s:01", "radio_id": "r1", "band": "5GHz",
                "observed_at": t_anchor + idx * 60,
                "utilization": 45.0, "interference": 10.0, "noise": -90.0, "clients": 20,
            })
        samples.append({
            "physical_ap_id": "s:01", "radio_id": "r1", "band": "5GHz",
            "observed_at": t_anchor + 240,
            "utilization": 0.0, "interference": 0.0, "noise": -70.0, "clients": 0,
        })
        res = compare_incident_windows(
            scope="ap", band="5GHz", width_seconds=300, t_utc=t_anchor,
            physical_ap_id="s:01", raw_samples=samples, now=t_anchor + 400,
        )
        nf = res["metrics"]["noise"]
        self.assertEqual(nf["after_zero_zero_excluded"], 1)
        # Grading NF mean uses only the 4 valid samples (-90 dBm), NOT -70 dBm!
        self.assertEqual(nf["after"]["mean"], -90)
        self.assertEqual(nf["delta"], 5)  # -90 - (-95) = +5 dB
        self.assertEqual(nf["raw_nf_after_mean"], -86)  # (4*-90 + -70)/5 = -86 dBm

        # In-progress after window
        res_prog = compare_incident_windows(
            scope="ap", band="5GHz", width_seconds=300, t_utc=t_anchor,
            physical_ap_id="s:01", raw_samples=samples[:7], now=t_anchor + 120,
        )
        self.assertTrue(res_prog["after_window"]["in_progress"])
        self.assertEqual(res_prog["metrics"]["utilization"]["status"], "in_progress")

    def test_zone_equal_ap_weight_and_transitions_and_formula_neutralization(self):
        # Cross 17:00 KST cadence change & owner WLC change; 2 common APs + 1 added + 1 departed.
        t_anchor = _kst(2026, 12, 14, 17, 0, 0)
        samples = []
        # AP1 has 10 before samples (util 20) & 5 after samples (util 80) -> WLC change w1->w2
        for i in range(10):
            samples.append({"physical_ap_id": "s:ap1", "radio_id": "r1", "band": "5GHz", "area_id": "z1",
                            "owner_wlc_id": "w1", "observed_at": t_anchor - 600 + i * 60,
                            "utilization": 20, "interference": 5, "noise": -95, "clients": 10})
        for i in range(5):
            samples.append({"physical_ap_id": "s:ap1", "radio_id": "r1", "band": "5GHz", "area_id": "z1",
                            "owner_wlc_id": "w2", "observed_at": t_anchor + i * 120,
                            "utilization": 80, "interference": 20, "noise": -85, "clients": 30})
        # AP2 has 8 before samples (util 40) & 5 after samples (util 60) -> equal AP weight means before=(20+40)/2=30, after=(80+60)/2=70!
        for i in range(8):
            samples.append({"physical_ap_id": "s:ap2", "radio_id": "r2", "band": "5GHz", "area_id": "z1",
                            "owner_wlc_id": "w1", "observed_at": t_anchor - 600 + i * 60,
                            "utilization": 40, "interference": 5, "noise": -95, "clients": 20})
        for i in range(5):
            samples.append({"physical_ap_id": "s:ap2", "radio_id": "r2", "band": "5GHz", "area_id": "z1",
                            "owner_wlc_id": "w1", "observed_at": t_anchor + i * 120,
                            "utilization": 60, "interference": 10, "noise": -90, "clients": 20})
        # AP3 only in before (departed), AP4 only in after (added)
        samples.append({"physical_ap_id": "s:ap3", "radio_id": "r3", "band": "5GHz", "area_id": "z1",
                        "owner_wlc_id": "w1", "observed_at": t_anchor - 60, "utilization": 99, "interference": 99, "noise": -60, "clients": 99})
        samples.append({"physical_ap_id": "s:ap4", "radio_id": "r4", "band": "5GHz", "area_id": "z1",
                        "owner_wlc_id": "w1", "observed_at": t_anchor + 60, "utilization": 99, "interference": 99, "noise": -60, "clients": 99})

        res = compare_incident_windows(
            scope="zone", band="5GHz", width_seconds=600, t_utc=t_anchor,
            area_id="z1", area_label="=EVIL_ZONE()", raw_samples=samples, now=t_anchor + 700,
        )
        self.assertEqual(res["ap_counts"]["common"], 2)
        self.assertEqual(res["ap_counts"]["added"], 1)
        self.assertEqual(res["ap_counts"]["departed"], 1)
        # Equal AP weight: (20+40)/2 = 30 -> (80+60)/2 = 70 => delta +40%p (NOT skewed by AP1's 10 vs AP2's 8 samples or AP3/AP4)
        self.assertEqual(res["metrics"]["utilization"]["before"]["mean"], 30)
        self.assertEqual(res["metrics"]["utilization"]["after"]["mean"], 70)
        self.assertEqual(res["metrics"]["utilization"]["delta"], 40)
        kinds = {tr["kind"] for tr in res["transitions"]}
        self.assertIn("cadence_change", kinds)
        self.assertIn("owner_change", kinds)

        # Formula injection neutralized in XLSX
        xlsx_bytes = export_comparison_xlsx(res)
        with ZipFile(BytesIO(xlsx_bytes), "r") as zf:
            sheet1 = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
            self.assertIn("'=EVIL_ZONE()", sheet1)


class TestLiveHookAndStaticInvariantsStage3(unittest.TestCase):
    """Verify Store.on_radio_recovered -> HourlyRFStore, V15Services raw comparison, and UI-003~019 static invariants."""

    def test_store_recovery_hook_populates_hourly_rf_and_comparison(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            t_anchor = _kst(2026, 12, 14, 14, 10, 0)
            store = Store(data_dir)
            svc = V15Services(root, data_dir, owner="desktop", clock=lambda: t_anchor + 600)
            store.on_radio_recovered = lambda samples: svc.ingest_radios(samples)
            try:
                radios = []
                for idx in range(5):
                    radios.append(Radio(
                        radio_id="r-1", ap_id="siteA:aa:bb:cc:dd:ee:01", ap_name="B1-AP01",
                        controller="wlc1", band="5GHz", channel=36,
                        observed_at=t_anchor - 300 + idx * 60,
                        utilization=20.0, interference=3.0, noise=-95.0, clients=10,
                        source="aos8-cli-unvalidated",
                    ))
                    radios.append(Radio(
                        radio_id="r-1", ap_id="siteA:aa:bb:cc:dd:ee:01", ap_name="B1-AP01",
                        controller="wlc1", band="5GHz", channel=36,
                        observed_at=t_anchor + idx * 60,
                        utilization=80.0, interference=23.0, noise=-85.0, clients=30,
                        source="aos8-cli-unvalidated",
                    ))
                store.save_batch(radios)

                # HourlyRFStore was automatically populated by Store.recover()!
                hourly = svc.query_hourly_rf({"day_start": t_anchor, "band": "5GHz"})
                h14 = hourly["hours"][14]
                self.assertGreater(h14["zone"]["N"], 0)

                # V15Services.query_comparison reads directly from radio_YYYYMMDD.db with 0 SSH!
                svc.clock = lambda: t_anchor + 600
                comp = svc.query_comparison({
                    "scope": "ap", "band": "5GHz", "width": "300",
                    "t_utc": str(t_anchor), "physical_ap_id": "siteA:aa:bb:cc:dd:ee:01",
                })
                self.assertEqual(comp["status"], "ok")
                self.assertEqual(comp["metrics"]["utilization"]["delta"], 60)
                self.assertEqual(comp["metrics"]["noise"]["delta"], 10)
            finally:
                svc.close()
                store.close()

    def test_frontend_invariants_and_stage3_removals(self):
        static_dir = REPO_ROOT / "awqm" / "static"
        # 1. Zero innerHTML anywhere in awqm/static/*.js
        for js in static_dir.glob("*.js"):
            txt = js.read_text(encoding="utf-8")
            self.assertNotIn("innerHTML", txt, f"innerHTML found in {js.name}")
            self.assertNotRegex(txt, r"https?://(?:cdn|unpkg|jsdelivr|cdnjs|fonts\.googleapis)", f"CDN found in {js.name}")

        # 2. Zero legacy 09:00~18:00 strings in awqm/static/
        for f in static_dir.iterdir():
            if f.suffix in (".js", ".html", ".css"):
                txt = f.read_text(encoding="utf-8")
                self.assertNotIn("09:00~18:00", txt, f"Legacy 09:00~18:00 string left in {f.name}")

        # 3. WEB_ASSETS exact match with awqm/static/
        from tools.windows_runtime import WEB_ASSETS
        actual_static = {p.name for p in static_dir.iterdir() if p.is_file()}
        self.assertEqual(actual_static, WEB_ASSETS)

        # 4. UI-003~005 removed panels in unified.js
        unified_js = (static_dir / "unified.js").read_text(encoding="utf-8")
        self.assertNotIn("function overviewApPreview(", unified_js)
        self.assertNotIn('optional.id="overview-optional-details"', unified_js)
        self.assertNotIn('panel("RF 품질 추세")', unified_js)
        self.assertNotIn("Radio 관측 및 검증 상태 상세 보기", unified_js)
        self.assertNotIn("단말 집계 상태 상세 보기", unified_js)

        # 5. UI-009 AP and incident navigation in diagnostic.html
        diag_html = (static_dir / "diagnostic.html").read_text(encoding="utf-8")
        self.assertNotIn('id="quality-ap"', diag_html)
        self.assertIn('data-view="observations"', diag_html)
        self.assertNotIn('id="quality-client"', diag_html)
        self.assertNotIn('id="quality-incidents"', diag_html)
        self.assertNotIn('actions.openCurrentIncidents(false)', unified_js)
        self.assertIn('actions.openReviewAps', unified_js)
        self.assertNotIn('id="quality-observations"', diag_html)
        self.assertIn('/v15-panels.js', diag_html)

        # 6. UI-016 compact openWlcDetail has exact 4 shortcuts and no duplicate Radio button
        diag_js = (static_dir / "diagnostic.js").read_text(encoding="utf-8")
        self.assertIn('clientMode.id="ap-client-mode"', diag_js)
        m = re.search(r"function openWlcDetail\(.*?\n\}\n", diag_js, re.S)
        self.assertIsNotNone(m)
        wlc_body = m.group(0)
        self.assertIn('dataset.wlcShortcut="ap"', wlc_body)
        self.assertIn('dataset.wlcShortcut="client"', wlc_body)
        self.assertIn('dataset.wlcShortcut="diagnostics"', wlc_body)
        self.assertIn('dataset.wlcShortcut="cli"', wlc_body)
        self.assertNotIn("Radio 보기", wlc_body)
        self.assertNotIn("wlcMemoryPanel(", wlc_body)
        self.assertNotIn("wlcSlowLinkPanel(", wlc_body)


if __name__ == "__main__":
    unittest.main()
