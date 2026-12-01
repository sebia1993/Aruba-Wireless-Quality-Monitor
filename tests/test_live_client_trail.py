"""Protected D09 synthetic worker/manifest and fully redacted projection regressions."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from awqm.client_trail import COMMAND
from awqm.collector import BASE_COMMANDS, command
from awqm.jobs import DETAIL_COMMANDS
from awqm.live_client_trail import CHECKS, CONTRACT, ClientTrailApproval, load_client_trail_approvals
from awqm.worker import ControllerWorker
from test_client_trail import BSSID, MAC as CLIENT_MAC, fixture as trail_fixture
from test_live_ap_ports import KEY, Session, radio_approval


def trail_approval(targets=(CLIENT_MAC,)):
    return ClientTrailApproval("w1", "tag-w1", 950, 1900, tuple(targets))


class ClientTrailManifestTests(unittest.TestCase):
    def test_default_off_strict_scope_and_mac_command_gate(self):
        with tempfile.TemporaryDirectory() as root:
            cfg = SimpleNamespace(root=Path(root), site="fixture")
            (cfg.root / "config").mkdir()
            path = cfg.root / "config/client-trail-validation.json"
            radios = {"w1": radio_approval()}
            self.assertEqual(load_client_trail_approvals(cfg, radios, 1000), {})
            row = {"controller": "w1", "radio_tag": "tag-w1", "approved_at": 950, "valid_until": 1900,
                   "reviewed_by": "fixture", "checks": {k: True for k in CHECKS},
                   "targets": [CLIENT_MAC.upper()]}
            doc = {"version": 1, "enabled": True, "site": "fixture", "contract": CONTRACT, "controllers": [row]}
            path.write_text(json.dumps(doc), encoding="utf-8")
            loaded = load_client_trail_approvals(cfg, radios, 1000)
            self.assertEqual(loaded["w1"], trail_approval((CLIENT_MAC.lower(),)))
            for invalid in ({**doc, "contract": "other"},
                            {**doc, "controllers": [{**row, "checks": {}}]},
                            {**doc, "controllers": [{**row, "targets": []}]},
                            {**doc, "controllers": [{**row, "targets": ["bad-mac"]}]},
                            {**doc, "controllers": [{**row, "targets": [CLIENT_MAC, CLIENT_MAC.upper()]}]},
                            {**doc, "controllers": [{**row, "valid_until": 2001}]}):
                path.write_text(json.dumps(invalid), encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_client_trail_approvals(cfg, radios, 1000)
            self.assertNotIn(COMMAND, BASE_COMMANDS)
            self.assertNotIn(COMMAND, DETAIL_COMMANDS)
            with self.assertRaises(ValueError):
                command(COMMAND)
            self.assertEqual(command(COMMAND, CLIENT_MAC), f"{COMMAND} {CLIENT_MAC}")


class ClientTrailWorkerTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000
        self.session = Session()
        self.session.responses[COMMAND] = trail_fixture()
        key = patch("awqm.worker.fingerprint", return_value=KEY)
        self.mock_key = key.start()
        self.addCleanup(key.stop)

    def worker(self, *, enabled=True, mode="standard"):
        w = ControllerWorker("w1", lambda: self.session, lambda: self.now, lambda: self.now,
                             mode=mode, field_approval=radio_approval(), live_detail=True,
                             client_trail_approval=trail_approval() if enabled else None)
        self.addCleanup(w.close)
        for _ in range(len(w.schedule.polls)):
            self.assertEqual(w.tick().status, "success")
        return w

    def test_worker_executes_d09_and_redacts_all_client_identities(self):
        w = self.worker()
        reading = w.tick()
        self.assertEqual((reading.command, reading.status), (COMMAND, "success"))
        frame = w.protection_frame()
        evidence = frame["client_trail_evidence"]
        self.assertTrue(evidence["configured"])
        self.assertEqual(evidence["selected_count"], 1)
        self.assertEqual(evidence["observed_targets"], 1)
        self.assertEqual(evidence["latest_received_at"], 1000)
        self.assertGreaterEqual(evidence["total_deauth_events"], 1)
        self.assertGreaterEqual(evidence["total_alert_events"], 1)
        self.assertGreaterEqual(evidence["total_mobility_events"], 1)
        self.assertFalse(evidence["field_validated"])
        self.assertFalse(evidence["client_state_verified"])
        serialized = json.dumps(evidence)
        for sensitive in (CLIENT_MAC, BSSID, "DEMO-SSID", "DEMO-AP"):
            self.assertNotIn(sensitive, serialized)
        d09 = next(c for c in frame["cli_capabilities"] if c["id"] == "D09")
        self.assertEqual((d09["implementation"], d09["configured"], d09["observation"]),
                         ("protected_detail", True, "parsed_response"))
        # Expiry withdraws observations cleanly.
        self.now += 181
        self.assertEqual(w.protection_frame()["client_trail_evidence"]["observed_targets"], 0)

    def test_default_off_safe_mode_and_denial_latch(self):
        for kwargs in ({"enabled": False}, {"mode": "safe"}):
            with self.subTest(**kwargs):
                w = self.worker(**kwargs)
                self.assertIsNone(w.tick())
        self.session.responses[COMMAND] = "% Permission denied"
        denied = self.worker()
        r = denied.tick()
        self.assertEqual((r.command, r.status), (COMMAND, "permission_denied"))
        self.assertIn(COMMAND, denied.detail_disabled)


if __name__ == "__main__":
    unittest.main()
