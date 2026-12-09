"""Bounded D03/D07 pairs sharing the normal selected-detail time slots."""
import unittest

from awqm.client_trail import COMMAND as TRAIL
from awqm.cluster_history import COMMAND as HISTORY
from test_arm_history import LEGACY
from test_automatic_selected_detail import AutomaticDetailFixture
from test_client_trail import fixture as trail, MAC as CLIENT
from test_cluster_history import A, fixture as history
from test_live_ap_ports import KEY
from test_live_monitor_ap import fixture as monitor
from test_live_rf_summary import fixture as rf
from test_radio_stats import FIXTURE


class PairedSampleTests(AutomaticDetailFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        w = self.worker
        target = w.latest["show ap association"].data[0]["client_mac"]
        w.session.responses.update({w.rf_summary.command: rf(), w.arm_history.command: LEGACY,
                                    w.radio_stats.command: FIXTURE, w.monitor_ap_list.command: monitor(),
                                    HISTORY: history(A), TRAIL: trail().replace(CLIENT, target)})
        w.retain_selected_history = True

    def advance(self, seconds):
        w = self.worker
        self.now += seconds
        for name in tuple(w.latest):
            self.change(name, observed_at=self.now)
        w.schedule.due = {name: self.now + 1000 for name in w.schedule.polls}
        w.schedule.protection.cpu(20, self.now)

    def test_pairs_complete_within_comparison_window_and_every_path_runs(self):
        w = self.worker
        expected = [w.ap_ports.command, w.ap_ports.command, w.rf_summary.command, w.arm_history.command,
                    w.radio_stats.command, w.radio_stats.command, w.monitor_ap_list.command, HISTORY, TRAIL]
        for n, cmd in enumerate(expected):
            if n:
                self.advance(59)
                self.assertIsNone(w.tick())
                self.advance(2)
            reading = w.tick()
            self.assertEqual((reading.command, reading.status), (cmd, "success"))
            if n in (1, 5):
                path = w.ap_ports if n == 1 else w.radio_stats
                target = next(iter(path.records))
                obs = path.validated_observation(w, target, KEY, self.now)
                self.assertEqual(obs["previous_received_at"], self.now - 61)
                self.assertIsNotNone(reading.selected_receipt)

    def test_late_pair_relinquishes_priority(self):
        w = self.worker
        self.assertEqual(w.tick().command, w.ap_ports.command)
        self.advance(121)
        self.assertEqual(w.tick().command, w.rf_summary.command)

    def test_changed_owner_blocks_second_attempt(self):
        w = self.worker
        self.assertEqual(w.tick().command, w.ap_ports.command)
        self.advance(60)
        cmd = "show ap database long"
        self.change(cmd, data=[dict(w.latest[cmd].data[0], switch_ip="198.51.100.9")])
        w.tick()
        self.assertEqual(sum(call[0] == w.ap_ports.command for call in w.session.calls), 1)
