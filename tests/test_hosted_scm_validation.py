"""The hosted SCM trial must observe a real, current heartbeat within its original deadline."""
import json
import unittest
from unittest.mock import Mock, patch

from tools import hosted_scm_validation as trial


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.path = Mock()
        self.clock = 0
        def sleep(seconds):
            self.clock += seconds
        timer = patch.object(trial,"time",monotonic=lambda:self.clock,sleep=sleep)
        self.addCleanup(timer.stop)
        timer.start()

    def wait(self):
        return trial.wait_for("fresh heartbeat",lambda:trial.read_status(self.path).get("at",0) >= 100,1)

    def test_replace_in_progress_and_previous_status_do_not_count_as_success(self):
        self.path.read_text.side_effect = [PermissionError(13,"locked"),FileNotFoundError(),
                                           '{"at":99}', '{"at":100}']
        self.assertEqual(self.wait(),0.75)
        self.assertEqual(self.path.read_text.call_count,4)

    def test_persistent_denial_fails_without_extending_deadline(self):
        self.path.read_text.side_effect = PermissionError(13,"denied")
        with self.assertRaisesRegex(RuntimeError,"Timed out waiting for fresh heartbeat") as failure:
            self.wait()
        self.assertEqual(self.clock,1)
        self.assertIsInstance(failure.exception.__cause__,PermissionError)

    def test_malformed_json_and_unrelated_permission_errors_fail_immediately(self):
        self.path.read_text.return_value = "{"
        with self.assertRaises(json.JSONDecodeError):
            self.wait()
        with self.assertRaises(PermissionError):
            trial.wait_for("SCM",Mock(side_effect=PermissionError()),1)
        self.assertEqual(self.clock,0)
