"""Automatic selected CLI targets on synthetic authenticated controller frames."""
from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from awqm.cluster import MEMBERSHIP, AP_LOAD, CLIENT_LOAD
from awqm.live_ap_ports import PortApproval
from awqm.live_client_trail import ClientTrailApproval
from awqm.live_cluster_peer import ClusterPeerApproval, COMMAND_IDS
from awqm.worker import ControllerWorker
from test_cluster import membership
from test_live_ap_ports import AP, KEY, MAC, Session, bind_ap, radio_approval


class AutomaticDetailFixture:
    def setUp(self):
        self.now = 1000
        session = Session()
        session.responses[MEMBERSHIP] = membership("w1")
        key = patch("awqm.worker.fingerprint", return_value=KEY)
        key.start()
        self.addCleanup(key.stop)
        radio = replace(radio_approval(), tag="auto:w1")
        auto = PortApproval(radio.tag, 950, 1900, None)
        w = self.worker = ControllerWorker(
            "w1", lambda: session, lambda: self.now, lambda: self.now, mode="standard",
            field_approval=radio, live_detail=True, enable_cluster=True, port_approval=auto, rf_approval=auto,
            arm_approval=auto, stats_approval=auto, monitor_approval=auto,
            client_trail_approval=ClientTrailApproval("w1", radio.tag, 950, 1900, None),
            cluster_peer_approval=ClusterPeerApproval("w1", radio.tag, 950, 1900, tuple(COMMAND_IDS.values())))
        self.addCleanup(w.close)
        for _ in set(w.schedule.polls) - {AP_LOAD, CLIENT_LOAD}:
            self.assertEqual(w.tick().status, "success")
        self.aps = (w.ap_ports, w.rf_summary, w.arm_history, w.radio_stats, w.monitor_ap_list)

    def change(self, command, **changes):
        w = self.worker
        w.latest[command] = w.outcomes[command] = replace(w.latest[command], **changes)

    def select(self, path, key=KEY):
        return path.select(self.worker, key, self.now, self.now)


