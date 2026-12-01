"""Protected D06 synthetic worker/manifest and redacted admin projection regressions."""
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from awqm.collector import BASE_COMMANDS, command
from awqm.jobs import DETAIL_COMMANDS
from awqm.live_monitor_ap import CHECKS, CONTRACT, load_monitor_approvals
from awqm.monitor_ap_list import COMMAND
from awqm.worker import ControllerWorker, DETAIL_PARSERS
from test_live_ap_ports import AP, KEY, MAC, Session, approval, radio_approval
from test_monitor_ap_list import AP as MONITOR_AP, fixture as monitor_fixture


def fixture():
    return monitor_fixture().replace(MONITOR_AP, AP)


class MonitorManifestTests(unittest.TestCase):
    def test_separate_default_off_and_strict_scope(self):
        with tempfile.TemporaryDirectory() as root:
            cfg = SimpleNamespace(root=Path(root), site="fixture")
            (cfg.root / "config").mkdir()
            path = cfg.root / "config/monitor-ap-validation.json"
            radios = {"w1": radio_approval()}
            self.assertEqual(load_monitor_approvals(cfg, radios, 1000), {})
            row = {"controller": "w1", "radio_tag": "tag-w1", "approved_at": 950, "valid_until": 1900,
                   "reviewed_by": "fixture", "checks": {k: True for k in CHECKS},
                   "targets": [{"ap_name": AP, "wired_mac": MAC}]}
            doc = {"version": 1, "enabled": True, "site": "fixture", "contract": CONTRACT, "controllers": [row]}
            path.write_text(json.dumps(doc), encoding="utf-8")
            self.assertEqual(load_monitor_approvals(cfg, radios, 1000), {"w1": approval()})
            for invalid in ({**doc, "contract": "aos8-rf-summary-observation-v1"},
                            {**doc, "controllers": [{**row, "checks": {}}]},
                            {**doc, "controllers": [{**row, "valid_until": 2001}]},
                            {**doc, "controllers": [{**row, "targets": [{"ap_name": "bad;cli", "wired_mac": MAC}]}]}):
                path.write_text(json.dumps(invalid), encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_monitor_approvals(cfg, radios, 1000)
            self.assertNotIn(COMMAND, BASE_COMMANDS)
            self.assertNotIn(COMMAND, DETAIL_COMMANDS)
            self.assertNotIn(COMMAND, DETAIL_PARSERS)
            self.assertEqual(command(COMMAND, AP), f"{COMMAND} ap-name {AP}")
            with self.assertRaises(ValueError):
                command(COMMAND)


class MonitorWorkerTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000
        self.session = Session()
        self.session.responses[COMMAND] = fixture()
        key = patch("awqm.worker.fingerprint", return_value=KEY)
        self.mock_key = key.start()
        self.addCleanup(key.stop)

    def worker(self, *, enabled=True, mode="standard"):
        w = ControllerWorker("w1", lambda: self.session, lambda: self.now, lambda: self.now,
                             mode=mode, field_approval=radio_approval(), live_detail=True,
                             monitor_approval=approval() if enabled else None)
        self.addCleanup(w.close)
        for _ in range(len(w.schedule.polls)):
            self.assertEqual(w.tick().status, "success")
        return w

    def change(self, w, cmd, **changes):
        w.latest[cmd] = w.outcomes[cmd] = replace(w.latest[cmd], **changes)

    def calls(self):
        return [x for x in self.session.calls if x[0] == COMMAND]

    def test_worker_executes_and_redacts_bssid_and_essid(self):
        w = self.worker()
        reading = w.tick()
        self.assertEqual((reading.command, reading.status, reading.data, reading.target, reading.selected_receipt),
                         (COMMAND, "success", None, None, None))
        self.assertEqual(self.calls(), [(COMMAND, AP, {"timeout": 10, "idle_timeout": 10})])
        frame = w.protection_frame()
        evidence = frame["monitor_ap_list_evidence"]
        self.assertTrue(evidence["configured"])
        self.assertEqual(evidence["selected_count"], 1)
        self.assertFalse(evidence["field_validated"])
        item = evidence["rows"][0]
        self.assertEqual(item["ap_name"], AP)
        self.assertEqual(item["received_at"], 1000)
        self.assertEqual(item["row_count"], 2)
        self.assertEqual(item["non_transmitted_count"], 1)
        self.assertEqual(item["by_band"], {"5GHz": 1, "6GHz": 1})
        self.assertEqual(item["max_curr_snr_raw"], "21")
        self.assertEqual(item["max_avg_snr_raw"], "20")
        self.assertFalse(item["observer_identity_verified"])
        self.assertFalse(item["interference_cause_verified"])
        serialized = json.dumps(evidence)
        for sensitive in ("DEMO-SSID", "02:00:00:00:00:01", "02:00:00:00:00:02", MAC):
            self.assertNotIn(sensitive, serialized)
        d06 = next(c for c in frame["cli_capabilities"] if c["id"] == "D06")
        self.assertEqual((d06["implementation"], d06["configured"], d06["observation"]),
                         ("protected_detail", True, "parsed_response"))
        # Expiry withdraws evidence without leaving stale rows.
        self.now += 181
        self.assertEqual(w.protection_frame()["monitor_ap_list_evidence"]["rows"], [])

    def test_default_off_safe_mode_and_denial_latch(self):
        disabled = self.worker(enabled=False)
        self.assertIsNone(disabled.tick())
        self.assertIsNone(disabled.protection_frame()["monitor_ap_list_evidence"])
        self.assertEqual(self.calls(), [])
        safe = self.worker(mode="safe")
        self.assertIsNone(safe.tick())
        self.assertEqual(self.calls(), [])
        self.session.responses[COMMAND] = "% Permission denied"
        denied = self.worker()
        self.assertEqual(denied.tick().status, "permission_denied")
        self.assertIn(COMMAND, denied.detail_disabled)
        self.assertEqual(denied.protection_frame()["monitor_ap_list_evidence"]["rows"], [])


if __name__ == "__main__":
    unittest.main()
