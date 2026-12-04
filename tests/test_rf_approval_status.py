import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from awqm.field_validation import Approval, approval_status
from awqm.service_runtime import DashboardPublication
from awqm.worker import ControllerWorker


class RFApprovalStatusTests(unittest.TestCase):
    def setUp(self):
        self.grant = Approval("WLC-1", "192.0.2.1", "Fixture", "8.10.0.0", "synthetic", 100, 2000, "private")
        self.worker = ControllerWorker("WLC-1", None, wall=lambda: 200, field_approval=self.grant)
        self.worker.session = object()

    def evidence(self, model="Fixture", firmware="8.10.0.0", key="synthetic"):
        with patch("awqm.worker.fingerprint", return_value=key):
            self.worker._record("show version", "success", (model, firmware))
        return self.worker.rf_approval_evidence(200)

    def test_only_current_authenticated_identity_can_match(self):
        cases = (({}, "verified"), ({"key":None}, "identity_pending"),
                 ({"key":"different"}, "host_key_mismatch"), ({"model":"other"}, "model_mismatch"),
                 ({"firmware":"8.10.0.1"}, "firmware_mismatch"))
        for args, expected in cases:
            with self.subTest(args=args):
                evidence = self.evidence(**args)
                self.assertEqual(approval_status(evidence, 200), expected)
                self.assertEqual(approval_status(evidence, 900), "identity_pending")
                self.assertEqual(approval_status(evidence, 200, False), "identity_pending")
                self.assertEqual(approval_status(evidence, 2000), "expired")
                self.assertEqual(evidence["sample_max_age"], 360)
                self.assertLessEqual(set(evidence), {"status","valid_until","identity_until","sample_max_age"})

    def test_failed_version_and_reconnect_drop_prior_match(self):
        self.evidence()
        self.worker.generation += 1
        self.assertEqual(self.worker.rf_approval_evidence(200)["status"], "identity_pending")
        self.evidence()
        self.worker._record("show version", "failed")
        self.assertEqual(self.worker.rf_approval_evidence(200)["status"], "identity_pending")
        self.worker.field_approval = None
        self.assertEqual(self.worker.rf_approval_evidence(200)["status"], "unconfigured")
        self.assertEqual(approval_status(None, 200), "unavailable")
        self.assertEqual(approval_status({"status":"verified", "valid_until":2000}, 200), "identity_pending")

    def test_blocked_key_change_and_unapproved_first_connection_differ(self):
        self.worker.session = None
        self.worker.blocked = "BadHostKeyException"
        self.assertEqual(self.worker.rf_approval_evidence(300)["status"], "host_key_mismatch")
        self.worker.blocked = "HostKeyUnapproved"
        self.assertEqual(self.worker.rf_approval_evidence(300)["status"], "identity_pending")

    def test_dashboard_publishes_each_owners_status_and_invalidates_on_reconnect(self):
        view = Mock()
        other = ControllerWorker("WLC-2", None, mode="standard")
        engine = SimpleNamespace(workers={"WLC-1":self.worker, "WLC-2":other}, published_radios=())
        publication = DashboardPublication(view)
        self.evidence(firmware="8.10.0.1")
        self.assertTrue(publication.publish_if_due(engine, {}, "normal", 1, lambda:200))
        receipts = view.publish.call_args.args[0]["rf_approvals"]
        self.assertEqual(receipts["WLC-1"]["status"], "firmware_mismatch")
        self.assertEqual(receipts["WLC-2"], {"status":"unconfigured", "sample_max_age":90})
        self.assertFalse(publication.publish_if_due(engine, {}, "normal", 2, lambda:201))
        self.worker.generation += 1
        self.assertTrue(publication.publish_if_due(engine, {}, "normal", 3, lambda:202))
        self.assertEqual(view.publish.call_args.args[0]["rf_approvals"]["WLC-1"]["status"], "identity_pending")

