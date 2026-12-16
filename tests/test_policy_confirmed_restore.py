import tempfile
import unittest

from awqm.portable_settings_backup import encode_device_policy_bundle
from awqm.restore_preview_receipts import RestorePreviewError
from awqm.v15_api import V15Services


class PolicyConfirmedRestoreTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.services = V15Services(root.name, clock=lambda: 1700000000)
        self.addCleanup(self.services.close)
        self.scope = ("desktop", "lab-session")
        self.file = encode_device_policy_bundle(
            collection_policy=self.services.collection_policy().to_dict(),
            rf_policy=None,
            areas=[{"physical_ap_id": "lab:001122334455", "site": "시험", "building": "본관",
                    "floor": "3층", "zone": "가", "ap_name": "합성-01", "source": "manual"}],
            wlc_metadata={"groups": [], "sites": {}},
            exported_at=1700000000,
        )

    def preview(self, sections):
        return self.services.confirmable_policy_preview(
            self.file, mode="merge", selected_sections=sections, scope=self.scope
        )

    def test_preview_never_promises_unimplemented_wlc_metadata(self):
        view = self.preview(["areas", "wlc_metadata"])
        self.assertEqual(view["confirmed_sections"], ["areas"])
        entry = next(item for item in view["checklist"] if item["section"] == "wlc_metadata")
        self.assertFalse(entry["selected"])
        self.assertEqual(entry["action"], "unsupported")
        self.assertNotIn("wlc_metadata", view["sections"])
        self.assertIsNone(self.preview([])["preview_token"])

    def test_only_selective_preview_can_apply_and_duplicate_does_not_write_again(self):
        view = self.preview(["areas"])
        calls = []
        def checked():
            calls.append("ready")
        options = dict(mode="merge", selected_sections=["areas"], scope=self.scope,
                       token=view["preview_token"], actor="lab-user", check_ready=checked)
        with self.assertRaises(RestorePreviewError):
            self.services.apply_confirmed_policy(self.file, **{**options, "selected_sections":["areas", "collection_policy"]})
        self.assertFalse(self.services.area_store.list_assignments())
        a = self.services.apply_confirmed_policy(self.file, **options)
        b = self.services.apply_confirmed_policy(self.file, **options)
        self.assertEqual(a, b)
        self.assertEqual(calls, ["ready", "ready", "ready"])
        self.assertEqual(self.services.area_store.list_assignments()[0]["zone"], "가")

    def test_current_area_drift_blocks_apply(self):
        view = self.preview(["areas"])
        self.services.area_store.set_assignment(
            physical_ap_id="lab:001122334455", site="시험", building="본관", floor="3층", zone="나",
            source="manual", actor="other-tab", ap_name="합성-01"
        )
        with self.assertRaisesRegex(RestorePreviewError, "restore_preview_stale"):
            self.services.apply_confirmed_policy(
                self.file, mode="merge", selected_sections=["areas"], scope=self.scope,
                token=view["preview_token"], actor="lab-user", check_ready=lambda:None
            )
        self.assertEqual(self.services.area_store.list_assignments()[0]["zone"], "나")

    def test_transport_needs_preview_and_scopes_it_to_authenticated_session(self):
        body = {"raw": self.file.decode(), "mode": "merge", "selected_sections": ["areas"]}
        calls = []
        params = dict(scope=self.scope, actor="tester", check_ready=lambda:None,
                      on_applied=lambda response:calls.append(response["applied"]))
        with self.assertRaises(RestorePreviewError):
            self.services.policy_restore_request(body, preview=False, **params)
        preview = self.services.policy_restore_request(body, preview=True, **params)
        self.assertNotIn("sections", preview)
        payload = dict(body, preview_token=preview["preview_token"])
        with self.assertRaises(RestorePreviewError):
            self.services.policy_restore_request(payload, preview=False, **dict(params,scope=("desktop","other")))
        for i in range(2):
            self.assertTrue(self.services.policy_restore_request(payload, preview=False, **params)["ok"])
        self.assertEqual(calls, [["areas"]])

    def test_confirmed_apply_observes_control_guard_without_creating_ledger(self):
        from awqm.control_ledger import LEDGER_DB
        from pathlib import Path
        body = {"raw": self.file.decode(), "mode": "merge", "selected_sections": ["areas"]}
        params = dict(scope=self.scope, actor="tester", check_ready=lambda:None)
        preview = self.services.policy_restore_request(body, preview=True, **params)
        self.services.policy_restore_request(dict(body,preview_token=preview["preview_token"]),preview=False,**params)
        self.assertFalse((Path(self.services.root)/LEDGER_DB).exists())

    def test_active_control_state_blocks_restore_without_cancelling_approval(self):
        from awqm.control_ledger import ControlRestoreBlocked
        ledger = self.services.control_ledger
        ledger.record_action(request_id="synthetic-request", intent_id="synthetic-intent",
                             idempotency_key="synthetic-probe", ap_mac="02:11:22:33:44:55",
                             ap_name="fixture", owner_wlc_id="lab", owner_wlc_ip="192.0.2.1",
                             command_scope="single_ap", actor="tester", state="OUTCOME_UNCONFIRMED",
                             acquire_lock=True)
        previous = ledger.verify_continuity()
        body = {"raw": self.file.decode(), "mode": "merge", "selected_sections": ["areas"]}
        options = dict(scope=self.scope, actor="tester", check_ready=lambda:None)
        preview = self.services.policy_restore_request(body, preview=True, **options)
        with self.assertRaises(ControlRestoreBlocked):
            self.services.policy_restore_request(dict(body,preview_token=preview["preview_token"]),
                                                 preview=False,**options)
        self.assertEqual(ledger.verify_continuity(), previous)
        self.assertFalse(self.services.area_store.list_assignments())

    def test_failed_audit_callback_rolls_back_and_cannot_retry(self):
        body = {"raw": self.file.decode(), "mode": "merge", "selected_sections": ["areas"]}
        options = dict(scope=self.scope, actor="tester", check_ready=lambda: None)
        preview = self.services.policy_restore_request(body, preview=True, **options)
        payload = dict(body, preview_token=preview["preview_token"])
        def failing(_result):
            raise OSError("synthetic audit failure")
        result = self.services.policy_restore_request(payload, preview=False, **options, on_applied=failing)
        self.assertEqual(result["outcome"], "rollback_verified")
        self.assertFalse(self.services.area_store.list_assignments())
        self.assertEqual(self.services.policy_restore_request(payload, preview=False, **options), result)

    def test_unchanged_areas_are_not_rewritten_and_wired_identity_is_preserved(self):
        area = dict(physical_ap_id="lab:001122334455", site="시험", building="본관", floor="3층",
                    zone="나", source="manual", actor="operator", wired_mac="00:11:22:33:44:55", ap_name="합성-01")
        result = self.services.area_store.set_assignment(**area)
        body = {"raw":self.file.decode(),"mode":"replace","selected_sections":["areas"]}
        options = dict(scope=self.scope, actor="tester", check_ready=lambda:None)
        def apply():
            preview = self.services.policy_restore_request(body, preview=True, **options)
            return self.services.policy_restore_request(dict(body,preview_token=preview["preview_token"]),
                                                        preview=False,**options)
        self.assertEqual(apply()["applied"], ["areas"])
        self.assertEqual(apply()["applied"], [])
        saved = self.services.area_store.list_assignments()[0]
        self.assertEqual(saved["version"], result["version"] + 1)
        self.assertEqual(saved["wired_mac"], "00:11:22:33:44:55")

    def test_transport_reports_confirmed_recovery_and_does_not_repeat_failed_write(self):
        from unittest.mock import Mock
        candidate = self.services.collection_policy().to_dict()
        candidate["business_interval"] += 10
        before = self.services.collection_policy()
        body = {"raw":encode_device_policy_bundle(collection_policy=candidate).decode(),
                "mode":"replace", "selected_sections":["collection_policy"]}
        options = dict(scope=self.scope,actor="tester",check_ready=lambda:None)
        live = Mock(side_effect=[OSError("synthetic runtime"), None])
        preview = self.services.policy_restore_request(body, preview=True, **options)
        payload = dict(body,preview_token=preview["preview_token"])
        result = self.services.policy_restore_request(payload,preview=False,**options,sync_collection=live)
        self.assertFalse(result["ok"])
        self.assertEqual(result["outcome"],"rollback_verified")
        self.assertEqual(result["sections"]["collection_policy"]["status"],"rolled_back")
        self.assertEqual(self.services.collection_policy(),before)
        self.assertEqual(live.call_count,2)
        again = self.services.policy_restore_request(payload,preview=False,**options,sync_collection=live)
        self.assertEqual(again,result)
        self.assertEqual(live.call_count,2)

    def test_transport_does_not_claim_recovery_when_runtime_readback_differs(self):
        before = self.services.collection_policy()
        candidate = dict(before.to_dict(),business_interval=before.business_interval + 10)
        body = {"raw":encode_device_policy_bundle(collection_policy=candidate).decode(),
                "mode":"replace", "selected_sections":["collection_policy"]}
        options = dict(scope=self.scope,actor="tester",check_ready=lambda:None)
        preview = self.services.policy_restore_request(body, preview=True, **options)
        actual = []
        def sync(_requested):
            actual.append("not-applied")
        result = self.services.policy_restore_request(dict(body,preview_token=preview["preview_token"]),
                    preview=False,**options,sync_collection=sync,verify_collection=lambda _policy:False)
        self.assertEqual(result["outcome"],"rollback_unverified")
        self.assertEqual(result["sections"]["collection_policy"]["status"],"rollback_unverified")
        self.assertEqual(self.services.collection_policy(),before)
        self.assertEqual(len(actual),2)

    def test_rf_readback_checks_fields_not_in_policy_digest(self):
        from unittest.mock import patch
        before = self.services.rf_policy()
        candidate = dict(before.to_dict(), long_sustained_seconds=before.long_sustained_seconds + 60)
        body = {"raw":encode_device_policy_bundle(rf_policy=candidate).decode(),
                "mode":"replace","selected_sections":["rf_policy"]}
        options = dict(scope=self.scope,actor="tester",check_ready=lambda:None)
        preview = self.services.policy_restore_request(body,preview=True,**options)
        with patch.object(self.services,"update_rf_policy",return_value={"ok":True}):
            result = self.services.policy_restore_request(dict(body,preview_token=preview["preview_token"]),
                                                          preview=False,**options)
        self.assertEqual(result["outcome"],"rollback_verified")
        self.assertEqual(self.services.rf_policy(),before)
