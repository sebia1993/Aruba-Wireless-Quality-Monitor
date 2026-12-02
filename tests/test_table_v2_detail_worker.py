"""Detailed CLI jobs must publish their parse results without retaining the target."""
import json
import unittest
from unittest.mock import patch

from awqm.cli_response import CliReply, ReceiveEvidence
from awqm.live_neighbors import COMMAND as NEIGHBORS
from test_client import fixture as client_fixture
from test_rf_neighbors import fixture as neighbor_fixture
from test_worker import setup


class DetailWorkerDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.clock, self.session, self.worker = setup()
        self.addCleanup(self.worker.close)
        for _ in range(5):
            self.assertEqual(self.worker.tick().status, "success")
        self.calls = []

    def collect(self, command, target, raw):
        def respond(name, *, target=None, timeout=30, idle_timeout=10):
            self.calls.append((name, target, timeout, idle_timeout))
            return CliReply(raw, ReceiveEvidence(name, source="ssh", prompt_status="matched",
                                                  received_bytes=len(raw.encode()), elapsed_ms=4))

        self.session.run_response = respond
        self.worker.submit_detail("req-" + str(len(self.calls)), command, target)
        # Neighbor admission has separate field-approval tests. Isolate delivery
        # of the resulting observation to the command matrix for both commands.
        with patch.object(self.worker, "_live_detail_allowed", return_value=True), \
             patch.object(self.worker, "_detail_target", return_value=True):
            reading = self.worker.tick()
        self.assertEqual(self.calls[-1], (command, target, 10, 10))
        row, = (r for r in self.worker.protection_frame()["cli_capabilities"] if r["command"] == command)
        serialized = json.dumps([self.worker.detail_outcomes, row])
        for private in (target, "Demo SSID", "02:00:00:00:01:01", "02:00:00:00:00:01", "private-label"):
            self.assertNotIn(private, serialized)
        return reading, row

    def test_client_success_then_incomplete_header_keeps_previous_success_time(self):
        command = "show ap debug client-table"
        reading, row = self.collect(command, "private-client-target", client_fixture())
        self.assertEqual(reading.status, "success")
        self.assertEqual(row["observation"], "parsed_response")
        self.assertEqual(row["diagnostics"]["source_kind"], "ssh")
        self.assertEqual(row["diagnostics"]["structure"]["parsed_rows"], 1)
        self.clock.t += 1
        reading, row = self.collect(command, "private-client-target", "Client Table\n------------\nprivate-label")
        self.assertEqual(reading.status, "parse_error")
        self.assertEqual(row["reason_code"], "TABLE_HEADER_UNRECOGNIZED")
        self.assertEqual(row["diagnostics"]["structure"]["reason_code"], "NO_DASH_LINE_FOUND")
        self.assertEqual(row["diagnostics"]["last_success_at"], 0)
        self.assertEqual(len(self.calls), 2)

    def test_neighbor_header_failure_reports_structure_only_for_current_generation(self):
        raw = neighbor_fixture().replace("phy-type", "bad-type")
        _, row = self.collect(NEIGHBORS, "02:00:00:00:07:99", raw)
        self.assertEqual(row["observation"], "parse_error")
        self.assertEqual(row["diagnostics"]["structure"]["reason_code"], "HEADER_MISMATCH")
        self.assertIn("UNKNOWN", row["diagnostics"]["structure"]["columns"])
        self.assertNotIn("bad-type", json.dumps(row))
        self.assertEqual(len(self.calls), 1)
        self.worker.generation += 1
        stale, = (r for r in self.worker.protection_frame()["cli_capabilities"] if r["command"] == NEIGHBORS)
        self.assertIsNone(stale["diagnostics"])

    def test_legacy_adapter_cannot_drop_the_detail_target_and_run_a_broader_query(self):
        command = "show ap debug client-table"
        self.worker.submit_detail("legacy-scope", command, "DEMO-AP")
        reading = self.worker.tick()
        self.assertEqual(reading.status, "transport_error")
        self.assertNotIn(command, self.session.calls)
