"""Protected D06 synthetic worker/manifest and redacted admin projection regressions."""
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from awqm.collector import BASE_COMMANDS, command
from awqm.cli_response import CliReply, ReceiveEvidence
from awqm.ssh_shell import ShellSession
from test_cli_response import InteractiveChannel
from test_scheduler import Clock, Transport
from awqm.jobs import DETAIL_COMMANDS
from awqm.live_monitor_ap import CHECKS, CONTRACT, load_monitor_approvals
from awqm.monitor_ap_list import COMMAND
from awqm.live_rf_summary import RFSummary
from awqm.live_radio_stats import RadioStats
from test_radio_stats import FIXTURE as RADIO_STATS_FIXTURE
from test_arm_rf_summary import ROW as RF_ROW, HEADER as RF_HEADER, capture as rf_capture
from test_monitor_ap_list import ROW, BLANK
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

    def worker(self, *, enabled=True, mode="standard", enable_bss=False):
        w = ControllerWorker("w1", lambda: self.session, lambda: self.now, lambda: self.now,
                             mode=mode, field_approval=radio_approval(), live_detail=True, enable_bss=enable_bss,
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

    def radio(self, w):
        return w.protection_frame()["monitor_ap_list_evidence"]["rows"][0]["trigger_radios"][0]

    def refresh(self, w, elapsed):
        self.now += elapsed
        for cmd in w.latest:
            self.change(w, cmd, observed_at=self.now)
        w.schedule.due = {k: self.now + 1000 for k in w.schedule.polls}
        w.schedule.protection.cpu(20, self.now)

    def set_rows(self, *rows):
        self.session.responses[COMMAND] = monitor_fixture(rows).replace(MONITOR_AP, AP)

    def test_snapshot_alias_repeat_and_break_on_failed_attempt(self):
        w = self.worker()
        self.assertEqual(w.tick().status, "success")
        observed = self.radio(w)
        candidate = observed["candidates"][0]
        self.assertEqual((observed["radio_id"], observed["channel"], observed["utilization_pct"],
                          observed["radio_received_at"], observed["tx_pct"]), (0, 44, 94, 1000, None))
        self.assertIsNone(observed["rf_detail_received_at"])
        self.assertFalse(observed["infrastructure_inventory_available"])
        self.assertFalse(candidate["previous_match"])
        self.assertFalse({"bssid", "essid"} & candidate.keys())
        self.assertRegex(candidate["candidate_id"], r"^[a-f0-9]{16}$")
        self.assertNotIn("DEMO-SSID", repr(w.monitor_ap_list.records))
        # Newly refreshed RF metadata cannot rewrite the older survey.
        self.refresh(w, 60)
        cmd = "show ap radio-summary"
        self.change(w, cmd, data=[dict(r, utilization=88) if r["band"] == "5GHz" else r
                                  for r in w.latest[cmd].data])
        self.assertEqual(self.radio(w), observed)
        self.refresh(w, 120)
        self.assertEqual(w.tick().status, "success")
        current = self.radio(w)
        self.assertEqual((current["radio_received_at"], current["utilization_pct"]), (1180, 88))
        self.assertEqual(current["candidates"][0]["candidate_id"], candidate["candidate_id"])
        self.assertTrue(current["candidates"][0]["previous_match"])
        self.refresh(w, 180)
        self.session.responses[COMMAND] = "partial survey"
        self.assertEqual(w.tick().status, "parse_error")
        self.assertEqual(w.protection_frame()["monitor_ap_list_evidence"]["rows"], [])
        self.refresh(w, 180)
        self.set_rows(ROW)
        self.assertEqual(w.tick().status, "success")
        self.assertFalse(self.radio(w)["candidates"][0]["previous_match"])

    def test_local_bss_inventory_positive_match_and_unknown_width(self):
        w = self.worker(enable_bss=True)
        local = "02:ff:00:01:00:01"
        extra = ROW.replace("02:00:00:00:00:01", local).replace("DEMO-SSID", "SAME")
        self.set_rows(ROW.replace("44E", "36E"), extra, BLANK)
        cmd = "show ap radio-summary"
        self.change(w, cmd, data=[dict(r, width=None, mode="AP:44E+149E") if r["band"] == "5GHz" else r
                                  for r in w.latest[cmd].data])
        self.assertEqual(w.tick().status, "success")
        observed = self.radio(w)
        self.assertTrue(observed["infrastructure_inventory_available"])
        self.assertIsNone(observed["width_mhz"])
        self.assertEqual(observed["candidate_count"], 1)
        self.assertEqual(observed["candidates"][0]["relationship"], "overlapping")
        self.assertIsNone(observed["candidates"][0]["overlap_mhz"])
        self.assertGreaterEqual(observed["summary"]["managed"], 1)

    def test_site_inventory_counts_and_stale_other_wlc_exclusion(self):
        from awqm.worker import Reading

        w = self.worker()
        peer = ControllerWorker("another-cluster-wlc", lambda: Session())
        peer.session = Session()
        self.addCleanup(peer.close)
        w.identity_peers = (w, peer)
        cmd = "show ap bss-table"
        reading = Reading(cmd, "success", self.now, data=[{"bssid": ROW.split()[0]}],
                          generation=peer.generation)
        peer.latest[cmd] = peer.outcomes[cmd] = reading
        with peer.lock:  # Site classification must not lock or poll the peer.
            self.assertEqual(w.tick().status, "success")
        radio = self.radio(w)
        self.assertEqual((radio["inventory_wlc_count"], radio["inventory_expected_wlcs"]), (1, 2))
        self.assertEqual(radio["candidate_count"], 0)
        self.assertGreaterEqual(radio["summary"]["managed"], 1)
        self.refresh(w, 331)
        self.assertEqual(w.tick().status, "success")
        radio = self.radio(w)
        self.assertEqual((radio["inventory_wlc_count"], radio["inventory_expected_wlcs"]), (0, 2))
        self.assertEqual(radio["candidate_count"], 1)
        self.assertEqual(peer.session.calls, [])

    def test_peer_inventory_replaced_while_reading_is_not_accepted(self):
        from awqm.worker import Reading

        w = self.worker()
        peer = ControllerWorker("another-cluster-wlc", lambda: Session())
        peer.session = Session()
        self.addCleanup(peer.close)
        w.identity_peers = (w, peer)
        cmd = "show ap bss-table"

        def replaced_rows():
            peer.outcomes[cmd] = Reading(cmd, "parse_error", self.now, generation=peer.generation)
            yield {"bssid": ROW.split()[0]}

        old = Reading(cmd, "success", self.now, data=replaced_rows(), generation=peer.generation)
        peer.latest[cmd] = peer.outcomes[cmd] = old
        self.assertEqual(w.tick().status, "success")
        radio = self.radio(w)
        self.assertEqual((radio["candidate_count"], radio["inventory_wlc_count"]), (1, 0))

    def test_distinct_trigger_radios_and_uncertain_tick(self):
        w = self.worker()
        self.set_rows(ROW, ROW.replace("02:00:00:00:00:01", "02:00:00:00:11:22")
                      .replace("5GHz/44E/80MHz", "2.4GHz/6/20MHz").replace("0/0 open", "0/4 open"))
        cmd = "show ap radio-summary"
        self.change(w, cmd, data=[dict(r, noise=-76) for r in w.latest[cmd].data])
        self.assertEqual(w.tick().status, "success")
        self.refresh(w, 180)
        self.assertEqual(w.tick().status, "success")
        rows = w.protection_frame()["monitor_ap_list_evidence"]["rows"][0]["trigger_radios"]
        self.assertEqual([(r["radio_id"], r["candidate_count"]) for r in rows], [(0, 1), (1, 1)])
        self.assertTrue(rows[0]["candidates"][0]["previous_match"])
        self.assertFalse(rows[1]["candidates"][0]["previous_match"])

    def test_separate_airtime_receipt_is_bound_to_approved_source_and_time(self):
        w = self.worker()
        path = RFSummary(approval())
        w.rf_summary = path
        self.session.responses[path.command] = rf_capture(
            "5GHz " + RF_ROW.replace("36 ", "44 ", 1), header="phy-type " + RF_HEADER)
        self.assertEqual(w.tick().command, path.command)
        self.refresh(w, 60)
        self.assertEqual(w.tick().command, COMMAND)
        radio = self.radio(w)
        self.assertEqual((radio["rf_detail_source"], radio["rf_detail_received_at"], radio["tx_pct"],
                          radio["rx_pct"], radio["radio_received_at"]), ("D04", 1000, 2, 3, 1060))
        w.detail_disabled.add(path.command)
        self.assertIsNone(self.radio(w)["tx_pct"])

    def test_d03_matches_physical_radio_and_does_not_fill_missing_rx(self):
        w = self.worker()
        stats = w.radio_stats = RadioStats(approval())
        self.session.responses[stats.command] = RADIO_STATS_FIXTURE
        self.assertEqual(w.tick().command, stats.command)
        self.refresh(w, 60)
        self.assertEqual(w.tick().command, COMMAND)
        detail = self.radio(w)
        self.assertEqual((detail["rf_detail_source"], detail["rf_detail_received_at"], detail["tx_pct"],
                          detail["rx_pct"]), ("D03", 1000, 3, None))
        self.refresh(w, 61)
        self.assertIsNone(self.radio(w)["tx_pct"])

    def test_stale_airtime_cannot_be_relabelled_against_new_survey(self):
        w = self.worker()
        stats = w.radio_stats = RadioStats(approval())
        self.session.responses[stats.command] = RADIO_STATS_FIXTURE
        self.assertEqual(w.tick().command, stats.command)
        self.refresh(w, 91)
        self.assertEqual(w.tick().command, COMMAND)
        item = self.radio(w)
        self.assertIsNone(item["rf_detail_source"])
        self.assertIsNone(item["tx_pct"])

    def test_shell_wire_echo_and_receive_boundaries_through_worker(self):
        wire = command(COMMAND, AP)
        body = fixture().split("\n", 1)[1].strip()
        prompt = "(LAB-WLC) [mynode] #"
        for received, expected, closed, disabled in (
            (wire + "\n" + body + "\n" + prompt, "success", False, False),
            (prompt + wire + "\n" + body + "\n" + prompt, "success", False, False),
            (body + "\n" + prompt, "withheld", False, False),
            (wire + "\n" + body, "transport_error", True, False),
            (command(COMMAND, "WRONG-AP") + "\n" + body + "\n" + prompt, "transport_error", True, False),
            ("% Permission denied\n" + prompt, "withheld", False, False),
            (wire + "\n% Permission denied\n" + prompt, "permission_denied", False, True),
        ):
            with self.subTest(expected=expected, initial=received[:45]):
                w = self.worker()
                clock = Clock()
                channel = InteractiveChannel([prompt.encode()], {
                    "no paging\n": [("no paging\r\n" + prompt).encode()],
                    wire + "\n": [received.replace("\n", "\r\n").encode()],
                })
                shell = ShellSession(Transport(channel), clock.now, clock.sleep)
                self.addCleanup(shell.close)
                shell.open()
                w.session = shell
                self.assertEqual(w.tick().status, expected)
                self.assertEqual(channel.sent, ["no paging\n", wire + "\n"])
                self.assertEqual(channel.closed, closed)
                self.assertEqual(COMMAND in w.detail_disabled, disabled)
                self.assertEqual(bool(w.protection_frame()["monitor_ap_list_evidence"]["rows"]),
                                 expected == "success")
                self.assertTrue(w.schedule.protection.history[-1][2])
                self.assertGreater(w.selected_detail_next, self.now)
                self.assertFalse(shell.lock.locked())

    def test_structured_reply_requires_exact_target_metadata(self):
        wire = command(COMMAND, AP)
        body = fixture().split("\n", 1)[1].strip()
        evidence = ReceiveEvidence(COMMAND, "ssh", sequence=1, received_bytes=700,
                                   prompt_status="matched", echo_status="matched")
        for ev, matched in (
            (evidence, command(COMMAND, "OTHER")),
            (evidence, None),
            (replace(evidence, command_key="show ap bss-table"), wire),
            (replace(evidence, prompt_status="absent"), wire),
            (replace(evidence, echo_status="absent"), wire),
            (replace(evidence, received_bytes=None), wire),
            (replace(evidence, sequence=None), wire),
            (replace(evidence, source="legacy"), None),
        ):
            with self.subTest(matched=matched, ev=ev):
                w = self.worker()
                with patch.object(self.session, "run_response", create=True,
                                  return_value=CliReply(fixture() if ev.source == "legacy" else body, ev, matched)) as run:
                    self.assertEqual(w.tick().status, "withheld")
                    run.assert_called_once_with(COMMAND, target=AP, timeout=10, idle_timeout=10)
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
