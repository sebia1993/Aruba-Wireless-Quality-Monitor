import ast
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import patch

from awqm import tray_status as ts
from awqm.tray_status import (
    BASIC_COMMANDS,
    COMMAND_LABELS,
    COMMAND_PERIODS,
    CPU,
    INVENTORY,
    RADIO,
    TOOLTIP_MAX_UTF16,
    LocalTraySnapshot,
    TrayInput,
    derive_tray_presentation,
    truncate_utf16,
    utf16_length,
)


def _healthy_sources(now, *, interval=60, overrides=None, extra=()):
    overrides = overrides or {}
    sources = []
    for cmd in BASIC_COMMANDS:
        item = {
            "command": cmd,
            "label": COMMAND_LABELS[cmd],
            "status": "parsed",
            "rows": None if cmd == CPU else 3,
            "reason_code": None,
            "last_success_at": now - 10,
            "last_attempt_at": now - 10,
            "next_due_at": now - 10 + interval * COMMAND_PERIODS[cmd],
        }
        if cmd in overrides:
            item.update(overrides[cmd])
        sources.append(item)
    sources.extend(extra)
    return tuple(sources)


def _device(dev_id, now, *, running=True, stale=False, status="조회 완료",
            retry_at=None, sources=None, interval=60, observed_at=None):
    return {
        "id": dev_id,
        "running": running,
        "stale": stale,
        "status": status,
        "connection": "SSH 인증 성공" if running else "연결 중단",
        "cli": status,
        "observation": "정상 관측",
        "observed_at": (now - 10) if observed_at is None else observed_at,
        "current_command": None,
        "retry_at": retry_at,
        "next_poll_at": now + interval if running else None,
        "sources": _healthy_sources(now, interval=interval) if sources is None else sources,
    }


