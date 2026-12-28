import sys
import tempfile
import types
import unittest
from pathlib import Path

from awqm import device_profiles, operations_overview, user_interventions

REPO_ROOT = Path(__file__).resolve().parents[1]


def _ensure_paramiko_stub():
    if "paramiko" not in sys.modules:
        stub = types.ModuleType("paramiko")
        stub.SSHClient = object
        stub.AutoAddPolicy = object
        stub.RejectPolicy = object
        stub.SSHException = Exception
        stub.AuthenticationException = Exception
        sys.modules["paramiko"] = stub


def _strip_js_line_comments(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("//"))


class UiUxImprovementsTests(unittest.TestCase):
    def test_noc_excludes_noise_only_and_includes_clients_without_48_cap(self):
        records = [
            (
                "ap-noise-only",
                {
                    "ap_name": "AP-NOISE",
                    "band": "5GHz",
                    "channel": 36,
                    "utilization": 12,
                    "interference": 1,
                    "noise": -72,
                    "clients": 5,
                    "observed_at": 2000,
                },
                {
                    "status": "danger",
                    "candidate": True,
                    "triggers": [
                        {"metric": "noise", "level": "danger", "value": -72, "threshold": -80}
                    ],
                },
            ),
            (
                "ap-util-and-noise",
                {
                    "ap_name": "AP-UTIL",
                    "band": "5GHz",
                    "channel": 44,
                    "utilization": 62,
                    "interference": 5,
                    "noise": -70,
                    "clients": 14,
                    "observed_at": 2000,
                },
                {
                    "status": "danger",
                    "candidate": True,
                    "triggers": [
                        {"metric": "noise", "level": "danger", "value": -70, "threshold": -80},
                        {"metric": "utilization", "level": "watch", "value": 62, "threshold": 50},
                    ],
                },
            ),
            (
                "ap-clients-missing",
                {
                    "ap_name": "AP-NOCLIENTS",
                    "band": "2.4GHz",
                    "channel": 1,
                    "utilization": 82,
                    "interference": 12,
                    "observed_at": 2000,
                },
                {
                    "status": "danger",
                    "candidate": True,
                    "triggers": [
                        {"metric": "utilization", "level": "danger", "value": 82, "threshold": 75}
                    ],
                },
            ),
        ]
        payload = operations_overview.operator_noc_candidates(records, available=True, now=2010)
        names = [item["ap_name"] for item in payload["items"]]
        self.assertNotIn("AP-NOISE", names)
        self.assertEqual(payload["candidate_total"], 2)
        by_name = {item["ap_name"]: item for item in payload["items"]}
        self.assertEqual(by_name["AP-UTIL"]["status"], "watch")
        self.assertEqual(by_name["AP-UTIL"]["clients"], 14)
        self.assertNotIn("noise", by_name["AP-UTIL"])
        self.assertIsNone(by_name["AP-NOCLIENTS"]["clients"])

        # >48 items must all be returned (no 48-item truncation)
        many = [
            (
                f"ap-{i}",
                {
                    "ap_name": f"AP-{i}",
                    "band": "5GHz",
                    "channel": 36,
                    "utilization": 80,
                    "interference": 10,
                    "clients": i,
                    "observed_at": 2000,
                },
                {
                    "status": "danger",
                    "candidate": True,
                    "triggers": [
                        {"metric": "utilization", "level": "danger", "value": 80, "threshold": 75}
                    ],
                },
            )
            for i in range(60)
        ]
        many_payload = operations_overview.operator_noc_candidates(many, available=True, now=2010)
        self.assertEqual(many_payload["candidate_total"], 60)
        self.assertEqual(len(many_payload["items"]), 60)

    def test_device_role_storage_defaults_to_wlc_and_persists_mm(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = device_profiles.Profiles(Path(tmp))
            profile = device_profiles.DeviceProfile(
                id="mm-01", host="10.0.0.10", username="admin"
            )
            store.save(profile, "", False)
            self.assertEqual(store.device_role(profile), "wlc")
            store.set_device_role(profile, "mm")
            self.assertEqual(store.device_role(profile), "mm")
            self.assertEqual(store.device_roles().get("10.0.0.10"), "mm")
            store.set_device_role(profile, "wlc")
            self.assertEqual(store.device_role(profile), "wlc")
            with self.assertRaises(ValueError):
                store.set_device_role(profile, "invalid-role")

    def test_user_intervention_store_record_close_list_and_rf_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "interventions.db"
            store = user_interventions.UserInterventionStore(db_path)
            row_id = store.record_intervention(
                kind="stop_all",
                target="ALL",
                targets=["wlc-1", "wlc-2"],
                started_at=1000.0,
                detail="사용자 정기 수집 중지",
            )
            self.assertIsInstance(row_id, int)
            open_rows = store.list_events(kind="stop_all")
            self.assertEqual(len(open_rows), 1)
            self.assertIsNone(open_rows[0]["ended_at"])

            closed = store.close_open(ended_at=1300.0)
            self.assertGreaterEqual(closed, 1)

            filtered = store.list_events(controller="wlc-1")
            self.assertEqual(len(filtered), 1)
            self.assertEqual(filtered[0]["ended_at"], 1300.0)
            self.assertEqual(filtered[0]["duration_s"], 300.0)

            gaps = [{"start": 1100.0, "end": 1400.0, "reason": "collection_gap"}]
            annotated = store.annotate_rf_gaps(gaps, controllers=["wlc-1"])
            self.assertEqual(annotated[0]["reason"], "user_intervention_stopped")
            self.assertTrue(annotated[0]["user_intervention"])
            self.assertEqual(annotated[0]["intervention_kind"], "stop_all")

    def test_stop_all_preserves_last_captures(self):
        _ensure_paramiko_stub()
        from awqm import device_monitor

        class _SpyCaptures:
            def __init__(self):
                self.cleared = False
                self.cancelled = []

            def clear(self):
                self.cleared = True

            def cancel_owner_runs(self, id, token):
                self.cancelled.append((id, token))

        spy = _SpyCaptures()
        mgr = device_monitor.DeviceMonitor(session_factory=lambda *a, **kw: None, captures=spy)
        mgr.stop_all()
        self.assertFalse(spy.cleared)

    def test_static_ui_contracts_for_all_13_requirements(self):
        unified_js = _strip_js_line_comments((REPO_ROOT / "awqm/static/unified.js").read_text(encoding="utf-8"))
        unified_css = (REPO_ROOT / "awqm/static/unified.css").read_text(encoding="utf-8")
        diagnostic_html = (REPO_ROOT / "awqm/static/diagnostic.html").read_text(encoding="utf-8")
        diagnostic_js = _strip_js_line_comments((REPO_ROOT / "awqm/static/diagnostic.js").read_text(encoding="utf-8"))
        devices_html = (REPO_ROOT / "awqm/static/devices.html").read_text(encoding="utf-8")
        devices_js = _strip_js_line_comments((REPO_ROOT / "awqm/static/devices.js").read_text(encoding="utf-8"))

        # #1 explicit state-dependent controls in overview
        self.assertIn("정기 수집 중지", devices_js)
        self.assertIn('$("stop").hidden=!slot.running', devices_js)
        self.assertNotIn('id="start-selected-one"', devices_html)
        self.assertIn('$("start-selected").disabled=blocked||pendingStart||!count||limited', devices_js)
        # #2 NOC 12-per-page + manual/auto turn
        self.assertIn("const PAGE_SIZE = 12;", unified_js)
        self.assertIn("자동 넘김 켜기", unified_js)
        self.assertIn("ArrowLeft", diagnostic_js)
        # #3 NOC clients instead of noise
        self.assertIn("연결 단말 수 ", unified_js)
        self.assertNotIn('"노이즈 "+', unified_js)
        # #4 confirmed cluster rename
        self.assertIn("이름 변경", unified_js)
        # #5 group management tab removed from settings
        self.assertNotIn("그룹·구역 관리", diagnostic_html)
        # #6 MM selector & top section
        self.assertIn("MM (상위 관리)", devices_html)
        self.assertIn("MM (상위 관리)", unified_js)
        # #7 full hostname line without ellipsis
        self.assertIn("wlc-host-line", unified_js)
        self.assertIn("overflow-wrap:anywhere", unified_css)
        # #8 user intervention section
        self.assertIn("사용자 개입 미수집 이력", diagnostic_js)
        # #9 NOC live KST clock separated from refresh time
        self.assertIn("data-noc-live-clock", diagnostic_js)
        self.assertIn("최근 갱신", unified_js)
        # #10 command status bar & diagnostic modal
        self.assertIn("cmd-status-bar", unified_js)
        self.assertIn("awqm-cmd-diag-modal", unified_js)
        self.assertIn("입력 안 됨", unified_js)
        self.assertIn("출력 안 됨", unified_js)
        # #11 execution/schedule rates removed
        self.assertNotIn("실행 성공률", unified_js)
        self.assertNotIn("예정 이행률", unified_js)
        self.assertNotIn("실행 성공률", diagnostic_js)
        self.assertNotIn("예정 이행률", diagnostic_js)
        # #12 CPU CLI XX ms removed from WLC controller card
        self.assertNotIn("wlc-card-reply", unified_js)
        # #13 controller role colored pills
        self.assertIn('.wlc-role[data-role-badge="leader"]', unified_css)
        self.assertIn('.wlc-role[data-role-badge="standalone"]', unified_css)

        # Additional #1: sleep/resume recovery & NOC rf_summary omit & 20s timeout
        self.assertIn("controller.abort(), 20000", unified_js)
        self.assertIn('view==="noc"&&!nocDetailed', diagnostic_js)
        self.assertIn("browserLink.reset()", diagnostic_js)
        # Additional #2: remove 0/40대 headroom & %p 합계 & duplicate metrics column
        self.assertNotIn("주의까지 ", unified_js)
        self.assertNotIn("ap-stats-grid", diagnostic_js)
        for action in ("apSelectionToolbar", "선택한 AP 2대 비교", "선택 AP 일괄 고정", "선택 AP CSV 다운로드"):
            self.assertIn(action, diagnostic_js)
        self.assertNotIn("최대 사용률 / 간섭률 / NF", diagnostic_js)
        # Additional #3: remove unidentified raw observation box
        self.assertNotIn("물리 식별 미확정 · 출처별 원본 관측", diagnostic_js)
        # Hide the GUI console early while retaining redirected CLI output and terminal input.
        portable_yml = (REPO_ROOT / ".github/workflows/windows-portable.yml").read_text(encoding="utf-8")
        build_yml = (REPO_ROOT / ".github/workflows/windows-build.yml").read_text(encoding="utf-8")
        self.assertIn("--hide-console hide-early --onefile", portable_yml)
        self.assertIn("--hide-console hide-early --hidden-import", build_yml)
        # Additional #5: Down AP 전체 & 업다운 반복 filter
        self.assertIn("Down AP 전체", diagnostic_js)
        self.assertIn("24시간 연결·끊김 전환 2회 이상", diagnostic_js)
        # Additional #6: cluster alignment tolerances & 2-node cluster preservation
        from awqm import cluster
        self.assertEqual(cluster.PEER_ALIGNMENT, 30)
        self.assertEqual(cluster.MEMBERSHIP_MAX_AGE, 120)
        self.assertGreater(cluster.PEER_DISPLAY_ALIGNMENT, cluster.PEER_ALIGNMENT)
        self.assertGreater(cluster.MEMBERSHIP_DISPLAY_GRACE, cluster.MEMBERSHIP_MAX_AGE)

    def test_ap_area_loss_initial_down_excluded_and_flapping_counted(self):
        from awqm.ap_area_loss import APAreaLoss

        tracker = APAreaLoss()
        owner = "10.0.0.1"
        ctx = ("wlc-1", owner, "fp-1")
        diag = {
            "parser_contract": "aos8_database_long_v2",
            "primary_footer_count": 1,
            "declared_row_count": 2,
            "structure": {
                "stage2": {
                    "batch_complete": True,
                    "parsed_record_count": 2,
                    "dropped_row_count": 0,
                }
            },
        }
        mac_down = "aa:bb:cc:dd:ee:01"
        mac_flap = "aa:bb:cc:dd:ee:02"

        def frame(down_status, flap_status, stamp):
            rows = [
                {"name": "AP-INIT-DOWN", "mac": mac_down, "model": "535", "switch_ip": owner, "status": down_status},
                {"name": "AP-FLAP", "mac": mac_flap, "model": "535", "switch_ip": owner, "status": flap_status},
            ]
            service_macs = frozenset(r["mac"] for r in rows if r["status"].startswith("Up"))
            tracker.observe(rows, diag, stamp, ctx, owner, service_macs)

        # Initial observation: AP-INIT-DOWN is already Down, AP-FLAP is Up
        frame("Down", "Up 1d:00h", 1000)
        # AP-INIT-DOWN stays Down; AP-FLAP goes Down (1st transition)
        frame("Down", "Down", 1060)
        self.assertIsNone(tracker.intermittent_reference(mac_down, 1060))
        self.assertIsNone(tracker.intermittent_reference(mac_flap, 1060))
        # AP-FLAP comes back Up (2nd transition -> threshold met!)
        frame("Down", "Up 0h:01m", 1120)
        self.assertIsNone(tracker.intermittent_reference(mac_down, 1120))
        self.assertEqual(tracker.intermittent_reference(mac_flap, 1120), (2, 1120))
        # AP-FLAP goes Down again (3rd transition -> actual count = 3!)
        frame("Down", "Down", 1180)
        self.assertEqual(tracker.intermittent_reference(mac_flap, 1180), (3, 1180))


if __name__ == "__main__":
    unittest.main()
