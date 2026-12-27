import json
import unittest
from threading import Thread
from types import SimpleNamespace
from urllib.request import Request, urlopen
from unittest.mock import patch

from awqm.audit import AuditLog
from awqm.desktop_operations import DesktopOperations
from awqm.desktop_web import desktop_server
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

    def test_correlates_http_response_write_without_logging_request_values(self):
        trace = HistoryTrace()
        source = "/api/history?id=PRIVATE-ID"
        with (patch.object(DesktopOperations, "dispatch", return_value=(200, {"rows": []})),
              observe_synthetic_history(trace),
              desktop_server(0, settings_token="PRIVATE-KEY",
                             devices=SimpleNamespace(operations=object.__new__(DesktopOperations))) as server):
            server_thread = Thread(target=server.serve_forever, daemon=True)
            server_thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                request = Request(base + "/api/desktop/analysis",
                                  data=json.dumps({"source": source}).encode(),
                                  headers={"Origin": base, "X-AWQM-Settings": "PRIVATE-KEY",
                                           "Content-Type": "application/json"})
                with urlopen(request, timeout=3) as result:
                    self.assertEqual(json.load(result), {"rows": []})
            finally:
                server.shutdown()
                server_thread.join()
        rows = trace.snapshot()["recent"]
        self.assertEqual([r["stage"] for r in rows], ["desktop_dispatch", "response_write"])
        self.assertEqual({r["request"] for r in rows}, {trace.label(source)})
        self.assertNotIn("PRIVATE", json.dumps(rows))
        self.assertIsNone(trace.label("/api/history.csv?id=PRIVATE-ID"))

    def test_overview_nested_timing_identifies_slow_stage_without_private_values(self):
        from awqm.local_diagnostics import LocalDiagnostics
        from awqm.operations_capacity import Capacity
        trace = HistoryTrace(include_overview=True)
        desktop = object.__new__(DesktopOperations)
        diagnostics=object.__new__(LocalDiagnostics)
        capacity=object.__new__(Capacity)
        def dispatch(obj, request):
            return obj.overview(None,{})
        def overview(obj, view, filters):
            diagnostics.status()
            diagnostics.overview_snapshot()
            return capacity.report("PRIVATE",show_path=True)
        with (patch.object(DesktopOperations,"dispatch",dispatch),
              patch.object(DesktopOperations,"overview",overview),
              patch.object(LocalDiagnostics,"status",return_value={"root":"PRIVATE"}),
              patch.object(LocalDiagnostics,"overview_snapshot",return_value=({"root":"PRIVATE"}, {})),
              patch.object(Capacity,"report",return_value={"PRIVATE":"PRIVATE"}),
              observe_synthetic_history(trace)):
            desktop.dispatch({"source":"/api/operations/overview?controller=PRIVATE"})
        rows=trace.snapshot()["recent"]
        self.assertEqual([r["stage"] for r in rows],[
            "overview_storage_status","overview_storage_snapshot","overview_capacity","overview_projection","desktop_dispatch"])
        self.assertNotIn("PRIVATE",json.dumps(rows))

    def test_overview_trace_is_opt_in_and_keeps_parameters_private(self):
        source = "/api/operations/overview?controller=PRIVATE-ID"
        self.assertIsNone(HistoryTrace().label(source))
        trace = HistoryTrace(include_overview=True)
        desktop = object.__new__(DesktopOperations)
        def dispatch(obj, request):
            return obj.overview(None, {})
        with (patch.object(DesktopOperations, "dispatch", dispatch),
              patch.object(DesktopOperations, "overview", return_value={"available": True}),
              observe_synthetic_history(trace)):
            self.assertEqual(desktop.dispatch({"source": source}), {"available": True})
        rows = trace.snapshot()["recent"]
        self.assertEqual([r["stage"] for r in rows], ["overview_projection", "desktop_dispatch"])
        self.assertEqual({r["request"] for r in rows}, {trace.label(source)})
        self.assertNotIn("PRIVATE-ID", json.dumps(rows))
