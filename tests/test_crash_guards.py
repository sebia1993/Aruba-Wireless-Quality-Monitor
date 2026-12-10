import unittest
from unittest.mock import patch

from awqm import internal_diagnostics as diag


class SuppressedFailureEscalation(unittest.TestCase):
    def setUp(self):
        diag.reset_suppressed_exceptions()
        self.addCleanup(diag.reset_suppressed_exceptions)

    def test_recurrence_escalates_once_and_expires_using_monotonic_time(self):
        mono = [0.0]
        with (patch.object(diag, "_monotonic", side_effect=lambda: mono[0], create=True),
              self.assertLogs("awqm.diagnostics", level="WARNING") as logs):
            for _ in range(11):
                diag.record_suppressed_exception("desktop.fixture", RuntimeError("SENSITIVE"))
                mono[0] += 1
            entry = diag.suppressed_exception_snapshot()["entries"][0]
            self.assertTrue(entry["escalated"])
            self.assertEqual(entry["count"], 11)
            self.assertEqual(len(logs.output), 1)
            self.assertNotIn("SENSITIVE", str(logs.output))
            mono[0] = 315
            self.assertFalse(diag.suppressed_exception_snapshot()["entries"][0]["escalated"])
            for _ in range(10):
                diag.record_suppressed_exception("desktop.fixture", RuntimeError("SENSITIVE"))
            self.assertEqual(len(logs.output), 2)


class CrashReports(unittest.TestCase):
    def test_prevents_sensitive_console_fallback_and_writes_sanitized_thread_and_main_reports(self):
        import json
        import sys
        import tempfile
        import threading
        from pathlib import Path

        prior_main, prior_thread = sys.excepthook, threading.excepthook
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            marker = "do-not-log-password@example.net"
            def fail():
                raise ValueError(marker)
            with self.assertRaises(RuntimeError), diag.install_runtime_crash_guards(root):
                worker = threading.Thread(target=fail, name="sensitive-worker-name")
                worker.start()
                worker.join()
                raise RuntimeError(marker)
            self.assertIs(sys.excepthook, prior_main)
            self.assertIs(threading.excepthook, prior_thread)
            raw = (root/"runtime-crash.jsonl").read_text(encoding="utf-8")
            self.assertNotIn(marker, raw)
            self.assertNotIn("sensitive-worker-name", raw)
            self.assertNotIn(str(root), raw)
            records = [json.loads(line) for line in raw.splitlines()]
            self.assertEqual([(r["kind"], r["type"]) for r in records],
                             [("thread", "ValueError"), ("main", "RuntimeError")])
            self.assertTrue(all(set(r) == {"kind", "type", "frames"} for r in records))

    def test_does_not_grow_a_full_or_non_regular_log(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"runtime-crash.jsonl"
            original = b"x" * 64 * 1024
            path.write_bytes(original)
            with self.assertRaises(RuntimeError), diag.install_runtime_crash_guards(path.parent):
                raise RuntimeError("secret")
            self.assertEqual(path.read_bytes(), original)