class AutomaticSelectedDetailTests(AutomaticDetailFixture, unittest.TestCase):
    def test_all_ap_paths_revalidate_local_owner_and_binding(self):
        w = self.worker
        for path in self.aps:
            target, context = self.select(path)
            self.assertEqual(target[:2], (AP, bind_ap(MAC)))
            self.assertEqual(context, path.context(w, target, KEY, self.now))
            self.assertIsNone(self.select(path, "changed-key"))
        self.assertEqual(w.tick().status, "success")
        self.assertIsNone(w.tick())  # one combined detail attempt per minute
        self.assertEqual(len(w.ap_ports.project(w, KEY, self.now)["rows"]), 1)
        cmd = "show ap database long"
        self.change(cmd, data=[dict(w.latest[cmd].data[0], switch_ip="198.51.100.9")])
        for path in (*self.aps, w.client_trail_obs):
            self.assertIsNone(self.select(path))
        self.assertFalse(w.ap_ports.project(w, KEY, self.now)["rows"])

    def test_automatic_peer_and_trail_require_current_version_and_fingerprint(self):
        w = self.worker
        for path in (w.cluster_peer_obs, w.client_trail_obs):
            self.assertIsNotNone(self.select(path))
            self.assertIsNone(self.select(path, "wrong-key"))
        self.change("show version", generation=0)
        for path in (*self.aps, w.cluster_peer_obs, w.client_trail_obs):
            self.assertIsNone(self.select(path))

    def test_trail_rotates_only_unique_active_claims_and_redacts_identity(self):
        w, cmd = self.worker, "show ap association"
        path, rows = w.client_trail_obs, w.latest[cmd].data
        seen = set()
        for _ in range(len(rows)):
            target, ctx = self.select(path)
            seen.add(target)
            path.begin(target, self.now)
            path.record(target, ctx, self.now, dict(row_count=1, deauth_count=0, alert_count=0,
                                                   mobility_count=0, target_row_matched=True))
            summary = path.project(w, KEY, self.now)
            self.assertLessEqual(summary["selected_count"], 5)
            self.assertEqual(summary["observed_targets"], 1)
            self.assertNotIn(target, json.dumps(summary))
            self.now += 180
            for name in tuple(w.latest):
                self.change(name, observed_at=self.now)
            w.field_approval = replace(w.field_approval, valid_until=5000)
            path.approval = replace(path.approval, valid_until=5000)
        self.assertEqual(seen, {r["client_mac"] for r in rows})
        self.change(cmd, data=[rows[0], rows[0], dict(rows[1], active=False)])
        self.assertIsNone(self.select(path))
        self.change(cmd, data=rows, observed_at=self.now-151)
        self.assertIsNone(self.select(path))
        self.assertEqual(path.project(w, KEY, self.now)["observed_targets"], 0)

    def test_missing_or_ambiguous_binding_never_produces_a_target(self):
        w, cmd = self.worker, "show ap active details"
        self.change(cmd, data=w.latest[cmd].data * 2)
        for path in (*self.aps, w.client_trail_obs):
            self.assertIsNone(self.select(path))

    def test_large_inventory_rotates_without_discarding_fresh_evidence(self):
        w = self.worker
        for cmd in ("show ap active details", "show ap database long"):
            template = w.latest[cmd].data[0]
            rows = [dict(template, name=f"DEMO-AP-{idx:03d}", ip=f"192.0.2.{10+idx}",
                         mac=f"02:00:00:00:00:{idx:02x}") for idx in range(1, 10)]
            self.change(cmd, data=rows)
        path = w.ap_ports
        self.assertEqual(w.tick().status, "success")
        self.now += 60
        self.assertNotEqual(self.select(path)[0][0], AP)
        self.assertEqual(path.project(w, KEY, self.now)["rows"][0]["ap_name"], AP)
        seen = {AP}
        for _ in range(8):
            target, _ = self.select(path)
            seen.add(target[0])
            path.begin(target, self.now)
            self.assertLessEqual(len(path.targets), 5)
            self.now += 60
            for name in tuple(w.latest):
                self.change(name, observed_at=self.now)
        self.assertEqual(len(seen), 9)

    def test_automatic_trail_is_withdrawn_on_roam_or_changed_radio_key(self):
        w, cmd = self.worker, "show ap association"
        path = w.client_trail_obs
        target, ctx = self.select(path)
        claims = [dict(row, bssid="02:aa:bb:cc:dd:ef") for row in w.latest[cmd].data]
        self.change(cmd, data=claims)
        self.assertNotEqual(ctx, path.context(w, target, KEY, self.now))
        path.approval = replace(path.approval, targets=(target,))
        self.assertIsNone(path.context(w, target, "wrong-key", self.now))

    def test_default_peer_selection_also_checks_a_site_pinned_radio(self):
        w = self.worker
        w.field_approval = radio_approval()
        peer = w.cluster_peer_obs
        peer.approval = replace(peer.approval, radio_tag=w.field_approval.tag, automatic=True)
        self.assertIsNotNone(self.select(peer))
        self.assertIsNone(self.select(peer, "changed-key"))

    def test_all_four_automatic_receipts_survive_worker_capture(self):
        from test_live_rf_summary import fixture
        from test_arm_history import LEGACY
        from test_radio_stats import FIXTURE
        w = self.worker
        w.session.responses.update({w.rf_summary.command: fixture(), w.arm_history.command: LEGACY,
                                    w.radio_stats.command: FIXTURE})
        w.retain_selected_history = True
        for path in (w.ap_ports, w.ap_ports, w.rf_summary, w.arm_history, w.radio_stats, w.radio_stats):
            with self.subTest(command=path.command):
                w.schedule.due = {name: self.now + 1000 for name in w.schedule.polls}
                w.schedule.protection.cpu(20, self.now)
                for name in tuple(w.latest):
                    self.change(name, observed_at=self.now)
                reading = w.tick()
                self.assertEqual((reading.command, reading.status), (path.command, "success"))
                receipt = reading.selected_receipt
                self.assertIsNotNone(receipt)
                data = json.loads(receipt.payload)
                self.assertEqual(data["ap_binding"], bind_ap(MAC))
                self.assertFalse(data["observation"]["field_validated"])
                self.assertEqual(data["source"], "selected-cli-unvalidated")
                self.assertNotIn(MAC, receipt.payload)
                self.now += 60

    def test_conflicting_first_window_cannot_starve_later_local_targets(self):
        w = self.worker
        for cmd in ("show ap active details", "show ap database long"):
            template = w.latest[cmd].data[0]
            rows = [dict(template, name=f"DEMO-AP-{idx:03d}", ip=f"192.0.2.{10+idx}",
                         mac=f"02:00:00:00:00:{idx:02x}") for idx in range(1, 7)]
            self.change(cmd, data=rows + rows[:5])
        cmd = "show ap association"
        rows = [dict(row, ap_name=f"DEMO-AP-{i:03d}")
                for i, row in enumerate(w.latest[cmd].data[:6], 1)]
        self.change(cmd, data=rows)
        for path, expected in ((w.ap_ports, "DEMO-AP-006"), (w.client_trail_obs, rows[-1]["client_mac"])):
            result = self.select(path)
            if result is None:
                self.now += 60
                result = self.select(path)
            self.assertIsNotNone(result)
            target, _ = result
            self.assertEqual(target[0] if path is w.ap_ports else target, expected)
