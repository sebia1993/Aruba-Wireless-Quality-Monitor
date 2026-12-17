import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from awqm.rf_quality_policy import MAX_POLICY_BYTES, RFQualityPolicy, save_rf_quality_policy
from awqm.v15_api import V15Services


class APSharedRFReferenceTests(unittest.TestCase):
    def test_no_file_is_standard_but_incomplete_invalid_file_is_unverified(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc = V15Services(root)
            self.assertEqual(svc.ap_rf_list_reference()[1], "standard")
            saved = save_rf_quality_policy(root, RFQualityPolicy(interf_watch=4, interf_danger=7))
            self.assertEqual(svc.ap_rf_list_reference(), (saved, "saved"))
            path = root/"config/rf-quality-policy.json"
            canonical = path.read_bytes()
            for invalid in (b'{"interf_watch":4}', b"{stopped", b" "*MAX_POLICY_BYTES + b"{}",
                            b'{"version":1,' + canonical[1:], b"["*2000 + b"]"*2000):
                with self.subTest(length=len(invalid)):
                    path.write_bytes(invalid)
                    self.assertEqual(svc.ap_rf_list_reference(), (None, "unverified"))