class TrayStatusTests(unittest.TestCase):
    NOW = 1_700_000_000.0

    def test_critical_disk_cannot_look_healthy_or_starting(self):
        local = LocalTraySnapshot(disk_protection=True, monitored_ids=("fixture",))
        result = derive_tray_presentation(TrayInput(local=local, now=100))
        self.assertEqual((result.phase, result.icon_key, result.reason_code),
                         ("WARNING","warning","disk_protection"))
        self.assertIn("공간", result.tooltip)

    def test_module_is_pure_and_aligned_with_monitor_constants(self):
        source = Path(ts.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    self.fail(f"Relative import not allowed in pure tray_status module: {node.module}")
                if node.module:
                    imported.add(node.module.split(".")[0])
        forbidden = {"win32gui", "win32con", "win32api", "pywintypes", "sqlite3",
                     "paramiko", "socket", "http", "urllib", "awqm"}
        self.assertTrue(imported.isdisjoint(forbidden), f"Unexpected imports: {imported & forbidden}")

        from awqm.device_monitor import PERIODS, SOURCE_LABELS
        from awqm.diagnostic import COMMANDS
        self.assertEqual(BASIC_COMMANDS, tuple(entry[0] for entry in COMMANDS))
        self.assertEqual(COMMAND_PERIODS, PERIODS)
        self.assertEqual(COMMAND_LABELS, SOURCE_LABELS)

    def test_first_observation_idle_and_all_healthy(self):
        # Waiting for first observation -> blue STARTING
        waiting_dev = _device("WLC-1", self.NOW, status="연결 중", sources=(), observed_at=None)
        waiting = derive_tray_presentation(TrayInput(
            mode="local",
            local=LocalTraySnapshot(
                registered_count=1,
                monitored_ids=("WLC-1",),
                devices=(waiting_dev,),
            ),
            now=self.NOW,
        ))
        self.assertEqual((waiting.phase, waiting.icon_key, waiting.reason_code),
                         ("STARTING", "idle", "awaiting_first_observation"))
        self.assertIsNone(waiting.all_healthy_at)
        self.assertEqual(waiting.checked_at, self.NOW)

        # User stopped -> gray IDLE
        stopped = derive_tray_presentation(TrayInput(
            mode="local",
            local=LocalTraySnapshot(registered_count=2, monitored_ids=()),
            now=self.NOW,
        ))
        self.assertEqual((stopped.phase, stopped.icon_key, stopped.reason_code),
                         ("IDLE", "idle", "monitoring_stopped"))
        self.assertIn("등록 2대", stopped.summary)
        self.assertIsNone(stopped.all_healthy_at)

        # No registered devices -> gray IDLE
        empty = derive_tray_presentation(TrayInput(
            mode="local",
            local=LocalTraySnapshot(registered_count=0, monitored_ids=()),
            now=self.NOW,
        ))
        self.assertEqual((empty.phase, empty.icon_key, empty.reason_code), ("IDLE", "idle", "no_devices"))

        # All 6 basic commands parsed & fresh -> green OK
        healthy_dev = _device("WLC-1", self.NOW)
        healthy = derive_tray_presentation(TrayInput(
            mode="local",
            local=LocalTraySnapshot(
                registered_count=1,
                monitored_ids=("WLC-1",),
                devices=(healthy_dev,),
            ),
            now=self.NOW,
        ))
        self.assertEqual((healthy.phase, healthy.icon_key, healthy.healthy_count, healthy.target_count),
                         ("OK", "ok", 1, 1))
        self.assertEqual(healthy.checked_at, self.NOW)
        self.assertEqual(healthy.all_healthy_at, self.NOW - 10)
        self.assertIn("1/1", healthy.tooltip)
        self.assertIn("확인", healthy.summary)
        # Advancing wall time by 1 second without a new poll must keep tooltip stable (no Shell spam).
        healthy_next = derive_tray_presentation(TrayInput(
            mode="local",
            local=LocalTraySnapshot(
                registered_count=1,
                monitored_ids=("WLC-1",),
                devices=(healthy_dev,),
            ),
            now=self.NOW + 1.0,
        ))
        self.assertEqual(healthy_next.tooltip, healthy.tooltip)
        self.assertEqual(healthy_next.checked_at, self.NOW + 1.0)
        self.assertEqual(healthy_next.all_healthy_at, self.NOW - 10)

    def test_partial_and_command_failures_never_report_green(self):
        cases = [
            ("cpu_only", {cmd: {"status": "not_run", "last_success_at": None} for cmd in BASIC_COMMANDS if cmd != CPU}, "not_run", "WARNING"),
            ("radio_partial", {RADIO: {"status": "partial"}}, "partial", "WARNING"),
            ("radio_parse_error", {RADIO: {"status": "parse_error"}}, "parse_error", "WARNING"),
            ("radio_unsupported", {RADIO: {"status": "unsupported"}}, "unsupported", "WARNING"),
            ("radio_permission_denied", {RADIO: {"status": "permission_denied"}}, "permission_denied", "WARNING"),
            ("radio_budget_deferred", {RADIO: {"status": "budget_deferred"}}, "budget_deferred", "WARNING"),
            ("cpu_protection", {cmd: {"status": "cpu_protection"} for cmd in BASIC_COMMANDS if cmd != CPU}, "cpu_protection", "WARNING"),
        ]
        for name, overrides, expected_reason, expected_phase in cases:
            with self.subTest(case=name):
                dev = _device("WLC-1", self.NOW, sources=_healthy_sources(self.NOW, overrides=overrides))
                res = derive_tray_presentation(TrayInput(
                    mode="local",
                    local=LocalTraySnapshot(registered_count=1, monitored_ids=("WLC-1",), devices=(dev,)),
                    now=self.NOW,
                ))
                self.assertEqual(res.phase, expected_phase)
                self.assertEqual(res.icon_key, "warning")
                self.assertEqual(res.healthy_count, 0)
                self.assertEqual(res.target_count, 1)
                self.assertEqual(res.reason_code, expected_reason)
                # Single-command success time must NEVER become all_healthy_at.
                self.assertIsNone(res.all_healthy_at)
                self.assertEqual(res.checked_at, self.NOW)

        # Total failure across all targets -> red ERROR
        for status, running, retry_at in (
            ("인증 실패", False, None),
            ("SSH 키 불일치", False, None),
            ("SSH 연결 실패", False, None),
            ("재접속 대기", True, self.NOW + 30),
            ("CPU 보호 · 권한 부족", False, None),
        ):
            with self.subTest(total_failure=status):
                dev = _device("WLC-1", self.NOW, running=running, status=status, retry_at=retry_at)
                res = derive_tray_presentation(TrayInput(
                    mode="local",
                    local=LocalTraySnapshot(registered_count=1, monitored_ids=("WLC-1",), devices=(dev,)),
                    now=self.NOW,
                ))
                self.assertEqual((res.phase, res.icon_key, res.healthy_count), ("ERROR", "error", 0))
                self.assertIsNone(res.all_healthy_at)

        # All 6 basic commands hard-failed -> red ERROR
        all_failed = _device(
            "WLC-1",
            self.NOW,
            sources=_healthy_sources(self.NOW, overrides={cmd: {"status": "parse_error"} for cmd in BASIC_COMMANDS}),
        )
        res = derive_tray_presentation(TrayInput(
            mode="local",
            local=LocalTraySnapshot(registered_count=1, monitored_ids=("WLC-1",), devices=(all_failed,)),
            now=self.NOW,
        ))
        self.assertEqual((res.phase, res.icon_key), ("ERROR", "error"))

    def test_zero_rows_and_optional_detail_commands(self):
        zero_sources = _healthy_sources(
            self.NOW,
            overrides={cmd: {"rows": 0} for cmd in BASIC_COMMANDS if cmd != CPU},
            extra=(
                {"command": "show ap debug client-table", "label": "단말 상세", "status": "not_run", "rows": None,
                 "reason_code": None, "last_success_at": None, "last_attempt_at": None, "next_due_at": None},
                {"command": "show ap arm neighbors", "label": "RF 이웃", "status": "parse_error", "rows": 0,
                 "reason_code": None, "last_success_at": None, "last_attempt_at": self.NOW - 5, "next_due_at": None},
            ),
        )
        dev = _device("WLC-1", self.NOW, sources=zero_sources)
        res = derive_tray_presentation(TrayInput(
            mode="local",
            local=LocalTraySnapshot(registered_count=1, monitored_ids=("WLC-1",), devices=(dev,)),
            now=self.NOW,
        ))
        self.assertEqual((res.phase, res.icon_key, res.healthy_count, res.target_count), ("OK", "ok", 1, 1))

    def test_intervals_10x_inventory_schedule_grace_and_clock_rollback(self):
        # 60s base interval -> AP inventory (10x) fresh at 1230s, stale at 1231s.
        inv_fresh = _healthy_sources(
            self.NOW,
            interval=60,
            overrides={INVENTORY: {"last_success_at": self.NOW - 1230, "next_due_at": self.NOW - 630}},
        )
        res = derive_tray_presentation(TrayInput(
            mode="local",
            local=LocalTraySnapshot(interval=60, registered_count=1, monitored_ids=("WLC-1",),
                                    devices=(_device("WLC-1", self.NOW, interval=60, sources=inv_fresh),)),
            now=self.NOW,
        ))
        self.assertEqual(res.phase, "OK")

        inv_stale = _healthy_sources(
            self.NOW,
            interval=60,
            overrides={INVENTORY: {"last_success_at": self.NOW - 1231, "next_due_at": self.NOW - 631}},
        )
        res = derive_tray_presentation(TrayInput(
            mode="local",
            local=LocalTraySnapshot(interval=60, registered_count=1, monitored_ids=("WLC-1",),
                                    devices=(_device("WLC-1", self.NOW, interval=60, sources=inv_stale),)),
            now=self.NOW,
        ))
        self.assertEqual((res.phase, res.reason_code), ("WARNING", "command_stale"))
        self.assertIn("AP 목록", res.tooltip)

        # 600s base interval -> AP inventory (10x) fresh at 12030s, stale at 12031s.
        inv_600 = _healthy_sources(
            self.NOW,
            interval=600,
            overrides={INVENTORY: {"last_success_at": self.NOW - 12030, "next_due_at": self.NOW - 6030}},
        )
        res = derive_tray_presentation(TrayInput(
            mode="local",
            local=LocalTraySnapshot(interval=600, registered_count=1, monitored_ids=("WLC-1",),
                                    devices=(_device("WLC-1", self.NOW, interval=600, sources=inv_600),)),
            now=self.NOW,
        ))
        self.assertEqual(res.phase, "OK")

        # Interval changed 600s -> 60s: valid scheduled next_due_at + 30s grace keeps parsed command fresh.
        last_ok = self.NOW - 3000
        scheduled_due = last_ok + 6000  # scheduled under old 600s interval (now + 3000)
        inv_grace = _healthy_sources(
            self.NOW,
            interval=60,
            overrides={INVENTORY: {"last_success_at": last_ok, "next_due_at": scheduled_due}},
        )
        res = derive_tray_presentation(TrayInput(
            mode="local",
            local=LocalTraySnapshot(interval=60, registered_count=1, monitored_ids=("WLC-1",),
                                    devices=(_device("WLC-1", self.NOW, interval=60, sources=inv_grace),)),
            now=self.NOW,
        ))
        self.assertEqual(res.phase, "OK")

        # Failed command must NEVER become OK via a future next_due_at.
        failed_with_future_due = _healthy_sources(
            self.NOW,
            interval=60,
            overrides={RADIO: {"status": "parse_error", "last_success_at": self.NOW - 20, "next_due_at": self.NOW + 600}},
        )
        res = derive_tray_presentation(TrayInput(
            mode="local",
            local=LocalTraySnapshot(interval=60, registered_count=1, monitored_ids=("WLC-1",),
                                    devices=(_device("WLC-1", self.NOW, interval=60, sources=failed_with_future_due),)),
            now=self.NOW,
        ))
        self.assertEqual((res.phase, res.reason_code), ("WARNING", "parse_error"))

        # Clock rollback (last_success_at in future) -> status unverified, never green.
        future_sources = _healthy_sources(
            self.NOW,
            overrides={RADIO: {"last_success_at": self.NOW + 5}},
        )
        res = derive_tray_presentation(TrayInput(
            mode="local",
            local=LocalTraySnapshot(interval=60, registered_count=1, monitored_ids=("WLC-1",),
                                    devices=(_device("WLC-1", self.NOW, sources=future_sources),)),
            now=self.NOW,
        ))
        self.assertEqual((res.phase, res.reason_code), ("WARNING", "clock_unverified"))
        self.assertIsNone(res.all_healthy_at)

    def test_multi_device_aggregation_and_manual_stop_exclusion(self):
        # 3 healthy + 1 failed -> WARNING (3/4 healthy, 1/4 needing check)
        devs = (
            _device("WLC-1", self.NOW),
            _device("WLC-2", self.NOW),
            _device("WLC-3", self.NOW),
            _device("WLC-4", self.NOW, sources=_healthy_sources(self.NOW, overrides={RADIO: {"status": "partial"}})),
        )
        res = derive_tray_presentation(TrayInput(
            mode="local",
            local=LocalTraySnapshot(
                registered_count=4,
                monitored_ids=("WLC-1", "WLC-2", "WLC-3", "WLC-4"),
                devices=devs,
            ),
            now=self.NOW,
        ))
        self.assertEqual((res.phase, res.icon_key, res.healthy_count, res.target_count),
                         ("WARNING", "warning", 3, 4))
        self.assertIn("1/4", res.tooltip)
        self.assertIn("Radio", res.tooltip)

        # WLC-4 manually stopped -> excluded from continuous denominator, 3/3 OK, menu notes registered 4
        res_stopped = derive_tray_presentation(TrayInput(
            mode="local",
            local=LocalTraySnapshot(
                registered_count=4,
                monitored_ids=("WLC-1", "WLC-2", "WLC-3"),
                devices=devs[:3],
            ),
            now=self.NOW,
        ))
        self.assertEqual((res_stopped.phase, res_stopped.healthy_count, res_stopped.target_count),
                         ("OK", 3, 3))
        self.assertIn("3/3", res_stopped.tooltip)
        self.assertIn("등록 4대", res_stopped.summary)

        # Pending batch device counts in target_count so 1 healthy + 1 pending cannot show green
        res_pending = derive_tray_presentation(TrayInput(
            mode="local",
            local=LocalTraySnapshot(
                registered_count=2,
                monitored_ids=("WLC-1",),
                pending_monitor_ids=("WLC-2",),
                devices=(devs[0],),
            ),
            now=self.NOW,
        ))
        self.assertEqual((res_pending.phase, res_pending.healthy_count, res_pending.target_count),
                         ("WARNING", 1, 2))

    def test_remote_url_and_scm_running_never_green_and_local_coexistence_prioritizes_local(self):
        remote_only = derive_tray_presentation(TrayInput(
            mode="remote_dashboard",
            approved_url_present=True,
            service_status="missing",
            now=self.NOW,
        ))
        self.assertEqual((remote_only.phase, remote_only.icon_key), ("INFORMATION", "idle"))
        self.assertIn("미확인", remote_only.tooltip)

        scm_only = derive_tray_presentation(TrayInput(
            mode="windows_service",
            service_status="running",
            now=self.NOW,
        ))
        self.assertEqual((scm_only.phase, scm_only.icon_key), ("INFORMATION", "idle"))
        self.assertIn("미확인", scm_only.tooltip)

        # Local monitoring with approved URL present -> local activity wins, error not hidden!
        local_err = _device("WLC-1", self.NOW, running=False, status="인증 실패")
        coexist = derive_tray_presentation(TrayInput(
            mode="remote_dashboard",
            approved_url_present=True,
            service_status="running",
            local=LocalTraySnapshot(registered_count=1, monitored_ids=("WLC-1",), devices=(local_err,)),
            now=self.NOW,
        ))
        self.assertEqual((coexist.phase, coexist.icon_key), ("ERROR", "error"))
        self.assertIn("운영 대시보드", coexist.summary)

    def test_oneshot_handoff_stopping_and_unavailable_degradation(self):
        probe = derive_tray_presentation(TrayInput(
            local=LocalTraySnapshot(registered_count=1, oneshot_activity="probe"),
            now=self.NOW,
        ))
        self.assertEqual((probe.phase, probe.reason_code), ("STARTING", "connection_probe"))

        once = derive_tray_presentation(TrayInput(
            local=LocalTraySnapshot(registered_count=1, oneshot_activity="observe_once"),
            now=self.NOW,
        ))
        self.assertEqual((once.phase, once.reason_code), ("STARTING", "observe_once"))

        handoff_drain = derive_tray_presentation(TrayInput(
            local=LocalTraySnapshot(handoff_pending=True, ownership="draining"),
            now=self.NOW,
        ))
        self.assertEqual((handoff_drain.phase, handoff_drain.reason_code), ("STOPPING", "handoff_draining"))

        # Snapshot stale >=5s or unavailable -> WARNING, never OK
        stale = derive_tray_presentation(TrayInput(
            local=LocalTraySnapshot(registered_count=1, monitored_ids=("WLC-1",),
                                    devices=(_device("WLC-1", self.NOW),)),
            snapshot_stale=True,
            now=self.NOW,
        ))
        self.assertEqual((stale.phase, stale.icon_key, stale.reason_code),
                         ("WARNING", "warning", "snapshot_unavailable"))

        # Local web error -> ERROR; app_stopping overrides everything -> STOPPING
        web_err = derive_tray_presentation(TrayInput(local_web_ready=False, now=self.NOW))
        self.assertEqual((web_err.phase, web_err.icon_key), ("ERROR", "error"))

        stopping = derive_tray_presentation(TrayInput(app_stopping=True, local_web_ready=False, now=self.NOW))
        self.assertEqual((stopping.phase, stopping.icon_key), ("STOPPING", "idle"))

        # close_unconfirmed -> ERROR
        close_err = derive_tray_presentation(TrayInput(
            local=LocalTraySnapshot(ownership="close_unconfirmed"),
            now=self.NOW,
        ))
        self.assertEqual((close_err.phase, close_err.reason_code), ("ERROR", "close_unconfirmed"))

    def test_tooltip_utf16_limit_and_surrogate_safety(self):
        long_text = "AWQM · " + "가나다라마바사아자차카타파하" * 8
        clipped = truncate_utf16(long_text, TOOLTIP_MAX_UTF16)
        self.assertLessEqual(utf16_length(clipped), TOOLTIP_MAX_UTF16)
        self.assertTrue(clipped.endswith("…"))

        # Non-BMP emoji (2 UTF-16 code units each) must never split a surrogate pair.
        emoji_text = "A" * 61 + "🚀" * 3
        clipped_emoji = truncate_utf16(emoji_text, TOOLTIP_MAX_UTF16)
        self.assertLessEqual(utf16_length(clipped_emoji), TOOLTIP_MAX_UTF16)
        clipped_emoji.encode("utf-16-le")  # raises if surrogate broken

        # Every derived state produces a tooltip <= 63 UTF-16 code units.
        for inp in (
            TrayInput(app_stopping=True, now=self.NOW),
            TrayInput(local_web_ready=False, now=self.NOW),
            TrayInput(snapshot_stale=True, now=self.NOW),
            TrayInput(mode="windows_service", service_status="running", now=self.NOW),
            TrayInput(mode="remote_dashboard", approved_url_present=True, now=self.NOW),
            TrayInput(local=LocalTraySnapshot(
                registered_count=12,
                monitored_ids=("WLC-1",),
                devices=(_device("WLC-1", self.NOW),),
            ), now=self.NOW),
        ):
            pres = derive_tray_presentation(inp)
            self.assertLessEqual(utf16_length(pres.tooltip), TOOLTIP_MAX_UTF16)
            self.assertNotIn("\n", pres.tooltip)

    def test_real_fixture_cpu_ok_radio_partial_never_green(self):
        """T05: real parser + DeviceMonitor partial Radio fixture feeds WARNING, never OK."""
        from awqm.device_monitor import DeviceMonitor
        from awqm.device_profiles import DeviceProfile
        from tools.fixtures.fixture_session import FixtureSession

        session = FixtureSession(1)
        session.responses[RADIO] = session.responses[RADIO].replace("-96/ 24/ 2", "bad/ 24/ 2")
        monitor = DeviceMonitor(session_factory=lambda *a, **kw: session, interval=60)
        self.addCleanup(monitor.close)
        profile = DeviceProfile("WLC-1", "192.0.2.1", "readonly")
        monitor.start(profile, "secret-fixture")
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            meta = monitor.tray_metadata(("WLC-1",))
            if meta and meta[0]["sources"]:
                break
            time.sleep(0.01)
        mstate = monitor.tray_state(("WLC-1",))
        self.assertIsNotNone(mstate)
        self.assertTrue(mstate["devices"][0]["sources"])
        snap = LocalTraySnapshot(
            ownership=mstate["ownership"],
            interval=mstate["interval"],
            registered_count=1,
            monitored_ids=("WLC-1",),
            devices=mstate["devices"],
        )
        pres = derive_tray_presentation(TrayInput(mode="local", local=snap, now=time.time()))
        self.assertEqual(pres.phase, "WARNING")
        self.assertEqual(pres.icon_key, "warning")
        self.assertEqual(pres.reason_code, "partial")
        self.assertIsNone(pres.all_healthy_at)
        self.assertNotIn("secret-fixture", str(mstate))


if __name__ == "__main__":
    unittest.main()
