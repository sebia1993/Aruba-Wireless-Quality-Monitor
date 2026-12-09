import unittest

from awqm.device_monitor import local_period_plan, local_period_seconds


class LocalCommandPeriodsTest(unittest.TestCase):
    def test_plan_matches_scheduler_and_changes_only_scaled_commands(self):
        expected = {
            "show cpuload": (60, 120),
            "show ap radio-summary": (60, 120),
            "show ap active details": (120, 240),
            "show ap association": (300, 600),
            "show ap bss-table": (300, 600),
            "show ap database long": (600, 1200),
            "show memory": (180, 180),
        }
        for i, base in enumerate((60, 120)):
            rows = local_period_plan(base)
            self.assertEqual({r["command"]: r["seconds"] for r in rows},
                             {k: values[i] for k, values in expected.items()})
            for row in rows:
                self.assertEqual(row["seconds"], local_period_seconds(row["command"], base))
                if row["factor"] is not None:
                    self.assertEqual(base * row["factor"], row["seconds"])
            self.assertIsNone(rows[-1]["factor"])

    def test_supplemental_policy_reads_real_scheduler_without_ssh(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from types import SimpleNamespace
        from awqm.local_diagnostics import LocalDiagnostics
        from awqm.worker import ControllerWorker
        with TemporaryDirectory() as root:
            controller=LocalDiagnostics(Path(root)/"data",profiles=lambda: [],core_only=False)
            dormant=controller.supplemental_periods()
            self.assertEqual({row["seconds"] for row in dormant},{60,120})
            self.assertTrue(all(not r["controllers"] for r in dormant))
            opens=[]
            worker=ControllerWorker("WLC-2",lambda:opens.append(True),clock=lambda:100,
                                    wall=lambda:500,mode="safe",enable_cluster=True)
            engine=SimpleNamespace(workers={"WLC-2":worker},cluster_monitor=SimpleNamespace(is_representative=lambda _:False))
            controller._runtime=SimpleNamespace(engine=engine)
            plan=controller.supplemental_periods()
            representative=[row for row in plan if row["condition"]=="representative"]
            self.assertEqual(len(representative),2)
            self.assertTrue(all(row["controllers"]==[{"id":"WLC-2","effective_seconds":240,
                                               "status":"representative_only"}] for row in representative))
            self.assertEqual(opens,[])

    def test_limits_are_the_persisted_interval_limits(self):
        self.assertEqual(local_period_plan(600)[0]["seconds"], 600)
        for value in (59, 601, 60.0, True, "", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                local_period_plan(value)


class ServiceCommandPeriodsTest(unittest.TestCase):
    def test_uses_effective_scheduler_and_never_opens_a_connection(self):
        from awqm.worker import ControllerWorker
        opens = []
        worker = ControllerWorker("WLC-1", lambda: opens.append(True), clock=lambda: 100,
                                  wall=lambda: 500, mode="safe", enable_cluster=True)
        plan = worker.collection_period_plan()
        rows = {row["command"]: row for row in plan["commands"]}
        self.assertEqual(plan["mode"], "safe")
        self.assertEqual(rows["show ap radio-summary"]["target_seconds"], 60)
        self.assertEqual(rows["show ap radio-summary"]["effective_seconds"], 360)
        self.assertEqual(rows["show ap radio-summary"]["status"], "waiting")
        self.assertNotIn("show ap bss-table", rows)
        self.assertTrue(rows["show lc-cluster load distribution ap"]["representative"])
        self.assertEqual(opens, [])
        with worker.lock:
            self.assertIsNone(worker.collection_period_plan())

    def test_route_never_takes_external_command_or_target_input(self):
        from awqm.operations_queries import local_path, read_query
        opened = []
        service = lambda: {"source": "service", "controllers": []}
        read = lambda q: read_query(local_path(q), None, lambda *a: opened.append(a),
                                    command_periods=service)
        self.assertEqual(read("/api/operations/command-periods"), (200, service()))
        with self.assertRaises(ValueError):
            read("/api/operations/command-periods?target=x")
        self.assertEqual(opened, [])
