import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from awqm.maintenance import BackgroundMaintenance, Maintenance
from awqm.storage import Store


class BackgroundMaintenanceTests(unittest.TestCase):
    def test_foreground_keeps_running_and_observes_single_failure(self):
        started = threading.Event()
        finish = threading.Event()
        calls = []
        def work():
            calls.append(1)
            started.set()
            finish.wait(5)
            return {"status":"failed", "error":"RuntimeError"}
        task = SimpleNamespace(tick=work, due=lambda:False,
                               stop_requested=threading.Event())
        runner = BackgroundMaintenance(task)
        try:
            with ThreadPoolExecutor(max_workers=1) as foreground:
                self.assertEqual(foreground.submit(runner.tick).result(timeout=1)["status"], "running")
                self.assertTrue(started.wait(1))
                self.assertEqual(foreground.submit(runner.tick).result(timeout=1)["status"], "running")
                finish.set()
                self.assertEqual(runner.finish()["status"], "failed")
                self.assertEqual(runner.tick()["error"], "RuntimeError")
                self.assertEqual(calls, [1])
        finally:
            finish.set()
            runner.close()
        self.assertTrue(task.stop_requested.is_set())

    def test_cooldown_uses_elapsed_time_despite_wall_clock_corrections(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            wall, elapsed = [1700000000], [0.0]
            measurements = []

            def low_disk(_):
                measurements.append(wall[0])
                return SimpleNamespace(free=10**9, total=100*10**9)

            task = Maintenance(Store(root / "data"), root / "backup",
                               clock=lambda: wall[0], usage=low_disk,
                               cadence_clock=lambda: elapsed[0])
            runner = BackgroundMaintenance(task)
            try:
                self.assertEqual(runner.tick()["status"], "running")
                first = runner.finish()
                self.assertEqual(first["status"], "disk_protection")
                self.assertEqual(first["last_attempt"], 1700000000)
                wall[0] += 86400
                elapsed[0] = 299.5
                self.assertEqual(runner.tick(), first)
                self.assertEqual(task.tick(), first)
                self.assertEqual(len(measurements), 2)
                wall[0] = 1699996400
                elapsed[0] = 300.0
                self.assertEqual(runner.tick()["status"], "running")
                second = runner.finish()
                self.assertEqual(second["status"], "disk_protection")
                self.assertEqual(second["last_attempt"], 1699996400)
                self.assertEqual(len(measurements), 4)
            finally:
                runner.close()
