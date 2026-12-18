"""Normal collection state feedback with local profile storage and no SSH."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb


class CollectionStartFeedbackTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.profiles = Profiles(Path(root))
        self.profiles.configure_shared("fixture", "local-fixture", False, ["192.0.2.1"])
        self.monitor = Mock(spec=DeviceMonitor)
        self.monitor.state.return_value = {}
        self.monitor.ownership_state.return_value = "idle"
        self.web = DeviceWeb(self.profiles, self.monitor)

    def test_existing_start_and_running_start_are_distinct_noops(self):
        self.web.batch = SimpleNamespace(probe=False)
        self.assertEqual(self.web.dispatch({"action": "header_start"})["start_state"], "already_starting")
        self.web.batch = None
        self.monitor.state.return_value = {"running": True}
        self.assertEqual(self.web.dispatch({"action": "header_start"})["start_state"], "already_running")
        self.monitor.start.assert_not_called()

    def test_paused_start_leaves_profiles_and_pause_state_unchanged(self):
        profile = self.profiles.list()[0]
        self.profiles.set_collection_paused(profile, True)
        self.assertEqual(self.web.dispatch({"action": "header_start"})["start_state"], "all_paused")
        self.assertIn(profile.host, self.profiles.paused_hosts())
        self.monitor.start.assert_not_called()

    def test_start_can_be_requested_again_after_normal_cleanup(self):
        self.monitor.ownership_state.return_value = "draining"
        with self.assertRaisesRegex(ValueError, "정리"):
            self.web.dispatch({"action": "header_start"})
        self.monitor.start.assert_not_called()
        self.monitor.ownership_state.return_value = "idle"
        from concurrent.futures import Future
        result = Future()
        result.set_result("success")
        self.monitor.start.return_value = result
        self.addCleanup(self.web.close)
        self.assertEqual(self.web.dispatch({"action": "header_start"})["start_state"], "starting")
        self.monitor.start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
