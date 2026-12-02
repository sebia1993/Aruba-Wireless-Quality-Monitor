"""Synthetic-only checks across the same observation, its safe report and the desktop."""
import json
import threading
import unittest
from unittest.mock import patch

from awqm.cli_response import ParseDiagnostics, sanitize_diagnostics
from awqm.device_monitor import DeviceMonitor, _ObservationHistory
from awqm.diagnostic import collect_controller, collect_readings
from awqm.local_capture import CaptureStore
from tools.fixtures.fixture_session import FixtureSession
from test_device_monitor import profile


RADIO = "show ap radio-summary"


class ObservationTests(unittest.TestCase):
    def test_public_structure_never_restores_private_layout_from_old_snapshots(self):
        old = ParseDiagnostics(command_key=RADIO, structure={
            "columns": ["Band", "private-site"], "dash_starts": [0, 36], "segment_count": 2,
            "header_line": "private-site", "first_row": [{"length": 17, "pattern": "MAC"}],
            "block_layouts": [{"columns": ["private-site"], "dash_starts": [3]}],
            "exception": "private-site", "raw": "private-site", "local_path": "private-site",
        }).to_dict()
        public = sanitize_diagnostics(old)["structure"]
        self.assertEqual(public["columns"], ["Band", "UNKNOWN_HEADER"])
        self.assertEqual(public["unknown_header_count"], 1)
        for key in ("dash_starts", "first_row", "block_layouts", "header_line"):
            self.assertNotIn(key, public)
        self.assertNotIn("private-site", json.dumps(public))

    def test_partial_radio_cannot_publish_or_replace_a_complete_table(self):
        session = FixtureSession(1)
        monitor = DeviceMonitor(lambda *args: session)
        self.addCleanup(monitor.close)
        history = _ObservationHistory()
        with patch.object(monitor, "_publish"):
            previous = monitor._poll(profile(), session, threading.Event(), True, history)
            full = session.responses[RADIO]
            session.responses[RADIO] = full.replace("-96/ 24/ 2", "bad/ 24/ 2")
            self.assertNotEqual(full, session.responses[RADIO])
            partial = monitor._poll(profile(), session, threading.Event(), True, history)
        old_rows = previous["tables"]["Radio"][1]
        new_rows = partial["tables"]["Radio"][1]
        self.assertEqual([r[:9] for r in new_rows], [r[:9] for r in old_rows])
        self.assertTrue(all("이전 값" in r[9] for r in new_rows))
        self.assertIsNone(collect_controller("fixture", session).snapshot)


    def test_targeted_detail_needs_same_run_verified_ap_and_cpu(self):
        from tools.fixtures.fixture_session import fixtures
        from test_table_v2_client_neighbors import fixed_table, NEIGHBOR_88

        selected, values = fixtures(1)
        command = "show ap arm neighbors"
        values[command] = fixed_table("ARM Neighbors", list(NEIGHBOR_88), [NEIGHBOR_88])

        class SelectedSession:
            def __init__(self, responses):
                self.responses = responses
                self.calls = []

            def run(self, name, *, target=None, **options):
                self.calls.append((name, target))
                return self.responses[name]

        for name, cpu, count in ((selected, values["show cpuload"], 1),
                                 ("unobserved", values["show cpuload"], 0),
                                 (selected, "user 72%, system 8%, idle 20%", 0)):
            with self.subTest(name=name, cpu=cpu):
                store = CaptureStore()
                self.addCleanup(store.close)
                capture = store.start("device", "0"*64)
                session = SelectedSession(values | {"show cpuload": cpu})
                _, _, outcomes = collect_readings(session, capture=capture, detail=(command, name))
                self.assertEqual(sum(c == command for c, _ in session.calls), count)
                if count:
                    self.assertIn((command, selected), session.calls)
                    self.assertEqual(outcomes[-1]["status"], "parsed")
                    self.assertEqual(outcomes[-1]["run_id"], capture.run_id)
                    self.assertNotIn(selected, json.dumps(outcomes[-1]))
