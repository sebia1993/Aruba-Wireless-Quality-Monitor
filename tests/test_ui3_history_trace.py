import json
import unittest
from unittest.mock import patch

from awqm.audit import AuditLog
from awqm.desktop_operations import DesktopOperations
from awqm.diagnostic_view import DiagnosticView
from tools.ui3_history_trace import HistoryTrace, observe_synthetic_history


class HistoryTraceTests(unittest.TestCase):
    def test_active_failed_and_bounded_history(self):
        now = [10.0]
        trace = HistoryTrace(lambda: now[0])
        with self.assertRaisesRegex(RuntimeError, "PRIVATE"):
            with trace.observe("audit"):
                now[0] += 2.5
                active, = trace.snapshot()["active"]
                self.assertEqual(active["age_seconds"], 2.5)
                self.assertIsNone(active["ok"])
                raise RuntimeError("PRIVATE")
        snap = trace.snapshot()
        self.assertFalse(snap["active"])
        self.assertFalse(snap["recent"][0]["ok"])
        self.assertNotIn("PRIVATE", json.dumps(snap))
        for _ in range(30):
            with trace.observe("lookup"):
                now[0] += 1
        recent = trace.snapshot()["recent"]
        self.assertEqual(len(recent), 24)
        self.assertTrue(all(row["age_seconds"] == 1 and row["ok"] for row in recent))

    def test_follows_local_history_stages_without_retaining_values(self):
        trace = HistoryTrace()
        response = object()
        audit = object.__new__(AuditLog)
        view = object.__new__(DiagnosticView)
        desktop = object.__new__(DesktopOperations)

        def dispatch(obj, request):
            if request["source"].startswith("/api/history?"):
                audit.record("PRIVATE-USER", "history", "PRIVATE-ID")
                return view.history("PRIVATE-ID", 10, 20)
            return response

        with (patch.object(DesktopOperations, "dispatch", dispatch),
              patch.object(AuditLog, "record", lambda *a, **k: None),
              patch.object(DiagnosticView, "history", lambda *a, **k: response),
              observe_synthetic_history(trace)):
            self.assertIs(desktop.dispatch({"source":"/api/history?id=PRIVATE-ID"}), response)
            self.assertIs(desktop.dispatch({"source":"/api/history.csv?id=PRIVATE-ID"}), response)
            audit.record("PRIVATE-USER", "login")
        value = trace.snapshot()
        self.assertEqual([row["stage"] for row in value["recent"]],
                         ["audit", "lookup_and_store", "desktop_dispatch"])
        self.assertNotIn("PRIVATE", json.dumps(value))
