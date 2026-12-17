"""Opt-in synthetic acceptance tests for the v1.0.46 stability findings.

Run: python -m tools.stability_review_v1046 -v
The released baseline is expected to fail; this is not part of unit discovery.
"""
import tempfile
import unittest

from awqm.hang_store import HangStore
from awqm.model import Radio
from awqm.portable_settings_backup import encode_device_policy_bundle
from awqm.storage import Store
from awqm.v15_api import V15Services


class StabilityReview(unittest.TestCase):
    anchor = 1797469200

    def test_ap_comparison_does_not_truncate_later_target_samples(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        svc = V15Services(root, clock=lambda: self.anchor + 600)
        self.addCleanup(svc.close)
        store = Store(svc.data_dir, mode="diagnostic")
        self.addCleanup(store.close)

        def ap(n):
            return f"lab:02:00:00:00:{n // 256:02x}:{n % 256:02x}"

        for offset in range(-10, 10):
            store.save_cycle([
                Radio(f"{ap(n)}:{channel}", ap(n), f"LAB-{n}", f"lab-wlc-{n % 4}",
                      band, channel, self.anchor + offset * 60,
                      20 if offset < 0 else 60, 5, -90, source="aos8-cli-unvalidated")
                for n in range(2000)
                for band, channel in (("2.4GHz", 1), ("5GHz", 44))
            ])
        scope = tuple((f"lab-wlc-{n}", self.anchor - 600, self.anchor + 600) for n in range(4))
        for n in (0, 1999):
            params = dict(band="5GHz", width=600, t_utc=self.anchor, physical_ap_id=ap(n))
            control = svc.query_comparison(dict(params, scope="radio", radio_id=f"{ap(n)}:44"),
                                           history_windows=scope)
            control_metric = control["metrics"]["utilization"]
            self.assertEqual(control_metric["delta"], 40)
            self.assertEqual([control_metric[k]["valid_count"] for k in ("before", "after")], [10, 10])
            with self.subTest(ap=n):
                result = svc.query_comparison(dict(params, scope="ap"), history_windows=scope)
                self.assertEqual(result["status"], "ok", result.get("coverage"))
                metric = result["metrics"]["utilization"]
                self.assertEqual(
                    ([metric[k]["valid_count"] for k in ("before", "after")], metric["delta"]),
                    ([10, 10], 40),
                )

    def test_unknown_radio_does_not_reappear_with_other_source_only(self):
        store = Store(self.enterContext(tempfile.TemporaryDirectory()), mode="diagnostic")
        self.addCleanup(store.close)
        key = "lab:02:00:00:00:00:01"
        ledger = HangStore(store, clock=lambda: self.anchor + 60)

        def record(offset, source, quality, stage, reason=None):
            return ledger.record_observation(dict(
                ap_key=key, owner_wlc_ip="192.0.2.4", cluster_group="lab",
                session_gen="1", run_id=f"round-{offset}", source_cmd=source,
                radio_id="lab-radio", observed_utc=self.anchor + offset,
                observation_quality=quality, entry_reason=reason, stage=stage,
                evidence={},
            ))

        def state(offset):
            now = self.anchor + offset
            return ledger.page_status([key], now=now)[key]["badge"], ledger.summary(now=now)[0]["suspected"]

        incident = record(0, "radio", "OBSERVED", "SUSTAINED", "H02_RADIO_BSSID_MISSING")
        self.assertEqual(state(0), ("SUSTAINED", 1))
        record(60, "radio", "UNKNOWN", "SUSTAINED")
        self.assertEqual(state(60), (None, 0))
        record(120, "active-ap", "OBSERVED", "SUSTAINED")
        with self.subTest(phase="other-source-only"):
            self.assertEqual(state(120), (None, 0))
        record(180, "radio", "OBSERVED", "SUSTAINED", "H02_RADIO_BSSID_MISSING")
        self.assertEqual(state(180), ("SUSTAINED", 1))
        self.assertIsNotNone(ledger.detail(incident))

    def test_failed_area_restore_leaves_single_and_batch_history_unchanged(self):
        svc = V15Services(self.enterContext(tempfile.TemporaryDirectory()), clock=lambda: self.anchor)
        self.addCleanup(svc.close)
        pid = "lab:001122334455"
        area_store = svc.area_store
        at = self.anchor + 3600
        before = area_store.resolve(pid, at_utc=at)
        raw = encode_device_policy_bundle(
            collection_policy=svc.collection_policy().to_dict(),
            areas=[dict(physical_ap_id=pid, site="lab", building="B", floor="1",
                        zone="A", ap_name="LAB-01", source="manual")],
            exported_at=self.anchor,
        )
        body = dict(raw=raw.decode(), mode="merge", selected_sections=["areas"])
        options = dict(scope=("desktop", "lab-session"), actor="lab", check_ready=lambda: None)
        preview = svc.policy_restore_request(body, preview=True, **options)

        def fail_audit(_):
            raise OSError("synthetic audit failure")

        outcome = svc.policy_restore_request(dict(body, preview_token=preview["preview_token"]),
                                             preview=False, on_applied=fail_audit, **options)
        self.assertFalse(outcome["ok"])
        self.assertEqual(area_store.list_assignments(), [])
        for name, resolver in (("single", area_store.resolve), ("batch", area_store.build_batch_resolver())):
            with self.subTest(resolver=name):
                self.assertEqual(resolver(pid, at_utc=at), before)


if __name__ == "__main__":
    unittest.main()
