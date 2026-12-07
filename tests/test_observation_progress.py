import threading
import unittest

from awqm.device_monitor import DeviceMonitor, MEMORY
from awqm.device_profiles import DeviceProfile
from awqm.diagnostic import COMMANDS
from tools.fixtures.fixture_session import FixtureSession
from test_device_monitor import until


class ObservationProgressTests(unittest.TestCase):
    def setUp(self):
        self.profile = DeviceProfile("WLC-1", "192.0.2.1", "readonly")

    def start(self, session, *, once=False):
        self.monitor = DeviceMonitor(lambda *args, **kwargs: session, interval=.06)
        self.addCleanup(self.monitor.close)
        self.monitor.start(self.profile, "fixture", once=once)

    def state(self):
        return self.monitor.state(self.profile.id)

    def test_cpu_only_distinguishes_five_received_but_unusable_wireless_tables(self):
        session = FixtureSession(1)
        for command, _, _ in COMMANDS[1:]:
            session.responses[command] = session.responses[command].rsplit("\n", 1)[0]
        self.start(session, once=True)
        until(lambda: not self.state()["running"])
        state = self.state()
        self.assertIn("CPU만", state.get("observation", ""))
        self.assertIn("5개 해석 실패", state["observation"])
        for source in state["sources"][1:]:
            if source["command"]==MEMORY:
                self.assertEqual(source["status"],"parsed")
                self.assertIsNotNone(source["last_success_at"])
                continue
            self.assertIsNone(source["last_success_at"])
            self.assertIsNotNone(source["last_attempt_at"])
            self.assertIsNone(source["rows"])
        radio_result = state["tables"]["명령 결과"][1][1]
        self.assertNotEqual(radio_result[-1], "—")
        self.assertIn("2행", radio_result[1])
        self.assertIn("11열", radio_result[1])

    def test_last_good_wireless_value_marked_old_and_current_command_visible(self):
        entered, release = threading.Event(), threading.Event()
        class ChangingRadio(FixtureSession):
            radio_calls = 0

            def run(self, name, **kwargs):
                if name == "show ap radio-summary":
                    self.radio_calls += 1
                    if self.radio_calls >= 2:
                        entered.set()
                        release.wait(2)
                        return "unrecognized fixture"
                return super().run(name, **kwargs)

        self.start(ChangingRadio(1))
        self.addCleanup(release.set)
        self.assertTrue(entered.wait(2))
        before = self.state()
        try:
            self.assertEqual(before.get("current_command"), "show ap radio-summary")
        finally:
            release.set()
        until(lambda: any(s["status"] == "parse_error" for s in self.state().get("sources", ())))
        after = self.state()
        radio = next(s for s in after["sources"] if s["label"] == "Radio")
        previous = next(s for s in before["sources"] if s["label"] == "Radio")
        self.assertEqual(radio["last_success_at"], previous["last_success_at"])
        self.assertIn("이전 값", str(after["tables"]["Radio"][1][0]))
        self.assertGreaterEqual(radio["next_due_at"], radio["last_attempt_at"])
        self.assertIsNotNone(after["next_poll_at"])
