import unittest

from awqm.watchdog import RecoveryBudget


class RecoveryBudgetTests(unittest.TestCase):
    def test_only_confirmed_stable_uptime_resets_retry_budget(self):
        now = [0]
        budget = RecoveryBudget(clock=lambda: now[0])
        for delay in (5, 15, 30):
            budget.mark_ready()
            now[0] += 15
            self.assertEqual(budget.next_delay(), delay)
        budget.mark_ready()
        now[0] += 299
        self.assertIsNone(budget.next_delay())
        budget.mark_ready()
        now[0] += 300
        self.assertEqual(budget.next_delay(), 5)


class ThreadWatchdogTests(unittest.TestCase):
    def test_distinguishes_idle_server_heartbeat_stall_suspend_and_dead(self):
        from awqm.watchdog import ThreadWatchdog

        now = [0]
        watch = ThreadWatchdog(clock=lambda: now[0], stale_seconds=10)
        self.assertEqual(watch.state(alive=True), "healthy")
        now[0] = 12
        self.assertEqual(watch.state(alive=True), "stale")
        # A live loop can still recover on its original owner.
        watch.heartbeat()
        self.assertEqual(watch.state(alive=True), "healthy")
        self.assertEqual(watch.state(alive=False), "dead")
        now[0] = 400
        self.assertEqual(watch.state(alive=True), "stale")
        watch.heartbeat()
        self.assertEqual(watch.state(alive=True), "healthy")
