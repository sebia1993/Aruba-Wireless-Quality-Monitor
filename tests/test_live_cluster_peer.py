"""Protected C08/C09/C11 synthetic worker/manifest and redacted projection regressions."""
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from awqm.cluster import MEMBERSHIP
from awqm.cluster_history import COMMAND as HISTORY
from awqm.cluster_peer_observations import HEARTBEAT, VLAN_PROBE
from awqm.collector import BASE_COMMANDS, command
from awqm.jobs import DETAIL_COMMANDS
from awqm.live_cluster_peer import (
    CHECKS, CONTRACT, TARGET_TOKEN, ClusterPeerApproval, load_cluster_peer_approvals,
)
from awqm.worker import ControllerWorker
from test_cluster import membership
from test_cluster_history import A as HIST_A, B as HIST_B, fixture as history_fixture
from test_cluster_peer_observations import HB_ROW, VP_ROW, hb, vp
from test_live_ap_ports import KEY, Session, radio_approval


def cluster_approval(commands=(HISTORY, HEARTBEAT, VLAN_PROBE)):
    return ClusterPeerApproval("w1", "tag-w1", 950, 1900, tuple(commands))


class ClusterPeerManifestTests(unittest.TestCase):
    def test_default_off_strict_scope_and_explicit_command_token(self):
        with tempfile.TemporaryDirectory() as root:
            cfg = SimpleNamespace(root=Path(root), site="fixture")
            (cfg.root / "config").mkdir()
            path = cfg.root / "config/cluster-peer-validation.json"
            radios = {"w1": radio_approval()}
            self.assertEqual(load_cluster_peer_approvals(cfg, radios, 1000), {})
            row = {"controller": "w1", "radio_tag": "tag-w1", "approved_at": 950, "valid_until": 1900,
                   "reviewed_by": "fixture", "checks": {k: True for k in CHECKS},
                   "commands": ["C08", "C09", "C11"]}
            doc = {"version": 1, "enabled": True, "site": "fixture", "contract": CONTRACT, "controllers": [row]}
            path.write_text(json.dumps(doc), encoding="utf-8")
            loaded = load_cluster_peer_approvals(cfg, radios, 1000)
            self.assertEqual(loaded["w1"], cluster_approval((HISTORY, HEARTBEAT, VLAN_PROBE)))
            for invalid in ({**doc, "contract": "other"},
                            {**doc, "controllers": [{**row, "checks": {}}]},
                            {**doc, "controllers": [{**row, "commands": []}]},
                            {**doc, "controllers": [{**row, "commands": ["C10"]}]},
                            {**doc, "controllers": [{**row, "commands": ["C08", "C08"]}]},
                            {**doc, "controllers": [{**row, "valid_until": 2001}]}):
                path.write_text(json.dumps(invalid), encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_cluster_peer_approvals(cfg, radios, 1000)
            for cmd in (HISTORY, HEARTBEAT, VLAN_PROBE):
                self.assertNotIn(cmd, BASE_COMMANDS)
                self.assertNotIn(cmd, DETAIL_COMMANDS)
                with self.assertRaises(ValueError):
                    command(cmd)
                self.assertEqual(command(cmd, TARGET_TOKEN), cmd)


class ClusterPeerWorkerTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000
        self.session = Session()
        self.session.responses[MEMBERSHIP] = membership("w1")
        self.session.responses[HISTORY] = history_fixture(HIST_A, HIST_B)
        self.session.responses[HEARTBEAT] = hb(HB_ROW)
        self.session.responses[VLAN_PROBE] = vp(VP_ROW)
        key = patch("awqm.worker.fingerprint", return_value=KEY)
        self.mock_key = key.start()
        self.addCleanup(key.stop)

    def worker(self, *, enabled=True, enable_cluster=True, mode="standard"):
        w = ControllerWorker("w1", lambda: self.session, lambda: self.now, lambda: self.now,
                             mode=mode, field_approval=radio_approval(), live_detail=True,
                             enable_cluster=enable_cluster,
                             cluster_peer_approval=cluster_approval() if enabled else None)
        self.addCleanup(w.close)
        for _ in range(len(w.schedule.polls)):
            if not any(self.now >= w.schedule.due[p]
                       for p in w.schedule.polls if p not in ("show lc-cluster load distribution ap", "show lc-cluster load distribution client")):
                break
            self.assertEqual(w.tick().status, "success")
        return w

    def advance(self, w, seconds):
        self.now += seconds
        for cmd in tuple(w.latest):
            w.latest[cmd] = w.outcomes[cmd] = replace(w.latest[cmd], observed_at=self.now)
        w.schedule.due = {k: self.now + 1000 for k in w.schedule.polls}
        w.schedule.protection.cpu(20, self.now)

    def test_worker_collects_c08_c09_c11_and_redacts_peer_ips(self):
        w = self.worker()
        seen = []
        for step in range(3):
            if step:
                self.advance(w, 60)
            reading = w.tick()
            self.assertIsNotNone(reading)
            self.assertEqual(reading.status, "success")
            seen.append(reading.command)
        self.assertEqual(set(seen), {HISTORY, HEARTBEAT, VLAN_PROBE})
        frame = w.protection_frame()
        evidence = frame["cluster_peer_evidence"]
        self.assertTrue(evidence["configured"])
        self.assertEqual(evidence["approved_commands"], ["C08", "C09", "C11"])
        obs = evidence["observations"]
        self.assertEqual(obs["C08"]["row_count"], 2)
        self.assertEqual(obs["C08"]["status_counts"], {"CONNECTED": 1, "DISCONNECTED": 1})
        self.assertEqual(obs["C09"]["row_count"], 1)
        self.assertEqual(obs["C09"]["nonzero_missed_rows"], 1)
        self.assertEqual(obs["C11"]["row_count"], 1)
        self.assertEqual(obs["C11"]["connection_label_counts"], {"L2 Conn": 1})
        serialized = json.dumps(evidence)
        for sensitive in ("192.0.2.1", "192.0.2.2", "Tue Jan", "03:04:05"):
            self.assertNotIn(sensitive, serialized)
        caps = {c["id"]: c for c in frame["cli_capabilities"]}
        for cid in ("C08", "C09", "C11"):
            self.assertEqual((caps[cid]["implementation"], caps[cid]["configured"], caps[cid]["observation"]),
                             ("protected_detail", True, "parsed_response"))
        # Expiry withdraws observations cleanly.
        self.now += 181
        self.assertEqual(w.protection_frame()["cluster_peer_evidence"]["observations"], {})

    def test_default_off_safe_mode_cluster_disabled_and_denial_latch(self):
        for kwargs in ({"enabled": False}, {"enable_cluster": False}, {"mode": "safe"}):
            with self.subTest(**kwargs):
                w = self.worker(**kwargs)
                self.assertIsNone(w.tick())
        self.session.responses[HISTORY] = "% Permission denied"
        denied = self.worker()
        r = denied.tick()
        self.assertEqual((r.command, r.status), (HISTORY, "permission_denied"))
        self.assertIn(HISTORY, denied.detail_disabled)


if __name__ == "__main__":
    unittest.main()
