"""Stage 2 v1.5 verification tests: UI-006, UI-007, UI-008, UI-015/FIX-01, UI-019/V141-06, V141-04/05."""
from datetime import datetime
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import zipfile

from awqm.ap_area_store import (
    APAreaStore,
    UNCONFIRMED_AREA_ID,
    parse_csv_rows,
    parse_xlsx_rows,
    sanitize_excel_cell,
)
from awqm.collection_policy import CollectionPolicy, KST
from awqm.controller_maintenance import (
    ControllerMaintenance,
    PersistentMaintenanceStore,
    format_maintenance_remaining_ko,
)
from awqm.hourly_rf_store import HourlyRFStore
from awqm.radio_attention import evaluate_radio_observation_attention, summarize_radio_attention
from awqm.rf_quality_policy import (
    DEFAULT_RF_POLICY,
    RFQualityPolicy,
    evaluate_ap_hourly_grade,
    evaluate_zone_hourly_grade,
    is_simultaneous_zero_nf_danger,
    load_rf_quality_policy,
    save_rf_quality_policy,
)
from awqm.v15_api import V15Services


def _kst_ts(y, m, d, hh, mm=0, ss=0):
    return int(datetime(y, m, d, hh, mm, ss, tzinfo=KST).timestamp())


def _build_minimal_xlsx(rows: list[list[str]]) -> bytes:
    """Build a valid pure-stdlib .xlsx archive for testing parse_xlsx_rows()."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        row_xml = []
        for r_idx, row in enumerate(rows, start=1):
            cells = []
            for c_idx, val in enumerate(row, start=1):
                col = chr(ord("A") + c_idx - 1)
                if isinstance(val, str) and val.startswith("="):
                    cells.append(f'<c r="{col}{r_idx}"><f>{val[1:]}</f><v>0</v></c>')
                else:
                    esc = (
                        str(val)
                        .replace("&", "&amp;")
                        .replace("<", "&lt;")
                        .replace(">", "&gt;")
                    )
                    cells.append(f'<c r="{col}{r_idx}" t="inlineStr"><is><t>{esc}</t></is></c>')
            row_xml.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
        sheet_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<sheetData>{"".join(row_xml)}</sheetData></worksheet>'
        )
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


class Stage2Fix01AndUi015Tests(unittest.TestCase):
    def test_t015_all_single_sample_matrix_cases(self):
        # Exact 8-case table from v1.5 §15A.2
        cases = [
            (0, 0, -95, "normal_reference", False),
            (0, 0, -85, "watch", True),
            (0, 0, -75, "measurement_check_needed", False),
            (0, 0, 0, "measurement_check_needed", False),
            (0, 0, None, "incomplete", False),
            (85, 0, -95, "danger", True),
            (0, 35, -95, "danger", True),
            (0.1, 0, -75, "danger", True),
            (None, 0, -75, "danger", True),
        ]
        for u, i, n, expected_status, expected_cand in cases:
            with self.subTest(u=u, i=i, n=n):
                ev = evaluate_radio_observation_attention(
                    {"utilization": u, "interference": i, "noise": n, "observed_at": 1000},
                    eligible=True,
                )
                self.assertEqual(ev["status"], expected_status)
                self.assertEqual(ev["candidate"], expected_cand)
                if expected_status == "measurement_check_needed":
                    self.assertTrue(ev["measurement_check_needed"])
                    self.assertEqual(ev["reason"], "simultaneous_zero_nf_danger")
                    self.assertTrue(len(ev["excluded_triggers"]) == 1)

    def test_t015_mixed_hour_exact_math_48_47_and_60_and_streak_break(self):
        # A = (0%, 0%, 0 dBm), B = (25%, 5%, -95 dBm), 60 samples in 1 hour
        day = _kst_ts(2026, 12, 14, 0, 0)
        hr9 = day + 9 * 3600

        for label, a_count, expected_grade, expected_mcheck in (
            ("12A+48B", 12, "normal_reference", False),
            ("13A+47B", 13, "held", True),
            ("60A", 60, "held", True),
        ):
            with self.subTest(case=label), TemporaryDirectory() as tmp:
                store = HourlyRFStore(Path(tmp), clock=lambda: hr9 + 3600)
                samples = []
                for idx in range(60):
                    is_a = idx < a_count
                    samples.append({
                        "site": "campus",
                        "physical_ap_id": "campus:02:00:00:00:00:01",
                        "radio_id": "campus:02:00:00:00:00:01:0",
                        "band": "5GHz",
                        "observed_at": hr9 + idx * 60,
                        "ap_name": "AP-3F-01",
                        "owner_wlc_id": "WLC-1",
                        "area_id": "area-3f",
                        "area_label": "3F",
                        "utilization": 0 if is_a else 25,
                        "interference": 0 if is_a else 5,
                        "noise": 0 if is_a else -95,
                        "clients": 10,
                    })
                res = store.ingest_samples(samples, now=hr9 + 3600)
                self.assertEqual(res["accepted"], 60)
                # Duplicate ingestion must be ignored
                dup = store.ingest_samples(samples[:5], now=hr9 + 3600)
                self.assertEqual(dup["duplicates"], 5)

                q = store.query_day_24h(day, band="5GHz", now=hr9 + 3600)
                h9 = q["hours"][9]
                z = h9["zone"]
                if expected_grade == "normal_reference":
                    self.assertEqual(z["grade"], "normal_reference")
                    self.assertEqual(z["V"], 1)
                    self.assertAlmostEqual(z["reference_averages"]["util_mean"], 20.0, places=2)
                    self.assertAlmostEqual(z["reference_averages"]["interf_mean"], 4.0, places=2)
                    self.assertAlmostEqual(z["reference_averages"]["raw_nf_mean"], -76.0, places=2)
                    self.assertAlmostEqual(z["reference_averages"]["grade_nf_mean"], -95.0, places=2)
                else:
                    self.assertEqual(z["grade"], "held")
                    self.assertEqual(z["V"], 0)
                    self.assertEqual(z["measurement_check_count"], 1 if expected_mcheck else 0)
                store.close()

        # Verify A inserted between valid risk samples splits the sustained streak (FIX-01 #4)
        with TemporaryDirectory() as tmp:
            store = HourlyRFStore(Path(tmp), clock=lambda: hr9 + 3600)
            seq = [
                (0, 85, 10, -92),   # risk 1
                (60, 85, 10, -92),  # risk 2
                (120, 0, 0, 0),     # A: simultaneous 0% NF danger -> breaks streak!
                (180, 85, 10, -92), # risk 3 (new episode, streak=1)
                (240, 85, 10, -92), # risk 4 (streak=2)
            ]
            store.ingest_samples([
                {
                    "site": "campus", "physical_ap_id": "campus:02:00:00:00:00:02",
                    "radio_id": "campus:02:00:00:00:00:02:0", "band": "5GHz",
                    "observed_at": hr9 + off, "ap_name": "AP-3F-02", "owner_wlc_id": "WLC-1",
                    "utilization": u, "interference": i, "noise": n,
                }
                for off, u, i, n in seq
            ], now=hr9 + 3600)
            hm = store.query_ap_24h_heatmap(day, band="5GHz", now=hr9 + 3600)
            ev = hm["aps"][0]["hours"][9]["eval"]
            self.assertTrue(ev["transient_risk"])
            self.assertFalse(ev["sustained_risk"])  # Broken by A so never reached 3 consecutive!
            self.assertEqual(ev["risk_sample_count"], 4)
            store.close()

    def test_t015_summarize_radio_attention_excludes_simultaneous_zero_without_hiding_other_danger(self):
        r1 = {"id": "r1", "ap_name": "AP-1", "band": "5GHz", "channel": 36, "controller": "WLC-1",
              "observed_at": 1000, "utilization": 0, "interference": 0, "noise": -75}
        r2 = {"id": "r2", "ap_name": "AP-2", "band": "5GHz", "channel": 40, "controller": "WLC-1",
              "observed_at": 1000, "utilization": 85, "interference": 5, "noise": -92}
        e1 = evaluate_radio_observation_attention(r1, eligible=True)
        e2 = evaluate_radio_observation_attention(r2, eligible=True)
        cls = {"attestation_status": "aos8_observed", "observation_status": "observed", "display_fresh": True}

        only_zero = summarize_radio_attention([(r1, cls, e1)], available=True)
        self.assertEqual(only_zero["observation_candidates"]["status"], "measurement_check_needed")
        self.assertEqual(only_zero["observation_candidates"]["danger_count"], 0)
        self.assertEqual(only_zero["observation_candidates"]["measurement_check_needed_count"], 1)

        mixed = summarize_radio_attention([(r1, cls, e1), (r2, cls, e2)], available=True)
        self.assertEqual(mixed["observation_candidates"]["danger_count"], 1)
        self.assertEqual(mixed["observation_candidates"]["measurement_check_needed_count"], 1)
        self.assertEqual([i["id"] for i in mixed["observation_candidates"]["items"]], ["r2"])


class Stage2ZoneGradeAndMaintenanceTests(unittest.TestCase):
    def test_t008_exact_zone_boundaries_and_opportunity_maintenance_exclusion(self):
        # 10 APs: 1 danger (10.0%) -> danger; 100 APs: 5 danger (5.0%) -> watch; 20 watch (20.0%) -> watch
        def mk_ap(grade):
            return {"grade": grade, "worst_radio": {"util_mean": 30.0}, "transient_risk": grade == "danger", "sustained_risk": False}

        z_danger = evaluate_zone_hourly_grade([mk_ap("danger")] + [mk_ap("normal_reference")] * 9)
        self.assertEqual(z_danger["grade"], "danger")
        self.assertAlmostEqual(z_danger["danger_pct"], 10.0)

        z_watch_d = evaluate_zone_hourly_grade([mk_ap("danger")] * 5 + [mk_ap("normal_reference")] * 95)
        self.assertEqual(z_watch_d["grade"], "watch")

        z_watch_comb = evaluate_zone_hourly_grade([mk_ap("watch")] * 20 + [mk_ap("normal_reference")] * 80)
        self.assertEqual(z_watch_comb["grade"], "watch")

        # 70 valid / 100 total (70% < 80%) -> held while still exposing D=10
        z_held = evaluate_zone_hourly_grade([mk_ap("danger")] * 10 + [mk_ap("normal_reference")] * 60 + [mk_ap("held")] * 30)
        self.assertEqual(z_held["grade"], "held")
        self.assertEqual(z_held["D"], 10)
        self.assertEqual(z_held["V"], 70)

        # V141-06: full-hour planned-maintenance AP excluded from N & V so remaining 8 normal APs stay 100% valid
        z_maint = evaluate_zone_hourly_grade([mk_ap("normal_reference")] * 8 + [mk_ap("maintenance_excluded")] * 4)
        self.assertEqual(z_maint["grade"], "normal_reference")
        self.assertEqual(z_maint["N"], 8)
        self.assertEqual(z_maint["V"], 8)
        self.assertEqual(z_maint["maintenance_excluded_aps"], 4)

        # Policy validation rejects watch >= danger
        with self.assertRaises(ValueError):
            RFQualityPolicy(util_watch=80, util_danger=75)
        with self.assertRaises(ValueError):
            RFQualityPolicy(zone_watch_pct=15, zone_danger_pct=10)

        # Policy persistence & version history
        with TemporaryDirectory() as tmp:
            p1 = save_rf_quality_policy(tmp, RFQualityPolicy(util_watch=55, util_danger=80), actor="admin", now=1000)
            p2 = save_rf_quality_policy(tmp, RFQualityPolicy(util_watch=50, util_danger=75), actor="admin", now=2000)
            loaded = load_rf_quality_policy(tmp)
            self.assertEqual(loaded.policy_version, p2.policy_version)
            self.assertEqual(len(loaded.history), 1)
            self.assertEqual(loaded.history[0]["policy_version"], p1.policy_version)

    def test_t019_persistent_planned_maintenance_restart_auto_expire_and_corrupt_unavailable(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            wall = [1_700_000_000]
            mono = [100.0]
            store = PersistentMaintenanceStore(root)

            m1 = ControllerMaintenance(persist_store=store, wlc_id="WLC-1", wall=lambda: wall[0], mono=lambda: mono[0])
            receipt = m1.set_with_undo("1h", mono[0], "op1")
            self.assertIsNotNone(receipt)
            self.assertEqual(m1.status_at(mono[0])["state"], "active")
            self.assertIn("1시간 남음", m1.status_at(mono[0])["label"])

            # Simulate restart 35 minutes later -> remaining ~25 minutes, undo receipt NOT reusable!
            wall[0] += 35 * 60
            mono[0] = 5.0
            m2 = ControllerMaintenance(persist_store=store, wlc_id="WLC-1", wall=lambda: wall[0], mono=lambda: mono[0])
            st = m2.status_at(mono[0])
            self.assertEqual(st["state"], "active")
            self.assertEqual(st["remaining_seconds"], 25 * 60)
            self.assertEqual(st["label"], "계획 점검 · 25분 남음")
            self.assertFalse(m2.undo(receipt, mono[0], "op1"))

            # < 60s remaining displays '1분 미만'
            self.assertEqual(format_maintenance_remaining_ko(42), "1분 미만")

            # Past deadline on restart auto-expires to normal
            wall[0] += 30 * 60
            m3 = ControllerMaintenance(persist_store=store, wlc_id="WLC-1", wall=lambda: wall[0], mono=lambda: mono[0])
            self.assertEqual(m3.status_at(mono[0])["state"], "normal")

            # Corrupted file surfaces 'unavailable' (never silently normal)
            store.path.write_text("{broken json", encoding="utf8")
            m4 = ControllerMaintenance(persist_store=store, wlc_id="WLC-1", wall=lambda: wall[0], mono=lambda: mono[0])
            self.assertEqual(m4.status_at(mono[0])["state"], "unavailable")
            self.assertEqual(m4.status_at(mono[0])["label"], "점검 상태 확인 불가")


class Stage2AreaStoreAndV15ApiTests(unittest.TestCase):
    def test_t007_area_priority_versioned_history_bulk_xlsx_and_formula_safety(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = [1_700_000_000]
            store = APAreaStore(root, clock=lambda: now[0])
            known = {
                "campus:02:00:00:00:00:01": {"wired_mac": "02:00:00:00:00:01", "ap_name": "AP-3F-01", "site": "campus"},
                "campus:02:00:00:00:00:02": {"wired_mac": "02:00:00:00:00:02", "ap_name": "AP-3F-02", "site": "campus"},
                "campus:02:00:00:00:00:03": {"wired_mac": "02:00:00:00:00:03", "ap_name": "UNMATCHED-X", "site": "campus"},
            }

            # Auto prefix fallback & unconfirmed fallback
            self.assertEqual(store.resolve("campus:02:00:00:00:00:01", ap_name="AP-3F-01")["source"], "auto_prefix")
            self.assertEqual(store.resolve("campus:02:00:00:00:00:03", ap_name="UNMATCHED-X")["area_id"], UNCONFIRMED_AREA_ID)

            # Manual assignment at t=1_700_000_000
            store.set_assignment(
                physical_ap_id="campus:02:00:00:00:00:01",
                site="campus", building="본관", floor="3F", zone="동관",
                source="manual", actor="admin", wired_mac="02:00:00:00:00:01", ap_name="AP-3F-01",
            )
            # Reassign at t + 3600
            now[0] += 3600
            store.set_assignment(
                physical_ap_id="campus:02:00:00:00:00:01",
                site="campus", building="신관", floor="5F", zone="회의실",
                source="manual", actor="admin", wired_mac="02:00:00:00:00:01", ap_name="AP-3F-01",
            )
            # Historical lookup uses contemporaneous mapping; earlier-than-first marks reclassified_by_current_area
            hist_old = store.resolve("campus:02:00:00:00:00:01", at_utc=1_700_000_100)
            self.assertEqual(hist_old["label"], "본관 · 3F · 동관")
            self.assertFalse(hist_old["reclassified_by_current_area"])
            hist_before = store.resolve("campus:02:00:00:00:00:01", at_utc=1_699_000_000)
            self.assertTrue(hist_before["reclassified_by_current_area"])

            # Excel (.xlsx) bulk import preview: valid, conflict (manual preserved in merge), duplicate, unregistered, formula error
            xlsx_bytes = _build_minimal_xlsx([
                ["wired_mac", "ap_name", "site", "building", "floor", "zone"],
                ["02:00:00:00:00:02", "AP-3F-02", "campus", "본관", "3F", "서관"],         # valid
                ["02:00:00:00:00:02", "AP-3F-02", "campus", "본관", "3F", "중복"],         # duplicate
                ["02:00:00:00:00:01", "AP-3F-01", "campus", "본관", "1F", "충돌"],         # conflict (manual)
                ["02:00:00:00:00:99", "AP-9F-99", "campus", "별관", "9F", "미등록"],       # unregistered
                ["02:00:00:00:00:03", "UNMATCHED-X", "campus", "=CMD|calc", "1F", "오류"], # formula error
            ])
            parsed = parse_xlsx_rows(xlsx_bytes)
            preview = store.preview_bulk_import(parsed, known_aps=known, mode="merge")
            self.assertEqual(preview["counts"]["valid"], 1)
            self.assertEqual(preview["counts"]["duplicate"], 1)
            self.assertEqual(preview["counts"]["conflict"], 1)
            self.assertEqual(preview["counts"]["unregistered"], 1)
            self.assertEqual(preview["counts"]["error"], 1)

            applied = store.apply_bulk_import(preview, actor="admin")
            self.assertEqual(applied["applied"], 1)
            self.assertEqual(store.resolve("campus:02:00:00:00:00:02")["label"], "본관 · 3F · 서관")
            # Formula injection neutralization on export
            self.assertEqual(sanitize_excel_cell("=SUM(A1:A2)"), "'=SUM(A1:A2)")
            self.assertEqual(sanitize_excel_cell("+1+1"), "'+1+1")
            csv_out = store.export_csv()
            self.assertIn("본관", csv_out)

    def test_v141_04_hourly_rf_restart_persistence_and_150_areas_no_truncation(self):
        day = _kst_ts(2026, 12, 14, 0, 0)
        hr10 = day + 10 * 3600
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc = V15Services(root, root / "data", clock=lambda: hr10 + 3600)
            # Ingest 150 distinct areas (> legacy AREA_LIMIT=120) with 50 samples/hr each
            samples = []
            for a_idx in range(150):
                aid = f"area-{a_idx:03d}"
                pid = f"campus:02:00:00:00:{a_idx // 256:02x}:{a_idx % 256:02x}"
                samples.append({
                    "site": "campus", "physical_ap_id": pid, "radio_id": f"{pid}:0",
                    "band": "5GHz", "observed_at": hr10 + 60, "ap_name": f"AP-{a_idx:03d}F-01",
                    "owner_wlc_id": "WLC-1", "area_id": aid, "area_label": f"Area {a_idx:03d}",
                    "utilization": 80 if a_idx < 5 else 20, "interference": 5, "noise": -94,
                    "clients": 10, "frame_ts": hr10 + 60,
                })
            svc.hourly_rf.ingest_samples(samples, now=hr10 + 3600, frame_expected_aps={"all": 150})
            svc.close()

            # Reopen fresh V15Services (simulating process restart P-07)
            svc2 = V15Services(root, root / "data", clock=lambda: hr10 + 3600)
            hm = svc2.query_area_heatmap({"day_start": day, "band": "5GHz", "page": 1, "size": 200})
            self.assertEqual(hm["total_areas"], 150)  # No 120-area truncation!
            self.assertEqual(len(hm["areas"]), 150)
            day_q = svc2.query_hourly_rf({"day_start": day, "band": "5GHz"})
            # Simultaneous peak verified across aligned 150/150 frame (5/150 = 3.33%)
            self.assertEqual(day_q["hours"][10]["simultaneous_peak"]["status"], "ok")
            self.assertEqual(day_q["hours"][10]["simultaneous_peak"]["risky_aps"], 5)
            svc2.close()


if __name__ == "__main__":
    unittest.main()
