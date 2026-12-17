"""Synthetic RF comparison and area rollback regressions."""
import tempfile
import unittest

import sqlite3
from contextlib import closing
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

    def test_failed_area_batch_does_not_modify_existing_assignment_or_history(self):
        svc = V15Services(self.enterContext(tempfile.TemporaryDirectory()), clock=lambda: self.anchor)
        self.addCleanup(svc.close)
        areas = svc.area_store
        first, second, unrelated = "lab:000000000001", "lab:000000000002", "lab:000000000003"
        for pid in (first, second, unrelated):
            areas.set_assignment(physical_ap_id=pid, building="Old", effective_at=self.anchor - 60)
        def image():
            with closing(sqlite3.connect(areas.db_path)) as db:
                return tuple(db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                             for table in ("ap_area_current", "ap_area_history"))
        before = image()
        raw = encode_device_policy_bundle(areas=[
            dict(physical_ap_id=pid, building="New", source="manual")
            for pid in (first, second)
        ])
        with closing(sqlite3.connect(areas.db_path)) as db, db:
            db.execute("""CREATE TRIGGER fail_second BEFORE INSERT ON ap_area_history
                WHEN NEW.building='New' AND NEW.physical_ap_id='lab:000000000002'
                BEGIN SELECT RAISE(ABORT,'synthetic failure'); END""")
        receipt = svc.apply_policy_bundle(raw, mode="replace", selected_sections=["areas"],
                                          report_failures=True)
        self.assertEqual(receipt["outcome"], "rollback_verified")
        self.assertEqual(image(), before)
        for pid in (first, second, unrelated):
            for resolver in (areas.resolve, areas.build_batch_resolver()):
                self.assertEqual(resolver(pid, at_utc=self.anchor)["building"], "Old")


if __name__ == "__main__":
    unittest.main()
